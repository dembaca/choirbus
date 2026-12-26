package directory

// A person's key list (RT-6.55 step 1): its bounds, its own key, and that a value pushed to the
// bucket under another record's shape is no key list.

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
)

func someKeys(n int) []PersonKey {
	out := make([]PersonKey, n)
	for i := range out {
		out[i] = PersonKey{CredentialID: fmt.Sprintf("cred%d", i), Alg: "ES256", PublicKey: "pk", Label: "d", Added: int64(i)}
	}
	return out
}

func TestAKeyListKeepsItsBounds(t *testing.T) {
	s, _ := open(t)
	good := PersonKeys{Sub: "sub-ann", RPID: "c.example", Origin: "https://c.example", Keys: someKeys(MaxPersonKeys)}
	rev, err := s.PutPersonKeys(ctx(t), good, 0)
	if err != nil {
		t.Fatal(err)
	}
	got, r2, ok, err := s.PersonKeys(ctx(t), "sub-ann")
	if err != nil || !ok || r2 != rev || len(got.Keys) != MaxPersonKeys || got.RPID != "c.example" {
		t.Fatalf("read back: %+v %d %v %v", got, r2, ok, err)
	}
	if _, _, ok, err := s.PersonKeys(ctx(t), "sub-none"); ok || err != nil {
		t.Fatalf("a person with no list: ok %v err %v", ok, err)
	}
	removed := make([]RemovedKey, MaxRemovedKeys+1)
	for i := range removed {
		removed[i] = RemovedKey{CredentialID: fmt.Sprintf("old%d", i), At: int64(i)}
	}
	for name, bad := range map[string]PersonKeys{
		"nine keys":          {Sub: "sub-bob", Keys: someKeys(MaxPersonKeys + 1)},
		"a credential twice": {Sub: "sub-bob", Keys: append(someKeys(1), someKeys(1)...)},
		"live and removed":   {Sub: "sub-bob", Keys: someKeys(1), Removed: []RemovedKey{{CredentialID: "cred0", At: 1}}},
		"too many removed":   {Sub: "sub-bob", Removed: removed},
		"a removed id twice": {Sub: "sub-bob", Removed: []RemovedKey{{CredentialID: "x"}, {CredentialID: "x"}}},
		"an empty id":        {Sub: "sub-bob", Keys: []PersonKey{{}}},
	} {
		if _, err := s.PutPersonKeys(ctx(t), bad, 0); !errors.Is(err, ErrKeyList) {
			t.Errorf("%s: %v", name, err)
		}
	}
	if _, err := s.PutPersonKeys(ctx(t), PersonKeys{Sub: "../x"}, 0); !errors.Is(err, ErrBadKey) {
		t.Errorf("a sub that is no key token: %v", err)
	}
}

func TestAKeyListIsWrittenOverItsRevisionOnly(t *testing.T) {
	s, _ := open(t)
	k := PersonKeys{Sub: "sub-ann", Keys: someKeys(1)}
	rev, err := s.PutPersonKeys(ctx(t), k, 0)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutPersonKeys(ctx(t), k, 0); !errors.Is(err, ErrConflict) {
		t.Fatalf("created twice: %v", err)
	}
	k.Keys = someKeys(2)
	if _, err := s.PutPersonKeys(ctx(t), k, rev+5); !errors.Is(err, ErrConflict) {
		t.Fatalf("a wrong revision: %v", err)
	}
	if _, err := s.PutPersonKeys(ctx(t), k, rev); err != nil {
		t.Fatal(err)
	}
	if subs, err := s.PersonKeyOwners(ctx(t)); err != nil || len(subs) != 1 || subs[0] != "sub-ann" {
		t.Fatalf("owners %v %v", subs, err)
	}
}

// A value that sits at a person's key but names another record, or carries a field no key list
// has, is no key list: a record the bridge's credential pushed (#247) cannot become one.
func TestAValueAtAKeysKeyThatIsNoKeyListIsRefused(t *testing.T) {
	s, _ := open(t)
	for name, v := range map[string]string{
		"another sub":    `{"sub":"sub-evil","keys":[],"removed":[]}`,
		"no sub":         `{"keys":[],"removed":[]}`,
		"an unknown key": `{"sub":"sub-ann","keys":[],"removed":[],"extra":1}`,
	} {
		if _, err := s.kv.Put(ctx(t), personKeysPrefix+"sub-ann", []byte(v)); err != nil {
			t.Fatal(err)
		}
		if _, _, ok, err := s.PersonKeys(ctx(t), "sub-ann"); ok || err == nil {
			t.Errorf("%s: read as a key list (ok %v, err %v)", name, ok, err)
		}
	}
}

// A list keeps each field to a bound, so the record that is made of it has a largest size (the KEYS
// stream's message size holds it, callout's TestTheLargestKeyListRecordFitsTheKeysStream).
func TestAKeyListKeepsItsFieldBounds(t *testing.T) {
	one := func(edit func(*PersonKey)) PersonKeys {
		k := someKeys(1)
		edit(&k[0])
		return PersonKeys{Sub: "sub-ann", Keys: k}
	}
	long := strings.Repeat("A", MaxCredentialIDLen+1)
	for name, bad := range map[string]PersonKeys{
		"a credential id of 256 bytes":         one(func(k *PersonKey) { k.CredentialID = long }),
		"a credential id that is no base64url": one(func(k *PersonKey) { k.CredentialID = "a=b" }),
		"an unknown algorithm":                 one(func(k *PersonKey) { k.Alg = "ES384" }),
		"an empty public key":                  one(func(k *PersonKey) { k.PublicKey = "" }),
		"a public key too long":                one(func(k *PersonKey) { k.PublicKey = strings.Repeat("A", MaxPublicKeyLen+1) }),
		"an envelope too long":                 one(func(k *PersonKey) { k.KeyAdded = strings.Repeat("A", MaxKeyAddedLen+1) }),
		"an envelope that is no base64url":     one(func(k *PersonKey) { k.KeyAdded = "a b" }),
		"an empty label":                       one(func(k *PersonKey) { k.Label = "" }),
		"a label of 65 characters":             one(func(k *PersonKey) { k.Label = strings.Repeat("ä", MaxKeyLabelRunes+1) }),
		"a removed id too long":                {Sub: "sub-ann", Removed: []RemovedKey{{CredentialID: long}}},
		"a relying party id too long":          {Sub: "sub-ann", RPID: strings.Repeat("a", MaxRPIDLen+1)},
	} {
		if err := bad.Check(); !errors.Is(err, ErrKeyList) {
			t.Errorf("%s: %v", name, err)
		}
	}
	edge := one(func(k *PersonKey) {
		k.CredentialID = long[:MaxCredentialIDLen]
		k.Label = strings.Repeat("ä", MaxKeyLabelRunes)
		k.KeyAdded = strings.Repeat("A", MaxKeyAddedLen)
	})
	if err := edge.Check(); err != nil {
		t.Errorf("a key at every bound: %v", err)
	}
}

// KeyListKept (#1494): false only when no list was ever written for the identity with that anchor,
// true also for a list without keys; every doubt is an error, never false.
func TestWhetherAKeyListWasEverKept(t *testing.T) {
	s, nc := open(t)
	for _, n := range []string{"ann", "bob", "cat", "dan", "eve"} {
		if _, err := s.Login(ctx(t), "sub-"+n, n, n); err != nil {
			t.Fatal(err)
		}
	}
	is := func(name, sub, anchor string, want bool) {
		t.Helper()
		if kept, err := s.KeyListKept(ctx(t), Identity{Sub: sub, Anchor: anchor}); err != nil || kept != want {
			t.Errorf("%s: kept %v, %v", name, kept, err)
		}
	}
	doubt := func(name string, c context.Context, sub, anchor string) {
		t.Helper()
		if kept, err := s.KeyListKept(c, Identity{Sub: sub, Anchor: anchor}); err == nil || kept {
			t.Errorf("%s: kept %v, %v: want an error", name, kept, err)
		}
	}
	is("no list", "sub-ann", "ann", false)
	k := PersonKeys{Sub: "sub-ann", Keys: someKeys(1)}
	rev, err := s.PutPersonKeys(ctx(t), k, 0)
	if err != nil {
		t.Fatal(err)
	}
	is("a list", "sub-ann", "ann", true)
	k.Keys, k.Removed = nil, []RemovedKey{{CredentialID: "cred0", At: 1}}
	if _, err := s.PutPersonKeys(ctx(t), k, rev); err != nil {
		t.Fatal(err)
	}
	is("a list whose last key was removed", "sub-ann", "ann", true)
	is("another person's list", "sub-bob", "bob", false)

	// Nothing in the service deletes a list; an operator with the bucket at hand can.
	for sub, del := range map[string]func() error{
		"sub-cat": func() error { return s.kv.Delete(ctx(t), personKeysPrefix+"sub-cat") },
		"sub-dan": func() error { return s.kv.Purge(ctx(t), personKeysPrefix+"sub-dan") },
	} {
		if _, err := s.PutPersonKeys(ctx(t), PersonKeys{Sub: sub, Keys: someKeys(1)}, 0); err != nil {
			t.Fatal(err)
		}
		if err := del(); err != nil {
			t.Fatal(err)
		}
		doubt("a deleted list", ctx(t), sub, sub[len("sub-"):])
	}
	if _, err := s.kv.Put(ctx(t), personKeysPrefix+"sub-eve", []byte(forged)); err != nil {
		t.Fatal(err)
	}
	doubt("a value that is no key list", ctx(t), "sub-eve", "eve")
	doubt("an identity the directory does not know", ctx(t), "sub-none", "none")
	doubt("an identity with another anchor", ctx(t), "sub-bob", "ann")
	doubt("a sub that is no key", ctx(t), "../x", "x")
	gone, cancel := context.WithCancel(ctx(t))
	cancel()
	doubt("a read out of time", gone, "sub-bob", "bob")
	stream := s.stream
	s.stream = nil
	doubt("no stream to ask for a deleted entry", ctx(t), "sub-bob", "bob")
	s.stream = stream
	nc.Close()
	doubt("a directory out of reach", ctx(t), "sub-bob", "bob")
}
