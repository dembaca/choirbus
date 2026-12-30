package admin

import (
	"context"
	"encoding/json"
	"net/http"
	"slices"
	"strings"
	"sync"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// The console's read of a home's posts (#796, ADR-015's amendment of 2026-12-11): the route
// `POST /v1/post-read` takes the console's token only, a member of the home and nothing
// wider — an operator only as a member, a public home nobody's, a closed home nobody's —
// and hands the consumers manager the person's own name, the login and the one read.

// readRec is a PostReads that records what the route handed it.
type readRec struct {
	mu   sync.Mutex
	got  []readCall
	subs []string
}
type readCall struct {
	person, login string
	id            consumers.Identity
	want          consumers.ReadWant
}

func (r *readRec) EnsureRead(_ context.Context, person, login string, id consumers.Identity,
	want consumers.ReadWant) (consumers.ReadMade, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.got = append(r.got, readCall{person: person, login: login, id: id, want: want})
	r.subs = append(r.subs, id.Sub)
	return consumers.ReadMade{Read: "0123456789abcdef", Deliver: "deliver.person." + login +
		".thread.0123456789abcdef", Pending: 2, First: 1, Last: 5}, nil
}

func (r *readRec) calls() []readCall {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]readCall{}, r.got...)
}

// readEnv is the homes env with the read route wired to a recorder; rec nil: the route
// answers 501 (Config.Reads unset, not a typed nil).
func readEnv(t *testing.T, rec *readRec) *homesEnv {
	t.Helper()
	cfg := Config{PersonPrefix: "person-"}
	if rec != nil {
		cfg.Reads = rec
	}
	return setupHomes(t, cfg)
}

// a home of carol's with bob as a member and dave outside it, and its post ids.
func readHome(t *testing.T, e *homesEnv, over func(*directory.Channel)) (name string, ids []string) {
	t.Helper()
	e.create(t, e.console("carol", false), "devhome")
	c, rev, ok, err := e.store.Channel(ctx(t), "devhome")
	if err != nil || !ok {
		t.Fatalf("devhome: %v %v", ok, err)
	}
	c.Members = []string{"sub-bob"}
	if over != nil {
		over(&c)
	}
	if _, err := e.store.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	return "devhome", []string{"n1:devhome:3", "n1:devhome:7"}
}

const readLogin = "u" + "abcdefghijklmnopqrstuvwxyz234567" + "abcdefghijklmnopqrstuvw" // 56 tokens: a user nkey's form

func readAsk(t *testing.T, e *homesEnv, tok, body string) map[string]any {
	t.Helper()
	out := e.send(t, "POST", "/v1/post-read", tok, body, 200)
	var got map[string]any
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatal(err)
	}
	return got
}

// TestAReadTakesTheConsolesTokenAndAMembersRight: the console client's token of a member of
// the home reads; the bus client's token, a stranger's, a public home's stranger's and an
// operator's (not a member's) are refused; the person's own name, the login and the one read
// reach the consumers manager.
func TestAReadTakesTheConsolesTokenAndAMembersRight(t *testing.T) {
	rec := &readRec{}
	e := readEnv(t, rec)
	home, ids := readHome(t, e, nil)
	body := `{"login":"` + readLogin + `","home":"` + home + `","ids":["` + ids[0] + `","` + ids[1] + `"]}`
	got := readAsk(t, e, e.console("bob", false), body)
	if got["read"] != "0123456789abcdef" || got["deliver"] != "deliver.person."+readLogin+".thread.0123456789abcdef" ||
		got["pending"] != float64(2) || got["first"] != float64(1) || got["last"] != float64(5) {
		t.Fatalf("the read's answer: %v", got)
	}
	// the owner reads too
	readAsk(t, e, e.console("carol", false), body)
	calls := rec.calls()
	bob := anchorOfSub(t, e, "sub-bob")
	if len(calls) != 2 || calls[0].person != "person-"+strings.ReplaceAll(bob, ".", "~") ||
		calls[0].login != readLogin || calls[0].id.Sub != "sub-bob" || calls[0].id.Anchor != bob {
		t.Fatalf("what the manager was handed: %+v", calls[0])
	}
	if want := (consumers.ReadWant{Kind: consumers.ReadIds, Home: home, Ids: []uint64{3, 7}}); calls[0].want.Kind != want.Kind ||
		calls[0].want.Home != want.Home || !slices.Equal(calls[0].want.Ids, want.Ids) {
		t.Fatalf("the read wanted: %+v", calls[0].want)
	}
	// the bus client's token, a stranger's, an operator's: no member's right, no read
	for _, tok := range []string{e.admin, e.realm.Token("dave", nil)} {
		if out := e.send(t, "POST", "/v1/post-read", tok, body, 403); !strings.Contains(out, "member") &&
			!strings.Contains(out, "console's token") {
			t.Fatalf("a token outside the member's right: %s", out)
		}
	}
	// the bus client's token of a member is the route's refusal all the same: only the
	// console's client may ask for a read, no agent of the person reads as them
	if out := e.send(t, "POST", "/v1/post-read", e.realm.Token("bob", nil), body, 403); !strings.Contains(out, "console's token") {
		t.Fatalf("a member's bus client token: %s", out)
	}
	if out := e.send(t, "POST", "/v1/post-read", e.console("dave", true), body, 403); !strings.Contains(out, "member") {
		t.Fatalf("an operator outside the home: %s", out)
	}
	if got := len(rec.calls()); got != 2 {
		t.Fatalf("a refused read reached the manager: %d calls", got)
	}
	// no token at all
	e.send(t, "POST", "/v1/post-read", "", body, 401)
}

// TestAReadOfAClosedOrPublicHomeIsRefused: a halted and a retired home grant nothing to
// anyone, and a public home does not open its posts to a stranger.
func TestAReadOfAClosedOrPublicHomeIsRefused(t *testing.T) {
	for _, over := range []func(*directory.Channel){
		func(c *directory.Channel) { c.Halt = &directory.Halt{By: "sub-carol"} },
		func(c *directory.Channel) { c.Retired = &directory.Retired{By: "sub-carol"} },
	} {
		rec := &readRec{}
		e := readEnv(t, rec)
		home, ids := readHome(t, e, over)
		body := `{"login":"` + readLogin + `","home":"` + home + `","thread":"` + ids[0] + `"}`
		e.send(t, "POST", "/v1/post-read", e.console("carol", false), body, 403)
		if len(rec.calls()) != 0 {
			t.Fatalf("a closed home read: %+v", rec.calls())
		}
	}
	rec := &readRec{}
	e := readEnv(t, rec)
	home, ids := readHome(t, e, func(c *directory.Channel) { c.Public = true })
	body := `{"login":"` + readLogin + `","home":"` + home + `","thread":"` + ids[0] + `"}`
	e.send(t, "POST", "/v1/post-read", e.console("dave", false), body, 403)
	if len(rec.calls()) != 0 {
		t.Fatalf("a public home read by a stranger: %+v", rec.calls())
	}
}

// TestAReadNamesOneReadOfOneHome: the body names a login, a home and one of the three reads,
// its ids of that home and nothing else — `start` a thread read's cursor alone; anything
// else is a 400, the person without an identity record a 403.
func TestAReadNamesOneReadOfOneHome(t *testing.T) {
	rec := &readRec{}
	e := readEnv(t, rec)
	home, ids := readHome(t, e, nil)
	// the four reads reach the manager as they are
	readAsk(t, e, e.console("bob", false), `{"login":"`+readLogin+`","home":"`+home+`","thread":"`+ids[0]+`"}`)
	readAsk(t, e, e.console("bob", false), `{"login":"`+readLogin+`","home":"`+home+`","thread":"`+ids[0]+`","start":900}`)
	readAsk(t, e, e.console("bob", false), `{"login":"`+readLogin+`","home":"`+home+`","agent":"agent-a"}`)
	readAsk(t, e, e.console("bob", false), `{"login":"`+readLogin+`","home":"`+home+`","ids":["`+ids[1]+`"]}`)
	for i, want := range []consumers.ReadWant{
		{Kind: consumers.ReadThread, Home: home, Root: 3},
		{Kind: consumers.ReadThread, Home: home, Root: 3, Start: 900},
		{Kind: consumers.ReadLatest, Home: home, Agent: "agent-a"},
		{Kind: consumers.ReadIds, Home: home, Ids: []uint64{7}},
	} {
		got := rec.calls()[i].want
		if got.Kind != want.Kind || got.Home != want.Home || got.Agent != want.Agent ||
			got.Root != want.Root || got.Start != want.Start || !slices.Equal(got.Ids, want.Ids) {
			t.Fatalf("read %d wanted %+v, got %+v", i, want, got)
		}
	}
	// an agent's latest posts answer carries no cursor: the search was the service's own
	if got := readAsk(t, e, e.console("bob", false), `{"login":"`+readLogin+`","home":"`+home+`","agent":"agent-a"}`); got["first"] != nil || got["last"] != nil {
		t.Fatalf("the latest read's answer names the stream's ends: %v", got)
	}
	// a body that names two reads, none, a foreign id, a start outside a thread read, an id
	// without the bus's own prefix, or an unknown field
	for _, bad := range []string{
		`{"login":"` + readLogin + `","home":"` + home + `","thread":"` + ids[0] + `","agent":"a"}`,
		`{"login":"` + readLogin + `","home":"` + home + `"}`,
		`{"login":"` + readLogin + `","home":"` + home + `","thread":"n1:other:3"}`,
		`{"login":"` + readLogin + `","home":"` + home + `","thread":"` + home + `:3"}`,
		`{"login":"` + readLogin + `","home":"` + home + `","ids":["n1:other:3"]}`,
		`{"login":"` + readLogin + `","home":"` + home + `","ids":["` + home + `:3"]}`,
		`{"login":"` + readLogin + `","home":"` + home + `","ids":[]}`,
		`{"login":"` + readLogin + `","home":"` + home + `","agent":"agent-a","start":900}`,
		`{"login":"` + readLogin + `","home":"` + home + `","ids":["` + ids[1] + `"],"start":900}`,
		`{"login":"` + readLogin + `","home":"` + home + `","text":"hi"}`,
		`{"home":"` + home + `","thread":"` + ids[0] + `"}`,
	} {
		e.send(t, "POST", "/v1/post-read", e.console("bob", false), bad, 400)
	}
	if got := len(rec.calls()); got != 5 {
		t.Fatalf("a bad body reached the manager: %d calls", got)
	}
	// a home that is not, and a person without an identity record
	e.send(t, "POST", "/v1/post-read", e.console("bob", false), `{"login":"`+readLogin+`","home":"nope","thread":"n1:nope:3"}`, 404)
	mal := e.console("mal", false)
	e.send(t, "POST", "/v1/post-read", mal, `{"login":"`+readLogin+`","home":"`+home+`","thread":"`+ids[0]+`"}`, 403)
}

// TestAReadIsBoundedPerPerson: the 31st read within a minute is a 429, and none of the
// refused ones reaches the consumers manager (no consumer is made for them).
func TestAReadIsBoundedPerPerson(t *testing.T) {
	rec := &readRec{}
	e := readEnv(t, rec)
	home, ids := readHome(t, e, nil)
	body := `{"login":"` + readLogin + `","home":"` + home + `","thread":"` + ids[0] + `"}`
	tok := e.console("bob", false)
	for i := 0; i < 30; i++ {
		e.send(t, "POST", "/v1/post-read", tok, body, 200)
	}
	if out := e.send(t, "POST", "/v1/post-read", tok, body, 429); !strings.Contains(out, "too many") {
		t.Fatalf("the 31st read: %s", out)
	}
	if got := len(rec.calls()); got != 30 {
		t.Fatalf("the manager saw %d reads, not 30", got)
	}
	// another person's reads are their own
	e.send(t, "POST", "/v1/post-read", e.console("carol", false), body, 200)
}

// TestTheReadRouteIsOffWithoutAManager: without the consumers manager the route answers 501.
func TestTheReadRouteIsOffWithoutAManager(t *testing.T) {
	e := readEnv(t, nil) // Reads nil: the route answers 501
	home, ids := readHome(t, e, nil)
	e.send(t, "POST", "/v1/post-read", e.console("bob", false),
		`{"login":"`+readLogin+`","home":"`+home+`","thread":"`+ids[0]+`"}`, 501)
}

// TestAReadTakesTheMembersRightTheTokensGroupsGive: the same rule as the person's own list
// of homes (ADR-043 point 5) — a group the home counts makes the reading person a member
// while their token claims it; a claim the home does not count, and a token without one,
// are refused.
func TestAReadTakesTheMembersRightTheTokensGroupsGive(t *testing.T) {
	rec := &readRec{}
	e := readEnv(t, rec)
	home, ids := readHome(t, e, nil)
	a, err := homegroups.Parse([]byte("/teams/alpha\n"), "")
	noErr(t, err)
	e.store.UseHomeGroups(a, nil)
	e.groups(t, groupsCall{path: "/v1/homes/" + home + "/groups", tok: e.console("carol", false),
		body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	body := `{"login":"` + readLogin + `","home":"` + home + `","thread":"` + ids[0] + `"}`
	// the group the home counts, claimed by the token
	readAsk(t, e, e.consoleIn("dave", "/teams/alpha"), body)
	// a claim the home does not count, and none at all: no member's right, no read
	e.send(t, "POST", "/v1/post-read", e.consoleIn("dave", "/teams/beta"), body, 403)
	e.send(t, "POST", "/v1/post-read", e.console("dave", false), body, 403)
	if got := len(rec.calls()); got != 1 {
		t.Fatalf("the manager saw %d reads, not the group member's one", got)
	}
	calls := rec.calls()
	if calls[0].id.Sub != "sub-dave" {
		t.Fatalf("the reading person: %+v", calls[0])
	}
}

// anchorOfSub reads the identity record's anchor, as the route does for the person's name.
func anchorOfSub(t *testing.T, e *homesEnv, sub string) string {
	t.Helper()
	id, _, ok, err := e.store.Identity(ctx(t), sub)
	if err != nil || !ok {
		t.Fatalf("identity of %s: %v %v", sub, ok, err)
	}
	return id.Anchor
}
