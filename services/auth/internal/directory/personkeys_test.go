package directory

// A person's key list (RT-6.55 step 1): its bounds, its own key, and that a value pushed to the
// bucket under another record's shape is no key list.

import (
	"errors"
	"fmt"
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
