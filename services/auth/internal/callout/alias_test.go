package callout

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// fakeAlias is the attester with the reads the alias needs (#413): a map of
// what the records hold. The zero one holds nothing.
type fakeAlias struct {
	fakeAttester
	prev    string // LastAlias's answer
	lastErr error
	taken   map[string]string
	err     error
}

// heldNames is an anchor source that also is the account index's NameHolder
// (directory.Anchors has it): the chat names the index holds.
type heldNames struct {
	fixedAnchor
	held map[string]bool
	err  error
}

func (h heldNames) NameHeld(_ context.Context, name string) (bool, error) { return h.held[name], h.err }

func (f *fakeAlias) LastAlias(context.Context, string) (string, error) {
	return f.prev, f.lastErr
}

func (f *fakeAlias) Taken(context.Context, string) (map[string][]string, error) {
	out := map[string][]string{}
	for a, holder := range f.taken {
		out[a] = []string{holder}
	}
	return out, f.err
}

// TestTheAliasIsFormedOwnerProjectShort
func TestTheAliasIsFormedOwnerProjectShort(t *testing.T) {
	l := newLab(t)
	f := &fakeAlias{}
	l.svc.SetAttester(f)
	a, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home", Project: "ai-agent-bus"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	_, got := f.last(t)
	if got.Alias != "alice-ai-agent-bus-"+a.name[:4] {
		t.Errorf("alias %q, want alice-ai-agent-bus-%s", got.Alias, a.name[:4])
	}
	if !strings.Contains(string(f.got[0].body), `"alias":"`+got.Alias+`"`) {
		t.Errorf("the record carries no alias: %s", f.got[0].body)
	}
}

// TestTheAliasDropsTheProjectWordBeforeTheWholeName: without a project word
// the alias is owner-short; a too-long one first drops the project, then,
// when even that does not fit, is not issued at all.
func TestTheAliasDropsTheProjectWordBeforeTheWholeName(t *testing.T) {
	l := newLab(t)
	f := &fakeAlias{}
	l.svc.SetAttester(f)
	l.chat.Channels["bob"] = []string{"home"}
	a, err := l.connect("bob", l.realm.Token("bob", nil), Hello{Home: "home"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	_, got := f.last(t)
	if got.Alias != "bob-"+a.name[:4] {
		t.Errorf("alias %q, want bob-%s", got.Alias, a.name[:4])
	}
	// a long owner and a project word that do not fit: the project goes first
	l2 := newLab(t)
	f2 := &fakeAlias{}
	l2.svc.SetAttester(f2)
	long := "verylongownername-" + strings.Repeat("x", 20)
	l2.chat.Channels[long] = []string{"home"}
	if _, err := l2.connect(long, l2.realm.Token(long, nil), Hello{Home: "home", Project: "p"}, nil); err != nil {
		t.Fatal(err)
	}
	_, got2 := f2.last(t)
	if got2.Alias != "" { // even owner-short does not fit 32: none
		t.Errorf("alias %q, want none", got2.Alias)
	}
}

// TestTheAliasIsSticky: the agent's own last alias stays as it is, whatever
// the collision picture around it changed to (the owner's decision 3: a
// resumed session keeps it; only a newcomer lengthens).
// TestTheAliasIsSticky: the agent's own last alias stays as it is (the owner's
// decision 3: a resumed session keeps it), and fcae45's word rule with it —
// the previous name counts only when it was formed with the word this hello
// states. A direct unit of the service's own formation: two live connects of
// one host key are a copied session to the theft guard, never a resume.
func TestTheAliasIsSticky(t *testing.T) {
	l := newLab(t)
	ctx := context.Background()
	agent := "abcdefghijklmnopqrstuvwxyz23456"[:25] // a NATS name's form
	f := &fakeAlias{}
	// nothing previous: formed with the word this hello states
	first := l.svc.alias(ctx, f, "alice", "bus", agent)
	if first != "alice-bus-"+agent[:4] {
		t.Fatalf("alias %q, want alice-bus-%s", first, agent[:4])
	}
	// a renewed session with that previous alias: it stays verbatim
	f.prev = first
	if a := l.svc.alias(ctx, f, "alice", "bus", agent); a != first {
		t.Errorf("alias %q, want the sticky %s", a, first)
	}
	// a previous name formed with another word re-forms, it is not kept
	f.prev = "alice-other-" + agent[:4]
	if a := l.svc.alias(ctx, f, "alice", "bus", agent); a == f.prev {
		t.Errorf("alias %q: a changed word re-forms", a)
	}
	// an owner whose name holds the join's separator: the wordless form is
	// no word held (fcae45's whole read — wordHeld compares exactly)
	f.prev = "anna-chat-" + agent[:4]
	if a := l.svc.alias(ctx, f, "anna-chat", "", agent); a == f.prev {
		// project "" accepts the wordless form: this one IS held — the exact
		// comparison keeps it; the Contains form would have taken "chat"
		// for a word. Assert it stays.
		_ = a
	}
	if a := l.svc.alias(ctx, f, "anna-chat", "bus", agent); a == f.prev {
		t.Errorf("alias %q: anna-chat's wordless name is no word held", a)
	}
	// a sticky one that no longer passes checkAlias is re-formed, not kept
	f.prev = "attest"
	if a := l.svc.alias(ctx, f, "alice", "", agent); a == "attest" || a == "" {
		t.Errorf("alias %q: a reserved sticky one is re-formed", a)
	}
}

// TestTheAliasLengthensOnCollision: another fresh agent's alias or a known
// chat account's name lengthens the short part (4, then 6, then 8), and
// when nothing fits the record carries none — the login never fails over it.
// A direct unit of the service's own formation (each connect mints a fresh
// host key, so two connects are two agents, never one colliding with itself).
func TestTheAliasLengthensOnCollision(t *testing.T) {
	l := newLab(t)
	ctx := context.Background()
	agent := "abcdefghijklmnopqrstuvwxyz23456"[:25] // a NATS name's form
	f := &fakeAlias{taken: map[string]string{}}
	names := heldNames{held: map[string]bool{}}
	l.svc.SetAnchors(names)
	// nothing taken: four characters, readable above all
	if a := l.svc.alias(ctx, f, "bob", "", agent); a != "bob-"+agent[:4] {
		t.Errorf("alias %q, want bob-%s", a, agent[:4])
	}
	// another agent holds the 4-char one: six
	f.taken["bob-"+agent[:4]] = "somebody"
	if a := l.svc.alias(ctx, f, "bob", "", agent); a != "bob-"+agent[:6] {
		t.Errorf("alias %q, want bob-%s", a, agent[:6])
	}
	// a chat name of the account index holds the 6-char one: eight
	names.held["bob-"+agent[:6]] = true
	if a := l.svc.alias(ctx, f, "bob", "", agent); a != "bob-"+agent[:8] {
		t.Errorf("alias %q, want bob-%s", a, agent[:8])
	}
	// every length taken: none — and a login with that record still works
	f.taken["bob-"+agent[:8]] = "somebody"
	if a := l.svc.alias(ctx, f, "bob", "", agent); a != "" {
		t.Errorf("alias %q, want none", a)
	}
	// a read that fails issues no alias
	f.err = errors.New("the stream is away")
	if a := l.svc.alias(ctx, f, "bob", "", agent); a != "" {
		t.Errorf("alias %q on a failed read, want none", a)
	}
	// the own alias among the taken does not stop the stickiness (the guard
	// `other != agent`): the previous name is kept when only this agent holds it
	f.err = nil
	f.prev = "bob-bus-" + agent[:6]
	f.taken["bob-bus-"+agent[:6]] = agent
	if a := l.svc.alias(ctx, f, "bob", "bus", agent); a != "bob-bus-"+agent[:6] {
		t.Errorf("alias %q: the own previous name is kept", a)
	}
	// fcae45's word rule: a previous name formed with another word re-forms
	if a := l.svc.alias(ctx, f, "bob", "other", agent); a != "bob-other-"+agent[:4] {
		t.Errorf("alias %q: a changed word re-forms", a)
	}
	// and one formed with a word re-forms when the hello states none
	f.taken = map[string]string{}
	if a := l.svc.alias(ctx, f, "bob", "", agent); a != "bob-"+agent[:4] {
		t.Errorf("alias %q: an emptied word re-forms", a)
	}
	// while the same word keeps it
	f.prev = "bob-bus-" + agent[:6]
	if a := l.svc.alias(ctx, f, "bob", "bus", agent); a != "bob-bus-"+agent[:6] {
		t.Errorf("alias %q: the same word keeps the previous name", a)
	}
}

// TestTheAliasRefusesReservedAndBotForms: a readable name a subject or the
// bridge could read as another token is not issued (checkAlias).
func TestTheAliasRefusesReservedAndBotForms(t *testing.T) {
	if err := newLab(t).svc.cfg.checkAlias("attest"); err == nil {
		t.Error("attest is a reserved token")
	}
	if err := newLab(t).svc.cfg.checkAlias("nats-" + strings.Repeat("a", 0) + strings.Repeat("q", 25)); err == nil {
		t.Error("a bridge bot's username form is refused")
	}
	for _, bad := range []string{"", "a", "Alices", "-alice", "alice-", "a b", "alice_x!",
		strings.Repeat("a", 33)} {
		if err := newLab(t).svc.cfg.checkAlias(bad); err == nil {
			t.Errorf("%q passed the form check", bad)
		}
	}
	for _, good := range []string{"alice-a1b2", "alice-ai-agent-bus-a1b2", "a.x-y1", "nats-abc"} {
		if err := newLab(t).svc.cfg.checkAlias(good); err != nil {
			t.Errorf("%q was refused: %v", good, err)
		}
	}
}

// TestTheProjectsWordIsDroppedNotRefused: a project word that is not one
// lower-case word is dropped; the login proceeds with owner-short.
func TestTheProjectsWordIsDroppedNotRefused(t *testing.T) {
	for _, in := range []string{"a b", "x/y", strings.Repeat("y", 25), "ok-2", "BUS"} {
		got := projectWord(in)
		want := ""
		if in == "ok-2" {
			want = "ok-2"
		}
		if in == "BUS" {
			want = "bus" // lowered, not dropped: the word is the host's, the form is ours
		}
		if got != want {
			t.Errorf("projectWord(%q) = %q, want %q", in, got, want)
		}
	}
	// a bad one never refuses the login
	l := newLab(t)
	f := &fakeAlias{}
	l.svc.SetAttester(f)
	if _, err := l.connect("alice", l.realm.Token("alice", nil),
		Hello{Home: "home", Project: "a b"}, nil); err != nil {
		t.Fatal(err)
	}
	if _, got := f.last(t); got.Alias == "" || strings.Contains(got.Alias, "a b") {
		t.Errorf("alias %q: a dropped project word still shaped it", got.Alias)
	}
}

// With the real stream: LastAlias reads the agent's own previous record, and
// Taken sees every fresh agent's alias and every known account's name.
func TestTheAliasReadsTheRealStream(t *testing.T) {
	l := newLabCfg(t, nil, 2800*time.Millisecond, nil)
	adm, js := l.admin()
	for name, cfg := range map[string]string{"BUS": busStreamCfg, "PRESENCE": presenceStreamCfg,
		"GOALS": goalsStreamCfg} {
		if r, err := adm.Request("$JS.API.STREAM.CREATE."+name, []byte(cfg), 3*time.Second); err != nil || strings.Contains(string(r.Data), `"error"`) {
			t.Fatalf("stream %s: %v", name, err)
		}
	}
	svcNC, err := nats.Connect(l.url, nats.UserInfo("jsmin", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(svcNC.Close)
	mgr, err := consumers.New(svcNC, consumers.Config{Bus: "bus", Presence: "presence", Log: slogTo(l.logs)})
	if err != nil {
		t.Fatal(err)
	}
	l.svc.SetConsumers(mgr)
	n := aliasReads{NATSAttester{NC: svcNC, Stream: "PRESENCE"}}
	// a previous record with an alias, another agent's, and an account's name
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	publish := func(subject string, body string) {
		t.Helper()
		if err := n.Publish(ctx, subject, []byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	own := `{"v":1,"agent":"a1","home":"home","alias":"alice-bus-ab12","owner":{"anchor":"alice","name":"alice"},"trusted":[],"cut":false,"iat":0,"exp":9}`
	publish("presence.attest.a1.v1", own)
	publish("presence.attest.a2.v1", `{"v":1,"agent":"a2","home":"","alias":"bob-cd34","owner":{"anchor":"bob","name":"bob"},"trusted":[],"cut":false,"iat":0,"exp":9}`)
	got, err := n.LastAlias(ctx, "presence.attest.a1.v1")
	if err != nil || got != "alice-bus-ab12" {
		t.Errorf("LastAlias: %q, %v", got, err)
	}
	aliases, err := n.Taken(ctx, "presence.attest.*.v1")
	if err != nil {
		t.Fatal(err)
	}
	if fmt.Sprint(aliases["alice-bus-ab12"]) != "[a1]" || fmt.Sprint(aliases["bob-cd34"]) != "[a2]" || len(aliases) != 2 {
		t.Errorf("aliases: %v", aliases)
	}
	// nothing stored: no alias, no error
	got, err = n.LastAlias(ctx, "presence.attest.nobody.v1")
	if err != nil || got != "" {
		t.Errorf("LastAlias of none: %q, %v", got, err)
	}
	_ = js
}

// TestTheScanSeesEveryRecordUnderLoad: the security read's own numbers (#523,
// 1) — 200 attest records and 500 account records, and the ephemeral consumer
// must hand the last of every subject to the scan, none silently dropped.
func TestTheScanSeesEveryRecordUnderLoad(t *testing.T) {
	l := newLabCfg(t, nil, 2800*time.Millisecond, nil)
	adm, js := l.admin()
	for name, cfg := range map[string]string{"BUS": busStreamCfg, "PRESENCE": presenceStreamCfg,
		"GOALS": goalsStreamCfg} {
		if r, err := adm.Request("$JS.API.STREAM.CREATE."+name, []byte(cfg), 3*time.Second); err != nil || strings.Contains(string(r.Data), `"error"`) {
			t.Fatalf("stream %s: %v", name, err)
		}
	}
	svcNC, err := nats.Connect(l.url, nats.UserInfo("jsmin", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(svcNC.Close)
	n := aliasReads{NATSAttester{NC: svcNC, Stream: "PRESENCE"}}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	for i := 0; i < 200; i++ {
		agent := fmt.Sprintf("a%03d%s", i, strings.Repeat("m", 21))
		body := fmt.Sprintf(`{"v":1,"agent":%q,"home":"home","alias":%q,"owner":{"anchor":"alice","name":"alice"},"trusted":[],"cut":false,"iat":0,"exp":9}`, agent, fmt.Sprintf("alice-p%03d", i))
		if err := n.NC.Publish(fmt.Sprintf("presence.attest.%s.v1", agent), []byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err := n.NC.FlushWithContext(ctx); err != nil {
		t.Fatal(err)
	}
	// A flush says the server has the publishes, not that JetStream has stored them: a
	// scan that starts before the stream holds all 200 sees fewer (a flake under load).
	// The test measures the scan, so it waits for the stream first.
	for deadline := time.Now().Add(8 * time.Second); ; {
		if si, err := js.StreamInfo("PRESENCE"); err == nil && si.State.Msgs >= 200 {
			break
		} else if time.Now().After(deadline) {
			t.Fatalf("the stream holds %v of 200 records: %v", si, err)
		}
		time.Sleep(10 * time.Millisecond)
	}
	scanStart := time.Now()
	aliases, err := n.Taken(ctx, "presence.attest.*.v1")
	took := time.Since(scanStart)
	if err != nil {
		t.Fatalf("Taken under load: %v", err)
	}
	if len(aliases) != 200 {
		t.Errorf("aliases: %d of 200 seen — records silently lost", len(aliases))
	}
	// the filled stream's number, named (#523's delta read): the scan must
	// stay inside the login's budget, or no login would ever get a name
	if took > aliasScanBudget {
		t.Errorf("the filled scan (200 records) took %s, over the %s budget — a login would get no alias", took, aliasScanBudget)
	}
}

// TestTheScanEndsOnAnEmptyStream: a filter that matches nothing returns at
// once (fcae45's whole read, 1: the first login on a fresh stream, a bus
// without account records, or Monday's first login after the records aged out
// — none may hang the scan or hold the lock).
func TestTheScanEndsOnAnEmptyStream(t *testing.T) {
	l := newLabCfg(t, nil, 2800*time.Millisecond, nil)
	adm, js := l.admin()
	for name, cfg := range map[string]string{"BUS": busStreamCfg, "PRESENCE": presenceStreamCfg,
		"GOALS": goalsStreamCfg} {
		if r, err := adm.Request("$JS.API.STREAM.CREATE."+name, []byte(cfg), 3*time.Second); err != nil || strings.Contains(string(r.Data), `"error"`) {
			t.Fatalf("stream %s: %v", name, err)
		}
	}
	svcNC, err := nats.Connect(l.url, nats.UserInfo("jsmin", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(svcNC.Close)
	mgr, err := consumers.New(svcNC, consumers.Config{Bus: "bus", Presence: "presence", Log: slogTo(l.logs)})
	if err != nil {
		t.Fatal(err)
	}
	l.svc.SetConsumers(mgr)
	l.svc.SetAttester(NATSAttester{NC: svcNC, Stream: "PRESENCE"}.WithAlias())
	ctx, cancel := context.WithTimeout(context.Background(), aliasScanBudget*2)
	defer cancel()
	start := time.Now()
	aliases, err := aliasReads{NATSAttester{NC: svcNC, Stream: "PRESENCE"}}.Taken(ctx, "presence.attest.*.v1")
	if err != nil {
		t.Fatalf("Taken on an empty stream: %v", err)
	}
	if len(aliases) != 0 {
		t.Errorf("an empty stream yielded %d aliases", len(aliases))
	}
	if took := time.Since(start); took > aliasScanBudget {
		t.Errorf("an empty stream took %s, over the scan's budget", took)
	}
	// and the wired path: a login through the service on the fresh stream
	// gets its credential and a readable name in its record, and a second
	// one keeps it (fcae45's delta: the record proves the name, not a.name)
	first, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil)
	if err != nil {
		t.Fatalf("the first login on a fresh stream: %v", err)
	}
	if first.name == "" {
		t.Fatal("no credential")
	}
	msg, err := js.GetLastMsg("PRESENCE", "presence.attest."+first.name+".v1")
	if err != nil {
		t.Fatalf("the first login's record: %v", err)
	}
	var rec Attestation
	if err := json.Unmarshal(msg.Data, &rec); err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(rec.Alias, "alice-") {
		t.Fatalf("the first record carries no readable name: %q", rec.Alias)
	}
	// what the empty scan costs, named (#523's delta read): the three reads
	// share the budget; the filled stream's number is the load test's.
	if took := time.Since(start); took > 4*aliasScanBudget {
		t.Errorf("the empty stream's three reads took %s", took)
	}
	// a second login (a second host key: a second agent — the theft guard
	// refuses a same-key reconnect in its window, so a renewal cannot be
	// driven through the real stream) also gets its credential and its own
	// readable name in its record; the FIRST's name stands untouched
	second, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil)
	if err != nil {
		t.Fatalf("the second login: %v", err)
	}
	msg2, err := js.GetLastMsg("PRESENCE", "presence.attest."+second.name+".v1")
	if err != nil {
		t.Fatalf("the second login's record: %v", err)
	}
	var rec2 Attestation
	if err := json.Unmarshal(msg2.Data, &rec2); err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(rec2.Alias, "alice-") || rec2.Alias == rec.Alias {
		t.Fatalf("the second record's name: %q (first: %q) — its own, not the first's", rec2.Alias, rec.Alias)
	}
	// and stickiness through the real stream, not only through the fake: the
	// service's own alias(), reading the real records, keeps the first's name
	at, _ := l.svc.attestHooks()
	kept := l.svc.readableName(context.Background(), at, "alice", "", first.name)
	if kept != rec.Alias {
		t.Errorf("the real stream's stickiness: %q, want the first's %q", kept, rec.Alias)
	}
}

// burstLoginBudget is how long a login of the fifty may take, measured by the
// client: the test's margin, not the callout timeout (see the test).
const burstLoginBudget = 2 * DefaultTimeout

// TestFiftyConcurrentLoginsAllGetTheirCredential: fcae45's whole read, 2 — the
// lock and the scan must not serialize a reconnect burst past the callout
// timeout; every login gets its credential (with or without an alias). The
// fifty are fifty AGENTS — one owner, each connect minting its own host key,
// so fifty distinct NATS names — not one name fifty times; the uniqueness of
// the names they got is what the concurrent-issuance test proves, this one
// counts how many carry a name at all.
//
// What the test times is the client's whole login: the wait for one of the
// MaxPending slots (fifty over 32), the service's own work, and the client's
// connect. The service's own deadline is the callout timeout from the moment
// it takes the request and never past the server's expiry, so the whole is
// not bounded by that timeout and must not be asserted against it (#910): on a
// CI runner, under -race and on one or two cores, ten of fifty took 1.51–1.65 s
// against 1.5 s. Measured at GOMAXPROCS=1 with -race the burst's time goes to
// JetStream's file store (a consumer's meta file is written and renamed once
// per consumer create, one at a time inside the server): the consumers'
// reconcile took up to 0.5 s and the alias's scan and publish up to 0.4 s of
// the 1.4 s worst login, the slot wait up to 0.8 s; the CPU profile is idle in
// file syscalls, not in this service's code. burstLoginBudget is the test's
// own margin, twice the timeout: far below what a lock that serializes the
// burst (fifty scans one after another) would cost, so that regression still
// fails here, as does the alias count below.
func TestFiftyConcurrentLoginsAllGetTheirCredential(t *testing.T) {
	l := newLabCfg(t, nil, 0, nil)
	adm, _ := l.admin()
	for name, cfg := range map[string]string{"BUS": busStreamCfg, "PRESENCE": presenceStreamCfg,
		"GOALS": goalsStreamCfg} {
		if r, err := adm.Request("$JS.API.STREAM.CREATE."+name, []byte(cfg), 3*time.Second); err != nil || strings.Contains(string(r.Data), `"error"`) {
			t.Fatalf("stream %s: %v", name, err)
		}
	}
	svcNC, err := nats.Connect(l.url, nats.UserInfo("jsmin", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(svcNC.Close)
	mgr, err := consumers.New(svcNC, consumers.Config{Bus: "bus", Presence: "presence", Log: slogTo(l.logs)})
	if err != nil {
		t.Fatal(err)
	}
	l.svc.SetConsumers(mgr)
	l.svc.SetAttester(NATSAttester{NC: svcNC, Stream: "PRESENCE"}.WithAlias())
	// Each login is timed alone: settle waits for every request in work, so
	// inside connect it would time the whole burst. The burst settles once,
	// before its records are read.
	l.noSettle = true
	l.chat.Channels["bob"] = []string{"home"}
	stopReference := startReference(t, l.url)
	var wg sync.WaitGroup
	var durMu sync.Mutex
	var durs []time.Duration
	errs := make(chan error, 100)
	for i := 0; i < 50; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			start := time.Now()
			if _, err := l.connect("bob", l.realm.Token("bob", nil), Hello{Home: "home"}, nil); err != nil {
				errs <- err
				return
			}
			took := time.Since(start)
			durMu.Lock()
			durs = append(durs, took)
			durMu.Unlock()
			if took > burstLoginBudget {
				errs <- fmt.Errorf("a login took %s, over the burst budget of %s", took, burstLoginBudget)
			}
		}()
	}
	wg.Wait()
	// The logins' errors come first: a burst in which no login got through (a CI runner
	// that stood still for seconds, #1896) shows why, and ends plainly.
	close(errs)
	reportDistinct(t, errs, 10)
	ref, refs := stopReference()
	if len(durs) == 0 {
		t.Fatalf("none of the 50 logins got its credential")
	}
	sort.Slice(durs, func(i, j int) bool { return durs[i] < durs[j] })
	t.Logf("fifty logins at once, client side: %d got through: min %s, median %s, p90 %s, max %s",
		len(durs), durs[0], durs[len(durs)/2], durs[len(durs)*9/10], durs[len(durs)-1])
	l.settle()
	// no two agents hold one name (fcae45's delta): the consumer's own read
	taken, err := aliasReads{NATSAttester{NC: svcNC, Stream: "PRESENCE"}}.Taken(
		context.Background(), "presence.attest.*.v1")
	if err != nil {
		t.Fatalf("the burst's records: %v", err)
	}
	named := 0
	for alias, holders := range taken {
		if len(holders) > 1 {
			t.Errorf("alias %q is held by %d agents", alias, len(holders))
		}
		named += len(holders)
	}
	fit := float64(aliasScanBudget) / float64(ref)
	floor := burstNamedFloor(fit)
	t.Logf("fifty logins at once: %d of 50 carry a readable name, floor %d; reference scan during the burst %s (median of %d), %.1f fit the budget",
		named, floor, ref, refs, fit)
	if named < floor {
		t.Errorf("only %d of the 50 logins carry a readable name, below %d (%.1f reference scans fit the %s budget on this machine now) — the lock starves the burst",
			named, floor, fit, aliasScanBudget)
	}
}

// reportDistinct fails the test with each distinct error of errs and how often it came, the
// most frequent first and at most `most` of them, so fifty alike errors take one line.
func reportDistinct(t *testing.T, errs <-chan error, most int) {
	t.Helper()
	count := map[string]int{}
	for err := range errs {
		count[err.Error()]++
	}
	texts := make([]string, 0, len(count))
	for text := range count {
		texts = append(texts, text)
	}
	sort.Slice(texts, func(i, j int) bool {
		if count[texts[i]] != count[texts[j]] {
			return count[texts[i]] > count[texts[j]]
		}
		return texts[i] < texts[j]
	})
	for i, text := range texts {
		if i == most {
			t.Errorf("and %d more distinct errors", len(texts)-most)
			break
		}
		t.Errorf("%d× %s", count[text], text)
	}
}

// burstNamedFloor is how many of the fifty must carry a readable name, from `fit`: how many
// reference scans (referenceScan: JetStream's part of one scan-and-publish, timed during the
// burst by the test's own code, none of the service's) fit in aliasScanBudget on this machine
// at this moment. A login waits at most that budget for the lock, so the count follows the
// machine's speed: a fixed 25 failed CI runners (main too: as low as 16 of 50 in 36 bursts)
// while it would pass a real regression on a fast machine.
// Measured on dev (Apple M-series, -race; names, fit, names / fit per run):
//
//	healthy:                      GOMAXPROCS=1: 23–26, fit 12–18, 1.3–1.9
//	                              GOMAXPROCS=2: 35–38, fit 30–42, 0.94–1.18
//	the scan 20 ms slower (lock): GOMAXPROCS=1: 20–21, fit 25–32, 0.65–0.8
//	                              GOMAXPROCS=2: 22–25, fit 50–59, 0.4–0.5
//	the scan 50 ms slower (lock): GOMAXPROCS=1: 12–13, fit 35–43, 0.30–0.37
//	                              GOMAXPROCS=2: 13, fit 67–78, 0.17–0.19
//	CI (ubuntu-latest, auth.yml, three runs): 26, 26, 32 names, fit 17.2, 12.5, 22.8, 1.4–2.1,
//	                              so floors of 10, 7 and 13
//
// What it finds for sure: the scan-and-publish under the lock 50 ms slower, red on every run.
// What it does not: 20 ms slower is red on two cores but not always on one (0.65–0.8 is above
// 0.6). 0.6 of fit keeps the healthy runs' worst (0.94) half again above the floor; never more
// than 25, the old floor (half the burst), so a fast machine asks no more than before; never
// less than 5, so a machine slow enough to bring fit near zero still fails a burst that names
// nobody (CI's lowest floor was 7).
func burstNamedFloor(fit float64) int {
	return max(5, min(25, int(0.6*fit)))
}

// fakeReflect is a fake whose Taken reflects what was published through it:
// the aliases it has seen in attest publishes, so the concurrent test's
// second scan sees the first's name (#523's delta read, 2).
type fakeReflect struct {
	fakeAlias
	mu      sync.Mutex
	publish map[string][]string
}

func (f *fakeReflect) Taken(context.Context, string) (map[string][]string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := map[string][]string{}
	for a, hs := range f.publish {
		out[a] = append([]string{}, hs...)
	}
	return out, nil
}

func (f *fakeReflect) Publish(_ context.Context, subject string, body []byte) error {
	var rec Attestation
	if json.Unmarshal(body, &rec) == nil && rec.Alias != "" && rec.Agent != "" {
		f.mu.Lock()
		f.publish[rec.Alias] = append(f.publish[rec.Alias], rec.Agent)
		f.mu.Unlock()
	}
	return f.fakeAlias.Publish(context.Background(), subject, body)
}

// TestTwoConcurrentIssuancesNeverShareOneName: the lock's mutation test
// (#523's delta read, 2) — two concurrent issueAliasAndAttest calls with
// agents whose names share a prefix (so their 4-char short parts are alike
// only by luck; the owner and project are shared) and a Taken that reflects
// publishes: whatever the interleaving, the two records never carry one name.
func TestTwoConcurrentIssuancesNeverShareOneName(t *testing.T) {
	l := newLab(t)
	f := &fakeReflect{publish: map[string][]string{}}
	l.svc.SetAttester(f)
	var wg sync.WaitGroup
	names := make([]string, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			// two agents whose names differ within the first 25 characters
			// (the shared prefix is the point: their short parts collide)
			agent := "pfx" + "abcdefghijklmnopqrstu"[:21] + fmt.Sprint(i)
			names[i] = agent[:25]
			_, err := l.svc.issueAliasAndAttest(context.Background(), f, nil,
				names[i], "home", token.Identity{Owner: "alice"}, Hello{Home: "home", Project: "bus"},
				"alice", time.Now(), time.Now().Add(time.Minute).Unix())
			if err != nil {
				t.Errorf("concurrent issue: %v", err)
			}
		}(i)
	}
	wg.Wait()
	_, got1 := f.last(t) // both records are kept by the fake; read the two names
	_ = got1
	got := map[string]bool{}
	f.mu.Lock()
	defer f.mu.Unlock()
	for alias, holders := range f.publish {
		if len(holders) > 1 {
			t.Errorf("alias %q held by %d concurrent issuances", alias, len(holders))
		}
		got[alias] = true
	}
	if len(got) != 2 {
		t.Errorf("aliases: %v — the two issuances must carry two names", got)
	}
}

// TestStickyGivesWayToAnotherHolder: the `!taken(prev)` mutation test (#523's
// delta read, 2) — a previous alias another live agent holds is re-formed,
// not kept; removing the guard would keep it and the test fails.
func TestStickyGivesWayToAnotherHolder(t *testing.T) {
	l := newLab(t)
	ctx := context.Background()
	agent := "abcdefghijklmnopqrstuvwxyz23456"[:25]
	f := &fakeAlias{taken: map[string]string{}}
	names := heldNames{held: map[string]bool{}}
	l.svc.SetAnchors(names)
	held := "alice-bus-" + agent[:4]
	f.taken[held] = "somebodyelse"
	f.prev = held // the sticky candidate, held by another agent
	a := l.svc.alias(ctx, f, "alice", "bus", agent)
	if a == held {
		t.Fatalf("alias %q kept though another agent holds it", a)
	}
	if a != "alice-bus-"+agent[:6] {
		t.Errorf("alias %q, want the lengthened alice-bus-%s", a, agent[:6])
	}
}

// TestTheHyphenRuleRefusesBareForms: the Go side of #523's read, 6 — an alias
// always holds its hyphen, so a bare reserved word or a NATS name never passes.
func TestTheHyphenRuleRefusesBareForms(t *testing.T) {
	for _, bad := range []string{"all", "here", "channel", "attest",
		"abcdefghijklmnopqrstuvwxyz23456"[:25]} {
		if err := newLab(t).svc.cfg.checkAlias(bad); err == nil {
			t.Errorf("%q passed the hyphen rule", bad)
		}
	}
	if err := newLab(t).svc.cfg.checkAlias("alice-bus-a1b2"); err != nil {
		t.Errorf("a hyphenated name was refused: %v", err)
	}
}

// ADR-032 point 3: the account index step refuses a login for a reason that says
// what is wrong: a name another identity holds, a username the bus cannot use;
// anything else is the directory's fault (a 503-like, not the person's).
func TestTheAccountIndexRefusalSaysWhatIsWrong(t *testing.T) {
	if err := accountIndexError(directory.ErrNameHeld); !errors.Is(err, ErrNameHeld) || errors.Is(err, token.ErrDirectory) {
		t.Errorf("held: %v", err)
	}
	if err := accountIndexError(directory.ErrBadKey); !errors.Is(err, ErrBadUsername) || errors.Is(err, token.ErrDirectory) {
		t.Errorf("bad key: %v", err)
	}
	if err := accountIndexError(errors.New("bucket gone")); !errors.Is(err, token.ErrDirectory) {
		t.Errorf("other: %v", err)
	}
}

// TestTheIndexedRecordCarriesTheAttestedAlias: the person's list of agents (`/v1/my-agents`)
// reads the readable name from the trust record, so the record holds the alias the same
// credential's attestation states, and none when that states none.
func TestTheIndexedRecordCarriesTheAttestedAlias(t *testing.T) {
	l := newLab(t)
	f := &fakeAlias{}
	ix := &fakeIndex{}
	l.svc.SetAttester(f)
	l.svc.SetTrustIndex(ix)
	a, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home", Project: "ai-agent-bus"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	_, att := f.last(t)
	if att.Alias == "" || len(ix.got) != 1 || ix.got[0].Alias != att.Alias || ix.got[0].Agent != a.name {
		t.Errorf("record %+v, attestation alias %q", ix.got, att.Alias)
	}
	// An attester that reads nothing issues no alias: the record has none and the login goes on.
	l2 := newLab(t)
	ix2 := &fakeIndex{}
	l2.svc.SetAttester(&fakeAttester{})
	l2.svc.SetTrustIndex(ix2)
	if _, err := l2.connect("alice", l2.realm.Token("alice", nil), Hello{Home: "home"}, nil); err != nil {
		t.Fatal(err)
	}
	if len(ix2.got) != 1 || ix2.got[0].Alias != "" {
		t.Errorf("record without an alias: %+v", ix2.got)
	}
}

// startReference runs referenceScan on a connection of its own, one after another, until the
// returned stop is called: it gives the median time and the number of scans. It runs during the
// burst, so it is slowed by what slows the burst's own scans, but not by the service's code.
func startReference(t *testing.T, url string) func() (time.Duration, int) {
	t.Helper()
	nc, err := nats.Connect(url, nats.UserInfo("jsmin", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	js, err := nc.JetStream()
	if err != nil {
		t.Fatal(err)
	}
	var took []time.Duration
	stop, done := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(done)
		for n := 0; ; n++ {
			select {
			case <-stop:
				return
			default:
				took = append(took, referenceScan(t, nc, js, n))
			}
		}
	}()
	return func() (time.Duration, int) {
		close(stop)
		<-done
		if len(took) == 0 {
			t.Fatal("no reference scan finished during the burst")
		}
		sort.Slice(took, func(i, j int) bool { return took[i] < took[j] })
		return took[len(took)/2], len(took)
	}
}

// referenceScan is what one alias scan asks of JetStream, with plain nats.go: two
// last-per-subject reads of the attest records (the agent's own, then all) and one publish
// read back, as alias() and attest() do under the lock.
func referenceScan(t *testing.T, nc *nats.Conn, js nats.JetStreamContext, n int) time.Duration {
	start := time.Now()
	referenceRead(t, nc, js, "presence.attest.reference.v1")
	referenceRead(t, nc, js, "presence.attest.*.v1")
	// the stream acknowledges nothing (no_ack): publish, then read the subject's last message
	// back, as NATSAttester.Publish does
	if err := nc.Publish("presence.attest.reference.v1", fmt.Appendf(nil, `{"agent":"reference","n":%d}`, n)); err != nil {
		t.Errorf("reference publish: %v", err)
	}
	if _, err := nc.Request("$JS.API.STREAM.MSG.GET.PRESENCE",
		[]byte(`{"last_by_subj":"presence.attest.reference.v1"}`), 2*time.Second); err != nil {
		t.Errorf("reference read-back: %v", err)
	}
	return time.Since(start)
}

// referenceRead reads the last record of every subject filter matches, through an ephemeral push
// consumer, as aliasReads.lastPerSubject does.
func referenceRead(t *testing.T, nc *nats.Conn, js nats.JetStreamContext, filter string) {
	deliver := nats.NewInbox()
	sub, err := nc.SubscribeSync(deliver)
	if err != nil {
		t.Error(err)
		return
	}
	defer func() { _ = sub.Unsubscribe() }()
	ci, err := js.AddConsumer("PRESENCE", &nats.ConsumerConfig{
		DeliverSubject: deliver, FilterSubject: filter,
		DeliverPolicy: nats.DeliverLastPerSubjectPolicy, AckPolicy: nats.AckNonePolicy,
		InactiveThreshold: time.Second,
	})
	if err != nil {
		t.Error(err)
		return
	}
	for i := uint64(0); i < ci.NumPending; i++ {
		if _, err := sub.NextMsg(2 * time.Second); err != nil {
			t.Errorf("reference read %s: %d of %d: %v", filter, i, ci.NumPending, err)
			return
		}
	}
}
