package callout

// Whether a key list was ever kept for an attested owner (`owner_key_list`, RT-6.41 step 3, #1494):
// "never" only when the directory says so for that very owner, nothing at all in every doubt, and
// no login that waits or fails for it. A host takes a missing field as unsure (RT-6.64 step 2).

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// keyListLab is a lab whose anchors come from a real directory; login logs an agent of alice's in
// and returns its attestation.
func keyListLab(t *testing.T) (l *lab, dir *directory.Store, login func() (string, Attestation)) {
	t.Helper()
	l = newLab(t)
	nc, _ := l.admin()
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if dir, err = directory.Open(ctx5(t), js, "", false); err != nil {
		t.Fatal(err)
	}
	f := &fakeAttester{}
	l.svc.SetAttester(f)
	l.svc.SetAnchors(directory.Anchors{Store: dir})
	return l, dir, func() (string, Attestation) {
		t.Helper()
		if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil); err != nil {
			t.Fatal(err)
		}
		p, att := lastAttestation(t, f)
		return string(p.body), att
	}
}

func TestTheAttestationSaysWhetherAKeyListWasEverKeptForTheOwner(t *testing.T) {
	_, dir, login := keyListLab(t)
	if body, _ := login(); !strings.Contains(body, `"owner_key_list":"never"`) {
		t.Fatalf("a person who never had a key: %s", body)
	}
	keys := annKeys()
	keys.Sub = "sub-alice"
	rev, err := dir.PutPersonKeys(ctx5(t), keys, 0)
	if err != nil {
		t.Fatal(err)
	}
	if body, _ := login(); !strings.Contains(body, `"owner_key_list":"listed"`) {
		t.Fatalf("the credential after the first key: %s", body)
	}
	keys.Keys = nil
	if _, err := dir.PutPersonKeys(ctx5(t), keys, rev); err != nil {
		t.Fatal(err)
	}
	if body, _ := login(); !strings.Contains(body, `"owner_key_list":"listed"`) {
		t.Fatalf("every key removed: %s", body)
	}
}

// #770: the record says that the agent gets people's remarks exactly when its hello asked for them.
func TestTheAttestationSaysWhetherTheAgentGetsRemarks(t *testing.T) {
	l := newLab(t)
	f := &fakeAttester{}
	l.svc.SetAttester(f)
	for _, reads := range []bool{false, true, false} {
		if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home", Remarks: remarksField(reads)}, nil); err != nil {
			t.Fatal(err)
		}
		p, att := lastAttestation(t, f)
		if att.Remarks != reads || strings.Contains(string(p.body), "remarks") != reads {
			t.Errorf("reads %v: %s", reads, p.body)
		}
	}
}

// remarksField is a hello's "remarks" with this value.
func remarksField(reads bool) json.RawMessage {
	return json.RawMessage(strconv.FormatBool(reads))
}

// A "remarks" that is no boolean is a no and never refuses the login.
func TestARemarksFieldOfTheWrongTypeNeverRefusesTheLogin(t *testing.T) {
	l := newLab(t)
	f := &fakeAttester{}
	l.svc.SetAttester(f)
	for _, raw := range []string{`"true"`, `1`, `{}`, `[true]`, `null`} {
		hello := Hello{Home: "home", Remarks: json.RawMessage(raw)}
		if _, err := l.connect("alice", l.realm.Token("alice", nil), hello, nil); err != nil {
			t.Fatalf("remarks %s: %v", raw, err)
		}
		if p, att := lastAttestation(t, f); att.Remarks {
			t.Errorf("remarks %s: %s", raw, p.body)
		}
	}
}

// stubKeys is the directory with its word on a key list replaced.
type stubKeys struct {
	directory.Anchors
	kept func(ctx context.Context, who directory.Identity) (bool, error)
}

func (s stubKeys) KeyListKept(ctx context.Context, who directory.Identity) (bool, error) {
	return s.kept(ctx, who)
}

// In every doubt the login goes on and the record says nothing of a key list.
func TestInDoubtTheAttestationSaysNothingOfAKeyList(t *testing.T) {
	l, dir, login := keyListLab(t)
	silent := func(name string, a Anchors) {
		t.Helper()
		l.svc.SetAnchors(a)
		if body, att := login(); att.OwnerKeyList != "" || strings.Contains(body, "owner_key_list") {
			t.Errorf("%s: %s", name, body)
		}
	}
	silent("no directory", nil)
	silent("no key lister", fixedAnchor("alice"))
	silent("a read error", stubKeys{directory.Anchors{Store: dir}, func(context.Context, directory.Identity) (bool, error) {
		return false, errors.New("directory down")
	}})
	silent("a read error that claims a list", stubKeys{directory.Anchors{Store: dir}, func(context.Context, directory.Identity) (bool, error) {
		return true, errors.New("directory down")
	}})
	silent("an unknown owner", stubKeys{directory.Anchors{Store: dir}, func(ctx context.Context, who directory.Identity) (bool, error) {
		who.Sub = "sub-nobody"
		return dir.KeyListKept(ctx, who)
	}})
	if !strings.Contains(l.logs.String(), "key list not read") {
		t.Error("a doubt is not logged")
	}
	// A directory that does not answer costs the budget, not the login.
	var budget time.Duration
	silent("a read out of time", stubKeys{directory.Anchors{Store: dir}, func(ctx context.Context, _ directory.Identity) (bool, error) {
		end, ok := ctx.Deadline()
		if !ok {
			return false, errors.New("no deadline")
		}
		budget = time.Until(end)
		<-ctx.Done()
		return false, ctx.Err()
	}})
	if budget <= 0 || budget > keyListBudget {
		t.Errorf("the read may take %v", budget)
	}
}

// The bound on a stale "never": the question is about the attested owner, and it is asked after the
// time `exp` counts from. So a first key stored after the read finds a record that ends within
// Lifetime.
func TestANeverEndsWithinTheCredentialsLifeAfterTheFirstKey(t *testing.T) {
	l, dir, login := keyListLab(t)
	var asked time.Time
	var who directory.Identity
	l.svc.SetAnchors(stubKeys{directory.Anchors{Store: dir}, func(_ context.Context, id directory.Identity) (bool, error) {
		asked, who = time.Now(), id
		return false, nil
	}})
	_, att := login()
	if who.Sub != "sub-alice" || who.Anchor != att.Owner.Anchor {
		t.Fatalf("asked for %+v, attested %+v", who, att.Owner)
	}
	if att.OwnerKeyList != KeyListNever {
		t.Fatalf("attestation %+v", att)
	}
	if end := asked.Add(Lifetime).Unix(); att.Exp > end || att.Exp-att.Iat != int64(Lifetime.Seconds()) {
		t.Errorf("read at %d, the record holds from %d to %d, after %d", asked.Unix(), att.Iat, att.Exp, end)
	}
}

// The field survives the cut to the stream's message size, which takes trusted entries alone.
func TestTheCutKeepsWhatIsSaidOfTheKeyList(t *testing.T) {
	long := strings.Repeat("x", 64)
	a := Attestation{V: 1, Agent: "agent-x", Owner: directory.Trusted{Anchor: long, Name: long}, OwnerKeyList: KeyListNever, Iat: 1, Exp: 2}
	for i := range directory.MaxTrusted {
		a.Trusted = append(a.Trusted, directory.Trusted{Anchor: long, Name: "n" + strconv.Itoa(i) + long[:60]})
	}
	b, err := a.encode()
	if err != nil || len(b) > MaxAttestation {
		t.Fatalf("%d bytes, %v", len(b), err)
	}
	var got Attestation
	if err := json.Unmarshal(b, &got); err != nil {
		t.Fatal(err)
	}
	if !got.Cut || got.OwnerKeyList != KeyListNever {
		t.Errorf("cut %v, owner_key_list %q", got.Cut, got.OwnerKeyList)
	}
}

// RT-6.41: what the login service writes is the fixture the hosts' rows read, today's reader and
// the older hosts' own code (mcp/tests/test_attest_older_hosts.py).
func TestTheAttestationIsTheHostFixture(t *testing.T) {
	const agent = "q7k2m9x4p3r5t6v2w3y4z5a6b"
	now := time.Unix(1800000000, 0) // as the home state record's fixture
	private := false
	f := &fakeAttester{}
	s := &Service{cfg: Config{Subjects: Subjects{Presence: "presence"}}, log: slog.New(slog.DiscardHandler)}
	if _, err := s.attest(context.Background(), f, nil, Attestation{Agent: agent, Home: "home", Alias: "alice-shop-q7k2",
		HomeOwner: "alice", HomePublic: &private, OwnerKeyList: KeyListNever,
		Owner: directory.Trusted{Anchor: "alice", Name: "alice"}, Iat: now.Unix(), Exp: now.Add(Lifetime).Unix()},
		[]string{"alice", "bob"}, false); err != nil {
		t.Fatal(err)
	}
	checkLoginRecord(t, "attestation.json", f.got[0].body)
}

// The question needs no right beyond the ones the example configuration gives the service's
// JetStream user: refused, it would leave the field out at every login, seen in the log only.
func TestTheKeyListQuestionRunsWithTheExamplesRights(t *testing.T) {
	opts, k := exampleConfig(t)
	nc, denied := startExample(t, opts, k)
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := directory.Open(ctx5(t), js, "", false)
	if err != nil {
		t.Fatal(err)
	}
	ann, err := dir.Login(ctx5(t), "sub-ann", "ann", "ann")
	if err != nil {
		t.Fatal(err)
	}
	if kept, err := dir.KeyListKept(ctx5(t), ann); err != nil || kept {
		t.Fatalf("a person who never had a key list: %v, %v", kept, err)
	}
	noViolation(t, nc, denied, 100*time.Millisecond)
}
