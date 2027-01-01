package admin

// The tests of a person's own homes (RT-6.50, ADR-023).

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"maps"
	"net/http"
	"net/http/httptest"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

const consoleClient = "bus-console"

type homesEnv struct {
	*env
	now  *time.Time
	chat *testrealm.Chat
}

// fakeRealm is Persons: gone says who the realm no longer knows.
type fakeRealm struct {
	gone    map[string]bool
	selfErr error
	err     map[string]error
}

func (f *fakeRealm) Self(context.Context) error { return f.selfErr }
func (f *fakeRealm) Exists(_ context.Context, sub string) (bool, error) {
	if e := f.err[sub]; e != nil {
		return false, e
	}
	return !f.gone[sub], nil
}

// setupHomes is setup with the console's client accepted on the person
// routes, as the app wires it, and a clock the test moves.
func setupHomes(t *testing.T, cfg Config) *homesEnv {
	t.Helper()
	chat := testrealm.NewChat("alice", "bob", "carol", "dave", "mal")
	realm := testrealm.New(t)
	pc := realm.Config()
	pc.ClientID, pc.OtherClients = consoleClient, []string{testrealm.Client}
	ctx2, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	pv, err := token.New(ctx2, pc)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	e := &homesEnv{now: &now, chat: chat}
	cfg.AdminGroup, cfg.Burst = testrealm.Group, 1000
	cfg.Person, cfg.PersonClient = pv, consoleClient
	cfg.Now = func() time.Time { return *e.now }
	if cfg.HomesPerPerson == 0 && cfg.HomesRetiredTerm == 0 {
		cfg.HomesPerPerson, cfg.HomesRetiredTerm = 2, 24*time.Hour
	}
	store := newStore(t)
	if err := store.MarkImported(ctx(t), now); err != nil { // homes come after the import
		t.Fatal(err)
	}
	cfg.MemberGroup = testrealm.MemberGroup
	withBrake(&cfg)
	h, err := New(cfg, realm.Verifier(), store)
	if err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	other := func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} }
	e.env = &env{realm: realm, store: store, srv: srv, admin: realm.Token("alice", nil),
		bob: realm.Token("bob", other), carol: realm.Token("carol", other)}
	for _, n := range []string{"alice", "bob", "carol", "dave"} {
		person(t, e.env, "sub-"+n, n)
	}
	return e
}

// console is a token of the console's client; admin keeps the admin group.
func (e *homesEnv) console(owner string, admin bool) string {
	return e.realm.Token(owner, func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["groups"] = []string{"other", testrealm.MemberGroup} // no realm role: the group is the rule (#1191)
		if admin {
			c["groups"] = []string{testrealm.Group, testrealm.MemberGroup}
		}
	})
}

func (e *homesEnv) send(t *testing.T, method, path, tok, body string, code int) string {
	t.Helper()
	got, out, _ := e.do(t, method, path, tok, body)
	want(t, method+" "+path, got, code, out)
	return out
}

func (e *homesEnv) home(t *testing.T, name string) directory.Channel {
	t.Helper()
	c, _, ok, err := e.store.Channel(ctx(t), name)
	if err != nil || !ok {
		t.Fatalf("home %s: %v %v", name, ok, err)
	}
	return c
}

func (e *homesEnv) create(t *testing.T, tok, name string) {
	t.Helper()
	e.send(t, "POST", "/v1/homes", tok, `{"name":"`+name+`"}`, 201)
}

func TestHomeCreateRecord(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 3, HomesRetiredTerm: time.Hour, HomesBridges: []string{"mattermost"}})
	code, body, hdr := e.do(t, "POST", "/v1/homes", e.carol, `{"name":"mine","bridges":["mattermost"]}`)
	want(t, "create", code, 201, body)
	if hdr.Get("ETag") == "" {
		t.Fatal("no ETag")
	}
	c := e.home(t, "mine")
	if c.Owner != "sub-carol" || len(c.Members) != 1 || c.Members[0] != "sub-carol" || c.Public ||
		c.Bindings["mattermost"] != "mine" || len(c.ChatIDs) != 0 {
		t.Fatalf("record %+v", c)
	}
	// The owner is the token's, never the body's.
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"x","owner":"sub-bob"}`, 400)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"Bad Name"}`, 400)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"y","bridges":["slack"]}`, 400)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"y","bridges":["mattermost","mattermost"]}`, 400)
}

// #1195: where the service offers no chat, a binding is refused with a reason
// the person can act on, not the general rule; a home without one is made.
func TestHomeCreateWithABridgeWhereNoneIsOffered(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 3, HomesRetiredTerm: time.Hour})
	code, body, _ := e.do(t, "POST", "/v1/homes", e.carol, `{"name":"mine","bridges":["mattermost"]}`)
	want(t, "create with a bridge", code, 400, body)
	if !strings.Contains(string(body), "binds no home to a chat") {
		t.Fatalf("the refusal does not say why: %s", body)
	}
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"mine"}`, 201)
	code, body, _ = e.do(t, "PUT", "/v1/homes/mine/bridges", e.carol, `{"bridges":["mattermost"]}`)
	want(t, "bind", code, 400, body)
	if !strings.Contains(string(body), "binds no home to a chat") {
		t.Fatalf("the refusal does not say why: %s", body)
	}
}

func TestHomeNameTakenAlsoWhenRetired(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "POST", "/v1/homes", e.bob, `{"name":"mine"}`, 409)
	e.send(t, "POST", "/v1/homes/mine/retire", e.carol, "", 200)
	e.send(t, "POST", "/v1/homes", e.bob, `{"name":"mine"}`, 409)
	// An older record of the directory holds the name too.
	seed(t, e.env, directory.Channel{Name: "old", Owner: "sub-dave"})
	e.send(t, "POST", "/v1/homes", e.bob, `{"name":"old"}`, 409)
}

func TestHomeLimitCountsRetiredWithinTheTermOnly(t *testing.T) {
	e := setupHomes(t, Config{}) // two homes, a term of 24 hours
	e.create(t, e.carol, "a")
	e.create(t, e.carol, "b")
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"c"}`, 403)
	e.send(t, "POST", "/v1/homes/a/retire", e.carol, "", 200)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"c"}`, 403) // retired, still within the term
	*e.now = e.now.Add(25 * time.Hour)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"c"}`, 201)
}

func TestHomeLimitHoldsForConcurrentCreates(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 1, HomesRetiredTerm: time.Hour})
	var wg sync.WaitGroup
	codes := make(chan int, 6)
	for _, n := range []string{"a", "b", "c", "d", "e", "f"} {
		wg.Add(1)
		go func() {
			defer wg.Done()
			code, _, _ := e.do(t, "POST", "/v1/homes", e.carol, `{"name":"`+n+`"}`)
			codes <- code
		}()
	}
	wg.Wait()
	close(codes)
	made := 0
	for c := range codes {
		if c == 201 {
			made++
		}
	}
	if made != 1 {
		t.Fatalf("%d homes created, want 1", made)
	}
}

func TestHomesOffSetting(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 0, HomesRetiredTerm: time.Hour})
	out := e.send(t, "POST", "/v1/homes", e.carol, `{"name":"a"}`, 403)
	if !strings.Contains(out, "creating homes is off") {
		t.Fatal(out)
	}
	var list struct{ Limit, Held int }
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", e.carol, "", 200)), &list); err != nil || list.Limit != 0 || list.Held != 0 {
		t.Fatalf("list %+v %v", list, err)
	}
}

// A home's purpose (#771): given at the create, trimmed, changed and cleared
// by the owner only, kept over a halt and over an administrator's PUT, refused
// when longer than 200 characters or with a control character.
func TestHomePurpose(t *testing.T) {
	e := setupHomes(t, Config{})
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"mine","purpose":"  research on the chat  "}`, 201)
	if p := e.home(t, "mine").Purpose; p != "research on the chat" {
		t.Fatalf("purpose %q", p)
	}
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"two","purpose":"a\nb"}`, 400)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"two","purpose":"`+strings.Repeat("x", 201)+`"}`, 400)
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.bob, `{"purpose":"mine now"}`, 404) // private: bob sees no such home
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.carol, `{}`, 400)
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.carol, `{"purpose":"x","other":1}`, 400)
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.carol, `{"purpose":"tab\there"}`, 400)
	e.send(t, "POST", "/v1/homes/mine/halt", e.carol, `{}`, 200)
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.carol, `{"purpose":"the lab's notes"}`, 200)
	if p := e.home(t, "mine").Purpose; p != "the lab's notes" {
		t.Fatalf("purpose %q", p)
	}
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.console("carol", false), `{"purpose":"from the console"}`, 200)
	var list struct{ Owned []directory.Channel }
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", e.carol, "", 200)), &list); err != nil || len(list.Owned) != 1 || list.Owned[0].Purpose != "from the console" {
		t.Fatalf("list %+v %v", list, err)
	}
	_, _, hd := e.do(t, "GET", "/v1/directory/channels/mine", e.admin, "")
	code, out, _ := e.do(t, "PUT", "/v1/directory/channels/mine", e.admin, `{"owner":"sub-carol","public":true}`, "If-Match", hd.Get("ETag"))
	want(t, "an administrator's PUT", code, 200, out)
	if p := e.home(t, "mine").Purpose; p != "from the console" {
		t.Fatalf("an administrator's PUT dropped the purpose: %q", p)
	}
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.bob, `{"purpose":"mine now"}`, 403) // public now: seen, not owned
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.carol, `{"purpose":""}`, 200)
	if p := e.home(t, "mine").Purpose; p != "" {
		t.Fatalf("not cleared: %q", p)
	}
	e.send(t, "POST", "/v1/homes/mine/retire", e.carol, "", 200)
	e.send(t, "PUT", "/v1/homes/mine/purpose", e.carol, `{"purpose":"late"}`, 409)
}

// The list says the limit and what counts against it (#771): a retired home
// within the term counts, an offer to the caller does not.
func TestHomeListSaysTheLimit(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 3, HomesRetiredTerm: time.Hour})
	e.create(t, e.carol, "one")
	e.create(t, e.carol, "two")
	e.send(t, "POST", "/v1/homes/two/retire", e.carol, "", 200)
	e.create(t, e.bob, "bobs")
	e.send(t, "POST", "/v1/homes/bobs/handover", e.bob, `{"to":"carol"}`, 200)
	var list struct {
		Limit, Held int
		Offered     []directory.Channel
	}
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", e.carol, "", 200)), &list); err != nil {
		t.Fatal(err)
	}
	if list.Limit != 3 || list.Held != 2 || len(list.Offered) != 1 {
		t.Fatalf("list %+v", list)
	}
}

func TestHomeHaltAndLift(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "DELETE", "/v1/homes/mine/halt", e.carol, "", 409)
	e.send(t, "POST", "/v1/homes/mine/halt", e.carol, `{"why":"quiet"}`, 200)
	if h := e.home(t, "mine").Halt; h == nil || h.Admin || h.By != "sub-carol" || h.Why != "quiet" {
		t.Fatalf("halt %+v", h)
	}
	e.send(t, "POST", "/v1/homes/mine/halt", e.carol, "", 409)
	e.send(t, "POST", "/v1/homes/mine/halt", e.carol, `{"why":"`+strings.Repeat("x", 201)+`"}`, 400)
	e.send(t, "DELETE", "/v1/homes/mine/halt", e.carol, "", 200)
	if e.home(t, "mine").Halt != nil {
		t.Fatal("still halted")
	}
}

func TestHomeAdministratorsHaltIsLiftedOnlyByAnAdministrator(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "POST", "/v1/homes/mine/halt", e.carol, `{}`, 200)
	e.send(t, "POST", "/v1/admin/homes/mine/halt", e.admin, `{"why":"abuse"}`, 200) // replaces the owner's
	if h := e.home(t, "mine").Halt; h == nil || !h.Admin || h.By != "sub-alice" {
		t.Fatalf("halt %+v", h)
	}
	e.send(t, "DELETE", "/v1/homes/mine/halt", e.carol, "", 403)
	e.send(t, "DELETE", "/v1/admin/homes/mine/halt", e.carol, "", 403)
	e.send(t, "DELETE", "/v1/admin/homes/mine/halt", e.admin, "", 200)
	e.send(t, "DELETE", "/v1/admin/homes/mine/halt", e.admin, "", 409)
	e.send(t, "DELETE", "/v1/admin/homes/none/halt", e.admin, "", 404)
	// Retired by an administrator.
	e.send(t, "POST", "/v1/admin/homes/mine/retire", e.admin, "", 200)
	if r := e.home(t, "mine").Retired; r == nil || !r.Admin {
		t.Fatalf("retired %+v", r)
	}
}

func TestHomeRetiredBlocksWrites(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 2, HomesRetiredTerm: time.Hour, HomesBridges: []string{"mattermost"}})
	e.create(t, e.carol, "mine")
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"bob"}`, 200)
	e.send(t, "POST", "/v1/homes/mine/retire", e.carol, "", 200)
	c := e.home(t, "mine")
	if c.Retired == nil || c.Retired.Admin || c.Offer != nil || c.Owner != "sub-carol" || len(c.Members) != 1 {
		t.Fatalf("record %+v", c)
	}
	for _, r := range [][3]string{
		{"PUT", "/bridges", `{"bridges":[]}`}, {"POST", "/halt", `{}`}, {"DELETE", "/halt", ""},
		{"POST", "/retire", ""}, {"POST", "/handover", `{"to":"bob"}`}, {"DELETE", "/handover", ""},
	} {
		out := e.send(t, r[0], "/v1/homes/mine"+r[1], e.carol, r[2], 409)
		if !strings.Contains(out, "retired") {
			t.Fatalf("%v: %s", r, out)
		}
	}
	e.send(t, "PATCH", "/v1/directory/channels/mine/members", e.carol, `{"add":["sub-bob"]}`, 409) // refused before any If-Match
}

func TestHomeHandoverAccept(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"carol"}`, 400)
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"nobody"}`, 404)
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"bob"}`, 200)
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"dave"}`, 200) // replaces
	if o := e.home(t, "mine").Offer; o == nil || o.To != "sub-dave" || o.By != "sub-carol" {
		t.Fatalf("offer %+v", o)
	}
	var list struct{ Owned, Offered []directory.Channel }
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", e.carol, "", 200)), &list); err != nil || len(list.Owned) != 1 || len(list.Offered) != 0 {
		t.Fatalf("carol's list %+v %v", list, err)
	}
	dave := e.realm.Token("dave", func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} })
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", dave, "", 200)), &list); err != nil || len(list.Offered) != 1 {
		t.Fatalf("dave's list %+v %v", list, err)
	}
	e.send(t, "GET", "/v1/directory/channels/mine", dave, "", 200) // the receiver sees the record
	e.send(t, "POST", "/v1/homes/mine/accept", e.bob, "", 404)
	e.send(t, "POST", "/v1/homes/mine/accept", e.carol, "", 403)
	e.send(t, "POST", "/v1/homes/mine/accept", dave, "", 200)
	c := e.home(t, "mine")
	if c.Owner != "sub-dave" || c.Offer != nil || len(c.Members) != 2 {
		t.Fatalf("record %+v", c)
	}
	e.send(t, "POST", "/v1/homes/mine/halt", e.carol, "", 403) // carol is no owner now
}

func TestHomeAcceptOverTheLimit(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 1, HomesRetiredTerm: time.Hour})
	e.create(t, e.carol, "mine")
	e.create(t, e.bob, "his")
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"bob"}`, 200)
	e.send(t, "POST", "/v1/homes/mine/accept", e.bob, "", 403)
	e.send(t, "DELETE", "/v1/homes/mine/offer", e.bob, "", 200) // decline
	if e.home(t, "mine").Offer != nil {
		t.Fatal("offer kept")
	}
	e.send(t, "DELETE", "/v1/homes/mine/offer", e.bob, "", 404) // sees nothing now
}

func TestHomeWithdrawHandover(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "DELETE", "/v1/homes/mine/handover", e.carol, "", 409)
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"bob"}`, 200)
	e.send(t, "DELETE", "/v1/homes/mine/handover", e.carol, "", 200)
}

func TestHomeBridgesKeepWhatAnAdministratorBound(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 3, HomesRetiredTerm: time.Hour, HomesBridges: []string{"mattermost"}})
	e.create(t, e.carol, "mine")
	c := e.home(t, "mine")
	c.Bindings = map[string]string{"mattermost": "chat-name", "other": "x"}
	c.ChatIDs = map[string]string{"mattermost": strings.Repeat("a", 26)}
	if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, "mine")); err != nil {
		t.Fatal(err)
	}
	e.send(t, "PUT", "/v1/homes/mine/bridges", e.carol, `{"bridges":["mattermost"]}`, 200)
	if c := e.home(t, "mine"); c.Bindings["mattermost"] != "chat-name" || c.Bindings["other"] != "x" || len(c.ChatIDs) != 1 {
		t.Fatalf("kept %+v", c)
	}
	e.send(t, "PUT", "/v1/homes/mine/bridges", e.carol, `{"bridges":[]}`, 200)
	if c := e.home(t, "mine"); len(c.Bindings) != 1 || c.Bindings["other"] != "x" || len(c.ChatIDs) != 0 {
		t.Fatalf("dropped %+v", c)
	}
	e.send(t, "PUT", "/v1/homes/mine/bridges", e.carol, `{"bridges":["other"]}`, 400)
}

func mustRev(t *testing.T, e *homesEnv, name string) uint64 {
	t.Helper()
	_, rev, _, err := e.store.Channel(ctx(t), name)
	if err != nil {
		t.Fatal(err)
	}
	return rev
}

func TestHomeOwnerRoutesRefuseOthers(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	c := e.home(t, "mine")
	c.Members = append(c.Members, "sub-bob")
	if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, "mine")); err != nil {
		t.Fatal(err)
	}
	for _, r := range [][3]string{
		{"PUT", "/bridges", `{"bridges":[]}`}, {"POST", "/halt", `{}`}, {"DELETE", "/halt", ""},
		{"POST", "/retire", ""}, {"POST", "/handover", `{"to":"dave"}`}, {"DELETE", "/handover", ""},
		{"POST", "/accept", ""}, {"DELETE", "/offer", ""},
	} {
		e.send(t, r[0], "/v1/homes/mine"+r[1], e.bob, r[2], 403)                                                                                                   // a member sees it, owns it not
		e.send(t, r[0], "/v1/homes/mine"+r[1], e.realm.Token("dave", func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} }), r[2], 404) // sees nothing
	}
}

func TestHomeConsoleTokenOnPersonRoutesOnly(t *testing.T) {
	e := setupHomes(t, Config{})
	e.send(t, "POST", "/v1/homes", e.console("carol", false), `{"name":"mine"}`, 201)
	e.send(t, "GET", "/v1/homes", e.console("carol", false), "", 200)
	e.send(t, "GET", "/v1/directory/channels", e.console("carol", false), "", 200)
	e.send(t, "GET", "/v1/directory/channels/mine", e.console("carol", false), "", 200)
	adm := e.console("alice", true)
	for _, r := range [][2]string{
		{"PUT", "/v1/directory/channels/x"},
		{"GET", "/v1/directory/pending"}, {"POST", "/v1/directory/pending/x/confirm"}, {"DELETE", "/v1/directory/pending/x"},
		{"GET", "/v1/directory/accounts/mattermost/x"}, {"PUT", "/v1/directory/accounts/mattermost/x"},
		{"DELETE", "/v1/directory/accounts/mattermost/x"}, {"POST", "/v1/admin/homes/mine/halt"},
		{"DELETE", "/v1/admin/homes/mine/halt"}, {"POST", "/v1/admin/homes/mine/retire"},
		{"GET", "/v1/admin/homes/orphaned"}, {"POST", "/v1/admin/homes/mine/offer"},
	} {
		out := e.send(t, r[0], r[1], adm, "{}", 403)
		if !strings.Contains(out, "this route takes the bus client's token") {
			t.Fatalf("%v: %s", r, out)
		}
	}
}

func TestHomeConsoleTokenWithAdminGroupSeesNoPrivateChannels(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	adm := e.console("alice", true)
	e.send(t, "GET", "/v1/directory/channels/mine", adm, "", 404)
	if out := e.send(t, "GET", "/v1/directory/channels", adm, "", 200); strings.Contains(out, "mine") {
		t.Fatal(out)
	}
	e.send(t, "GET", "/v1/directory/channels/mine", e.admin, "", 200) // the bus client's token does
}

func TestPutChannelRefusesAnOwnerChange(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	_, _, h := e.do(t, "GET", "/v1/directory/channels/mine", e.admin, "")
	code, out, _ := e.do(t, "PUT", "/v1/directory/channels/mine", e.admin, `{"owner":"sub-bob"}`, "If-Match", h.Get("ETag"))
	want(t, "owner change", code, 409, out)
	if !strings.Contains(out, "handover or the orphan offer") {
		t.Fatal(out)
	}
	code, out, _ = e.do(t, "PUT", "/v1/directory/channels/mine", e.admin, `{"owner":"sub-carol","public":true}`, "If-Match", h.Get("ETag"))
	want(t, "same owner", code, 200, out)
	if c := e.home(t, "mine"); c.Halt != nil || !c.Public {
		t.Fatalf("%+v", c)
	}
}

func TestOrphanRoutesNeedARealm(t *testing.T) {
	e := setupHomes(t, Config{})
	e.send(t, "GET", "/v1/admin/homes/orphaned", e.admin, "", 501)
	e.create(t, e.carol, "mine")
	out := e.send(t, "POST", "/v1/admin/homes/mine/offer", e.admin, `{"to":"bob"}`, 501)
	if !strings.Contains(out, "the orphan check needs a Keycloak read right (not configured)") {
		t.Fatal(out)
	}
}

// A home without an owner (the import leaves some, and a declined offer
// leaves one) is offered without the realm's read right: only a home whose
// owner might still exist needs the orphan check.
func TestAnOwnerlessHomeIsOfferedWithoutARealm(t *testing.T) {
	e := setupHomes(t, Config{})
	if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "imported", Members: []string{"sub-bob"}}, 0); err != nil {
		t.Fatal(err)
	}
	e.send(t, "POST", "/v1/admin/homes/imported/offer", e.admin, `{"to":"dave"}`, 200)
	if o := e.home(t, "imported").Offer; o == nil || o.To != "sub-dave" {
		t.Fatalf("offer %+v", o)
	}
}

// No one becomes a home's owner without their own step (ADR-023 point 5): an
// administrator's create names no other owner; their own name or none is fine.
func TestAnAdministratorCreatesNoHomeForAnotherPerson(t *testing.T) {
	e := setupHomes(t, Config{})
	code, body, _ := e.do(t, "PUT", "/v1/directory/channels/theirs", e.admin, `{"owner":"sub-carol"}`, "If-None-Match", "*")
	want(t, "create for another", code, 409, body)
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/nobodys", e.admin, `{}`, "If-None-Match", "*")
	want(t, "create without owner", code, 201, body)
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/alices", e.admin, `{"owner":"sub-alice"}`, "If-None-Match", "*")
	want(t, "create for oneself", code, 201, body)
}

// #856: a home created with an owner (`authd dir create --owner`) has the owner
// as its member, as a home made on the Homes page does: every grant reads the
// members, so a private home would otherwise be granted to nobody. An update
// leaves the members as they are.
func TestACreatedHomesOwnerIsItsMember(t *testing.T) {
	e := setupHomes(t, Config{})
	code, body, _ := e.do(t, "PUT", "/v1/directory/channels/private", e.admin, `{"owner":"sub-alice"}`, "If-None-Match", "*")
	want(t, "create", code, 201, body)
	if c := e.home(t, "private"); c.Public || !slices.Equal(c.Members, []string{"sub-alice"}) {
		t.Fatalf("%+v", c)
	}
	got, err := e.store.Memberships(ctx(t), "sub-alice", []string{"private"})
	if err != nil || !got["private"] {
		t.Fatalf("granted %v %v", got, err)
	}
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/nobodys", e.admin, `{}`, "If-None-Match", "*")
	want(t, "create without owner", code, 201, body)
	if c := e.home(t, "nobodys"); len(c.Members) != 0 {
		t.Fatalf("%+v", c)
	}
	_, _, h := e.do(t, "GET", "/v1/directory/channels/private", e.admin, "")
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/private", e.admin, `{"owner":"sub-alice","public":true}`, "If-Match", h.Get("ETag"))
	want(t, "update", code, 200, body)
	if c := e.home(t, "private"); !c.Public || !slices.Equal(c.Members, []string{"sub-alice"}) {
		t.Fatalf("%+v", c)
	}
}

func TestOrphanOffer(t *testing.T) {
	realm := &fakeRealm{gone: map[string]bool{"sub-carol": true}, err: map[string]error{}}
	e := setupHomes(t, Config{Realm: realm})
	e.create(t, e.carol, "mine")
	e.create(t, e.bob, "his")
	var list struct{ Orphaned []directory.Channel }
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/admin/homes/orphaned", e.admin, "", 200)), &list); err != nil || len(list.Orphaned) != 1 || list.Orphaned[0].Name != "mine" {
		t.Fatalf("orphaned %+v %v", list, err)
	}
	e.send(t, "POST", "/v1/admin/homes/his/offer", e.admin, `{"to":"dave"}`, 409) // its owner exists
	realm.err["sub-carol"] = errors.New("realm down")
	e.send(t, "POST", "/v1/admin/homes/mine/offer", e.admin, `{"to":"dave"}`, 409) // an error is no proof
	realm.err = map[string]error{}
	e.send(t, "POST", "/v1/admin/homes/mine/offer", e.admin, `{"to":"dave"}`, 200)
	if o := e.home(t, "mine").Offer; o == nil || o.To != "sub-dave" || o.By != "sub-alice" {
		t.Fatalf("offer %+v", o)
	}
	realm.selfErr = errors.New("no right")
	e.send(t, "GET", "/v1/admin/homes/orphaned", e.admin, "", 502)
	e.send(t, "POST", "/v1/admin/homes/mine/offer", e.admin, `{"to":"dave"}`, 502)
	realm.selfErr = nil
	// A home that does not exist yet is created with the offer.
	e.send(t, "POST", "/v1/admin/homes/fresh/offer", e.admin, `{"to":"dave"}`, 201)
	c := e.home(t, "fresh")
	if c.Owner != "" || len(c.Members) != 0 || c.Public || c.Offer == nil || c.Offer.To != "sub-dave" {
		t.Fatalf("fresh %+v", c)
	}
	dave := e.realm.Token("dave", func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} })
	e.send(t, "POST", "/v1/homes/fresh/accept", dave, "", 200)
	if c := e.home(t, "fresh"); c.Owner != "sub-dave" {
		t.Fatalf("%+v", c)
	}
}

// ADR-020: a home owner's rights end at the room. Carol owns a home and bob
// is a member of it; no route lets her change bob's channels, accounts,
// trust or plan B.
func TestADR020HomeOwnerCannotChangeAnythingOutsideTheRoom(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	c := e.home(t, "mine")
	c.Members = append(c.Members, "sub-bob")
	if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, "mine")); err != nil {
		t.Fatal(err)
	}
	if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "bobs", Owner: "sub-bob", Members: []string{"sub-bob"}}, 0); err != nil {
		t.Fatal(err)
	}
	for _, tok := range []string{e.carol, e.console("carol", false)} {
		e.send(t, "PUT", "/v1/directory/channels/bobs", tok, `{"owner":"sub-carol"}`, 403)
		e.send(t, "PUT", "/v1/directory/channels/mine", tok, `{"owner":"sub-carol"}`, 403)
		e.send(t, "PUT", "/v1/directory/accounts/mattermost/bob", tok, `{"sub":"sub-carol"}`, 403)
		e.send(t, "DELETE", "/v1/directory/accounts/mattermost/bob", tok, "", 403)
		e.send(t, "POST", "/v1/directory/pending/bob/confirm", tok, "", 403)
		e.send(t, "POST", "/v1/admin/homes/bobs/halt", tok, "{}", 403)
		e.send(t, "POST", "/v1/admin/homes/bobs/retire", tok, "", 403)
		e.send(t, "POST", "/v1/homes/bobs/halt", tok, "{}", 404)
		e.send(t, "PATCH", "/v1/directory/channels/bobs/members", tok, `{"add":["sub-carol"]}`, 404)
	}
	if b := e.home(t, "bobs"); b.Owner != "sub-bob" || len(b.Members) != 1 || b.Halt != nil || b.Retired != nil {
		t.Fatalf("bob's channel changed: %+v", b)
	}
}

// halted puts a halt and an offer on the record, as the store holds them.
func (e *homesEnv) halted(t *testing.T, name, to string) {
	t.Helper()
	c := e.home(t, name)
	c.Halt = &directory.Halt{By: "sub-alice", Admin: true, At: time.Now(), Why: "why"}
	c.Offer = &directory.Offer{To: to, By: "sub-carol", At: time.Now()}
	if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, name)); err != nil {
		t.Fatal(err)
	}
}

func (e *homesEnv) wantKept(t *testing.T, step, name string) {
	t.Helper()
	c := e.home(t, name)
	if c.Halt == nil || !c.Halt.Admin || c.Halt.Why != "why" || c.Offer == nil || c.Offer.To != "sub-dave" {
		t.Fatalf("%s lost the halt or the offer: %+v", step, c)
	}
}

func TestHomeHaltAndOfferSurviveOtherWrites(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.halted(t, "mine", "sub-dave")
	etag := func() string {
		_, _, h := e.do(t, "GET", "/v1/directory/channels/mine", e.admin, "")
		return h.Get("ETag")
	}
	code, out, _ := e.do(t, "PUT", "/v1/directory/channels/mine", e.admin, `{"owner":"sub-carol","public":true}`, "If-Match", etag())
	want(t, "admin PUT", code, 200, out)
	e.wantKept(t, "the admin PUT", "mine")
	code, out, _ = e.do(t, "PATCH", "/v1/directory/channels/mine/members", e.carol, `{"add":["sub-bob"]}`, "If-Match", etag())
	want(t, "members PATCH", code, 200, out)
	e.wantKept(t, "the members PATCH", "mine")
	e.send(t, "PUT", "/v1/homes/mine/bridges", e.carol, `{"bridges":[]}`, 200)
	e.wantKept(t, "the bridges", "mine")
}

func TestHomeAcceptWithMakingSwitchedOff(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 0, HomesRetiredTerm: time.Hour})
	if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "given", Owner: "sub-carol", Members: []string{"sub-carol"},
		Offer: &directory.Offer{To: "sub-bob", By: "sub-carol", At: time.Now()}}, 0); err != nil {
		t.Fatal(err)
	}
	e.send(t, "POST", "/v1/homes/given/accept", e.bob, "", 200)
	if c := e.home(t, "given"); c.Owner != "sub-bob" || c.Offer != nil {
		t.Fatalf("%+v", c)
	}
}

func TestAnAdministratorsOfferOnARetiredHomeIsRefused(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "POST", "/v1/homes/mine/retire", e.carol, "", 200)
	out := e.send(t, "POST", "/v1/admin/homes/mine/offer", e.admin, `{"to":"dave"}`, 409)
	if !strings.Contains(out, "retired") {
		t.Fatal(out)
	}
}

func TestAnAdminPutOnARetiredHomeIsRefused(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	e.send(t, "POST", "/v1/homes/mine/retire", e.carol, "", 200)
	_, _, h := e.do(t, "GET", "/v1/directory/channels/mine", e.admin, "")
	code, out, _ := e.do(t, "PUT", "/v1/directory/channels/mine", e.admin, `{"owner":"sub-carol","public":true}`, "If-Match", h.Get("ETag"))
	want(t, "PUT over a retired home", code, 409, out)
	if !strings.Contains(out, "retired") || e.home(t, "mine").Public {
		t.Fatal(out)
	}
}

func TestHandoverToAPendingClaimIsRefused(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	if err := e.store.AddPending(ctx(t), "eve", "mine"); err != nil {
		t.Fatal(err)
	}
	e.send(t, "POST", "/v1/homes/mine/handover", e.carol, `{"to":"eve"}`, 409)
	if e.home(t, "mine").Offer != nil {
		t.Fatal("offer written")
	}
}

func TestHomeConsoleTokenPatchesMembersAsOwner(t *testing.T) {
	e := setupHomes(t, Config{})
	tok := e.console("carol", false)
	e.send(t, "POST", "/v1/homes", tok, `{"name":"mine"}`, 201)
	_, _, h := e.do(t, "GET", "/v1/directory/channels/mine", tok, "")
	code, out, _ := e.do(t, "PATCH", "/v1/directory/channels/mine/members", tok, `{"add":["sub-bob"]}`, "If-Match", h.Get("ETag"))
	want(t, "console PATCH", code, 200, out)
	if !slices.Contains(e.home(t, "mine").Members, "sub-bob") {
		t.Fatal("bob not added")
	}
}

func TestDecodeWhyTakesAnEmptyBodyOfUnknownLengthAsNoReason(t *testing.T) {
	h := &handler{cfg: Config{BodyMax: 1 << 10}}
	for _, body := range []string{"", "  \n"} {
		r := httptest.NewRequest("POST", "/", io.NopCloser(strings.NewReader(body)))
		r.ContentLength = -1
		w := httptest.NewRecorder()
		if why, ok := h.decodeWhy(w, r); !ok || why != "" {
			t.Fatalf("%q: %q %v %d", body, why, ok, w.Code)
		}
	}
	r := httptest.NewRequest("POST", "/", io.NopCloser(strings.NewReader(`{"why":"x"}`)))
	r.ContentLength = -1
	if why, ok := h.decodeWhy(httptest.NewRecorder(), r); !ok || why != "x" {
		t.Fatalf("%q %v", why, ok)
	}
	r = httptest.NewRequest("POST", "/", io.NopCloser(strings.NewReader(`{"nope":1}`)))
	r.ContentLength = -1
	w := httptest.NewRecorder()
	if _, ok := h.decodeWhy(w, r); ok || w.Code != http.StatusBadRequest {
		t.Fatalf("%v %d", ok, w.Code)
	}
}

// sweepRecorder is a RoomSweeper that reports each channel it is asked to sweep.
type sweepRecorder struct{ got chan string }

func (s sweepRecorder) SweepChannel(_ context.Context, channel string) error {
	s.got <- channel
	return nil
}

// ADR-023 point 5, RT-6.50 step 8: a written halt or retirement, the owner's
// or an administrator's, has the home's consumers swept once; a lift and a
// refused halt sweep nothing.
func TestHaltAndRetireSweepTheHomesConsumers(t *testing.T) {
	rec := sweepRecorder{got: make(chan string, 8)}
	e := setupHomes(t, Config{HomesPerPerson: 5, Rooms: rec})
	swept := func(what, name string) {
		t.Helper()
		select {
		case got := <-rec.got:
			if got != name {
				t.Fatalf("%s swept %q, want %q", what, got, name)
			}
		case <-time.After(5 * time.Second):
			t.Fatalf("%s swept nothing", what)
		}
	}
	notSwept := func(what string) {
		t.Helper()
		select {
		case got := <-rec.got:
			t.Fatalf("%s swept %q", what, got)
		case <-time.After(300 * time.Millisecond):
		}
	}
	for _, n := range []string{"ownhalt", "adminhalt", "ownretire", "adminretire"} {
		e.create(t, e.carol, n)
	}
	e.send(t, "POST", "/v1/homes/ownhalt/halt", e.carol, `{}`, 200)
	swept("the owner's halt", "ownhalt")
	e.send(t, "POST", "/v1/homes/ownhalt/halt", e.carol, `{}`, 409) // refused
	notSwept("a refused halt")
	e.send(t, "DELETE", "/v1/homes/ownhalt/halt", e.carol, "", 200)
	notSwept("a lift")
	e.send(t, "POST", "/v1/admin/homes/adminhalt/halt", e.admin, `{"why":"x"}`, 200)
	swept("the administrator's halt", "adminhalt")
	e.send(t, "DELETE", "/v1/admin/homes/adminhalt/halt", e.admin, "", 200)
	notSwept("an administrator's lift")
	e.send(t, "POST", "/v1/homes/ownretire/retire", e.carol, "", 200)
	swept("the owner's retirement", "ownretire")
	e.send(t, "POST", "/v1/admin/homes/adminretire/retire", e.admin, "", 200)
	swept("the administrator's retirement", "adminretire")
	notSwept("anything else")
}

// RT-6.50 step 1: a console token's person must be under the bus's own login
// rule (ask n1:ai-agent-bus-dev:12489): known to the directory, the chat name
// held by that `sub`. The console admits any token of its client; these
// routes are where the rule holds.
func TestHomeConsoleTokenOutsideTheLoginRule(t *testing.T) {
	e := setupHomes(t, Config{})
	routes := [][3]string{
		{"GET", "/v1/homes", ""}, {"POST", "/v1/homes", `{"name":"mals"}`},
		{"GET", "/v1/directory/channels", ""}, {"POST", "/v1/homes/x/accept", ""},
	}
	check := func(why string) {
		t.Helper()
		for _, r := range routes {
			out := e.send(t, r[0], r[1], e.console("mal", false), r[2], 403)
			if !strings.Contains(out, "not under the bus's login rule: "+why) {
				t.Fatalf("%v: %s", r, out)
			}
		}
	}
	// a person outside the bus's group (CB_AUTH_MEMBER_GROUP, ADR-032 point 3) is outside it first,
	// the realm role offline_access notwithstanding (#1191, RT-6.50 step 1)
	nonMember := e.realm.Token("mal", func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access"}}
		c["groups"] = []string{"other"}
	})
	for _, r := range routes {
		out := e.send(t, r[0], r[1], nonMember, r[2], 403)
		if !strings.Contains(out, "not under the bus's login rule: you are not a member of the bus's group") {
			t.Fatalf("%v: %s", r, out)
		}
	}
	// the group is read whatever the token names: no username and no group is outside it first
	noName := e.realm.Token("mal", func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access"}}
		c["groups"] = []string{"other"}
		delete(c, "preferred_username")
	})
	for _, r := range routes {
		out := e.send(t, r[0], r[1], noName, r[2], 403)
		if !strings.Contains(out, "you are not a member of the bus's group") {
			t.Fatalf("%v: %s", r, out)
		}
	}
	// a chat account the directory has never seen log in
	check("the directory does not know you yet")
	// the other routes that take a console token hold the same rule
	routes = append(routes, [3]string{"GET", "/v1/directory/channels/mine", ""},
		[3]string{"PATCH", "/v1/directory/channels/mine/members", `{"add_names":["bob"]}`})
	// known, but no account record binds the chat name to it
	if _, err := e.store.Login(ctx(t), "sub-mal", "mal", ""); err != nil {
		t.Fatal(err)
	}
	check("your chat account is not bound to this login")
	// a password account's claim no administrator confirmed
	if err := e.store.AddPending(ctx(t), "mal", "somewhere"); err != nil {
		t.Fatal(err)
	}
	check("your chat account's claim waits for an administrator's confirmation")
	if _, _, ok, _ := e.store.Channel(ctx(t), "mals"); ok {
		t.Fatal("a home was made outside the rule")
	}
	// the bus client's token keeps its own rule (the chat check at Verify)
	e.send(t, "GET", "/v1/homes", e.realm.Token("mal", func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} }), "", 200)
	// inside the rule, the console's token passes
	e.send(t, "GET", "/v1/homes", e.console("carol", false), "", 200)
}

// GET /v1/homes names the people of the homes it lists, so the console shows
// the owner beside a home's name (ADR-023 point 2), never a `sub`.
func TestHomeListNamesThePeople(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.console("carol", false), "mine")
	e.send(t, "POST", "/v1/homes/mine/handover", e.console("carol", false), `{"to":"bob"}`, 200)
	var got struct {
		Offered []directory.Channel `json:"offered"`
		Names   map[string]string   `json:"names"`
	}
	out := e.send(t, "GET", "/v1/homes", e.console("bob", false), "", 200)
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatal(err)
	}
	if len(got.Offered) != 1 || got.Names["sub-carol"] != "carol" || got.Names["sub-bob"] != "bob" {
		t.Fatalf("%s", out)
	}
	if out := e.send(t, "GET", "/v1/homes", e.console("dave", false), "", 200); strings.Contains(out, "carol") {
		t.Fatalf("dave sees carol's home's people: %s", out)
	}
}

// A member sees the homes she belongs to, read-only (#927): name, owner, the owner's anchor
// (RT-6.54: whose crown a follow record names) and state, the owner's name beside it, and nothing of the record's other people; a person outside the home sees none.
// carolsMemberRow checks a member row of carol's home: six fields, a private home, a direct
// member's, carol's anchor as the owner's.
func carolsMemberRow(t *testing.T, m map[string]any, anchor string) {
	t.Helper()
	if len(m) != 6 {
		t.Fatalf("a member row carries more: %v", m)
	}
	if m["direct"] != true || m["public"] != false {
		t.Fatalf("a member row is no direct one of a private home: %v", m)
	}
	if m["owner"] != "sub-carol" || m["owner_anchor"] != anchor {
		t.Fatalf("a member row has another owner or anchor: %v", m)
	}
}

func TestHomeListShowsAMemberHerHomes(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.console("carol", false), "mine")
	e.create(t, e.console("carol", false), "other")
	for _, name := range []string{"mine", "other"} {
		c := e.home(t, name)
		c.Members = append(c.Members, "sub-bob", "sub-erin")
		if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, name)); err != nil {
			t.Fatal(err)
		}
	}
	e.send(t, "POST", "/v1/homes/other/halt", e.console("carol", false), `{"why":"quiet"}`, 200)
	var got struct {
		Owned  []directory.Channel `json:"owned"`
		Member []map[string]any    `json:"member"`
		Names  map[string]string   `json:"names"`
	}
	out := e.send(t, "GET", "/v1/homes", e.console("bob", false), "", 200)
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatal(err)
	}
	if len(got.Owned) != 0 || len(got.Member) != 2 {
		t.Fatalf("bob: %s", out)
	}
	states := map[string]string{}
	for _, m := range got.Member {
		// name, owner, the owner's anchor, state, that it is private and that she is a direct member (no group gives
		// it here, so no groups, ADR-043): nothing else. The anchor is the identity
		// record's (here the one the setup wrote), what a follow record names (RT-6.54 step 1)
		want, _, ok, err := e.store.Identity(ctx(t), "sub-carol")
		if err != nil || !ok || want.Anchor == "" {
			t.Fatalf("carol's identity: %+v %v %v", want, ok, err)
		}
		carolsMemberRow(t, m, want.Anchor)
		states[m["name"].(string)], _ = m["state"].(string)
	}
	if states["mine"] != "active" || states["other"] != "halted" {
		t.Fatalf("states %v", states)
	}
	// only the owner's name: the other members, the halt's author are not hers to read here
	if got.Names["sub-carol"] != "carol" || len(got.Names) != 1 {
		t.Fatalf("names %v", got.Names)
	}
	if strings.Contains(out, "sub-erin") || strings.Contains(out, "quiet") {
		t.Fatalf("the list shows the record's other people or the halt: %s", out)
	}
	// a person outside the home sees none, and the owner has them as `owned`, not `member`
	if out := e.send(t, "GET", "/v1/homes", e.console("dave", false), "", 200); strings.Contains(out, `"name":"mine"`) {
		t.Fatalf("dave sees a home he is no member of: %s", out)
	}
	if out := e.send(t, "GET", "/v1/homes", e.console("carol", false), "", 200); !strings.Contains(out, `"member":[]`) {
		t.Fatalf("carol owns the homes, they are no member rows: %s", out)
	}
}

// A member row says whether its home is public (#1518), false too, also for a person who belongs
// through the home's groups only: the console offers no "Home members" in a public home.
func TestAMemberRowSaysWhetherTheHomeIsPublic(t *testing.T) {
	e := groupsEnv(t, nil)
	e.groups(t, groupsCall{path: ownerGroups, tok: e.console("carol", false), body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	c, rev, _, _ := e.store.Channel(ctx(t), "teamhome")
	c.Members = append(c.Members, "sub-bob")
	rev, err := e.store.PutChannel(ctx(t), c, rev)
	noErr(t, err)
	rows := func(public bool) {
		t.Helper()
		for who, tok := range map[string]string{"direct": e.console("bob", false), "through the group": e.consoleIn("dave", "/teams/alpha")} {
			out := e.send(t, "GET", "/v1/homes", tok, "", http.StatusOK)
			expect(t, strings.Contains(out, fmt.Sprintf(`"public":%t`, public)), "%s, public %t: %s", who, public, out)
			got := e.memberHomes(t, tok)
			expect(t, len(got) == 1 && got[0].Public == public, "%s, public %t: %+v", who, public, got)
		}
	}
	rows(false)
	c.Public = true
	_, err = e.store.PutChannel(ctx(t), c, rev)
	noErr(t, err)
	rows(true)
}

// A person reads her own agents that hold a credential now, and no one else's (#927, RT-6.50 step 4): the owner
// is the anchor of the token's `sub`, an agent that only trusts her is not hers, an expired
// record is gone, and an operator's view is the same as anyone's.
func TestMyAgentsAreOnlyHerOwnAndLive(t *testing.T) {
	e := setupHomes(t, Config{})
	anchorOf := func(sub string) string {
		t.Helper()
		id, _, ok, err := e.store.Identity(ctx(t), sub)
		if err != nil || !ok {
			t.Fatalf("identity of %s: %v %v", sub, ok, err)
		}
		return id.Anchor
	}
	for _, who := range []string{"carol", "bob", "dave"} {
		e.send(t, "GET", "/v1/homes", e.console(who, false), "", 200) // the login that makes the identity
	}
	carol, bob := anchorOf("sub-carol"), anchorOf("sub-bob")
	now := time.Now()
	put := func(agent, owner string, trusted []string, exp time.Time, iat time.Time) {
		t.Helper()
		r := directory.AgentTrust{Agent: agent, Owner: owner, Trusted: trusted, Channels: []string{"dev"}, Home: "dev",
			Exp: exp.Unix(), Iat: iat.Unix()}
		if agent == "agent-carol-new" {
			r.Alias = "carol-choirbus-new1" // the readable name the credential's attestation had (0.121.0)
		}
		if err := e.store.PutAgentTrust(ctx(t), r); err != nil {
			t.Fatal(err)
		}
	}
	put("agent-carol-new", carol, nil, now.Add(10*time.Minute), now.Add(-5*time.Minute))
	put("agent-carol-old", carol, nil, now.Add(2*time.Minute), now.Add(-13*time.Minute))
	put("agent-carol-gone", carol, nil, now.Add(-time.Minute), now.Add(-16*time.Minute))     // expired
	put("agent-bob-1", bob, []string{carol}, now.Add(10*time.Minute), now.Add(-time.Minute)) // trusts carol only
	type reply struct {
		Agents []map[string]any `json:"agents"`
	}
	read := func(tok string) (reply, string) {
		t.Helper()
		out := e.send(t, "GET", "/v1/my-agents", tok, "", 200)
		var got reply
		if err := json.Unmarshal([]byte(out), &got); err != nil {
			t.Fatal(err)
		}
		return got, out
	}
	got, out := read(e.console("carol", false))
	if len(got.Agents) != 2 || got.Agents[0]["name"] != "agent-carol-new" || got.Agents[1]["name"] != "agent-carol-old" {
		t.Fatalf("carol's agents: %s", out)
	}
	for _, row := range got.Agents { // name, alias (when it has one), home, last_login: nothing of the record's other fields
		_, hasAlias := row["alias"]
		if len(row) != 3+btoi(hasAlias) || row["home"] != "dev" {
			t.Fatalf("a row carries more than name, alias, home and last_login: %v", row)
		}
	}
	if got.Agents[0]["alias"] != "carol-choirbus-new1" || got.Agents[1]["alias"] != nil { // an older record has none: the key is left out
		t.Fatalf("the alias: %v / %v", got.Agents[0], got.Agents[1])
	}
	if strings.Contains(out, "agent-bob") || strings.Contains(out, "agent-carol-gone") || strings.Contains(out, carol) || strings.Contains(out, bob) {
		t.Fatalf("another's agent, an expired one or an anchor shows: %s", out)
	}
	if got, out := read(e.console("dave", false)); len(got.Agents) != 0 || !strings.Contains(out, `"agents":[]`) {
		t.Fatalf("dave has no agents and gets an empty list: %s", out)
	}
	// an administrator's own token lists her own agents, nobody else's
	if got, out := read(e.console("bob", true)); len(got.Agents) != 1 || got.Agents[0]["name"] != "agent-bob-1" {
		t.Fatalf("bob (an administrator) sees: %s", out)
	}
	// a person with no identity yet, and no token at all
	e.send(t, "GET", "/v1/my-agents", "", "", 401)
}

// trustHomesBody is the answer of `GET /v1/my-agents` to tok, as sent, and its `trust_homes` as
// encoded ("" for no key at all).
func (e *homesEnv) trustHomesBody(t *testing.T, tok string) (body, trustHomes string) {
	t.Helper()
	body = e.send(t, "GET", "/v1/my-agents", tok, "", 200)
	var out map[string]json.RawMessage
	if err := json.Unmarshal([]byte(body), &out); err != nil {
		t.Fatal(err)
	}
	return body, string(out["trust_homes"])
}

// RT-6.50 step 4, RT-6.52 step 10a: `trust_homes` of `GET /v1/my-agents` is what Config.TrustHomes
// reads for the caller as the token presents them, the group claim included also for a console
// token, whose Groups the API drops; a list that was read and is empty is `[]`, never null.
func TestMyAgentsCarriesTheHomesOfTheTrustRight(t *testing.T) {
	var e *homesEnv
	var asked []directory.Who
	e = setupHomes(t, Config{TrustHomes: func(ctx context.Context, who directory.Who) ([]string, error) {
		asked = append(asked, who)
		homes, _, err := directory.Persons{Store: e.store}.TrustHomesOf(ctx, who)
		return homes, err
	}})
	for _, who := range []string{"carol", "dave"} {
		e.send(t, "GET", "/v1/homes", e.console(who, false), "", 200) // the login that makes the identity
	}
	carol, _, _, err := e.store.Identity(ctx(t), "sub-carol")
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []directory.Channel{
		{Name: "dev", Owner: "sub-bob"},         // carol's agent runs there
		{Name: "carolhome", Owner: "sub-carol"}, // her own, no agent
		{Name: "memberhome", Owner: "sub-bob", Members: []string{"sub-carol"}},
		{Name: "bobhome", Owner: "sub-bob"},
	} {
		if _, err := e.store.PutChannel(ctx(t), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	now := time.Now()
	if err := e.store.PutAgentTrust(ctx(t), directory.AgentTrust{Agent: "agent-carol", Owner: carol.Anchor, Channels: []string{"dev"},
		Home: "dev", Exp: now.Add(10 * time.Minute).Unix(), Iat: now.Unix()}); err != nil {
		t.Fatal(err)
	}
	asked = nil
	body, got := e.trustHomesBody(t, e.console("carol", false))
	if got != `["dev","carolhome","memberhome"]` || !strings.Contains(body, `"name":"agent-carol"`) {
		t.Fatalf("carol's trust_homes %s in %s", got, body)
	}
	if len(asked) != 1 || asked[0].Sub != "sub-carol" || !slices.Equal(asked[0].Claim, []string{"other", testrealm.MemberGroup}) {
		t.Fatalf("the list was read for %+v, want carol's sub and her token's whole group claim", asked)
	}
	// read, and no home: an empty list, never null and never left out
	if body, got := e.trustHomesBody(t, e.console("dave", false)); got != `[]` || !strings.Contains(body, `"agents":[],"trust_homes":[]`) {
		t.Fatalf("dave's trust_homes %q in %s", got, body)
	}
}

// A list that could not be read is null, with the agents as ever and the error in the log: no
// key at all would read as a login service before 0.134.0, an empty list as "no home".
func TestMyAgentsTrustHomesAreNullWhenTheListCouldNotBeRead(t *testing.T) {
	var logs bytes.Buffer
	e := setupHomes(t, Config{Log: slog.New(slog.NewTextHandler(&logs, nil)),
		TrustHomes: func(context.Context, directory.Who) ([]string, error) { return nil, errors.New("the bucket is away") }})
	e.send(t, "GET", "/v1/homes", e.console("carol", false), "", 200) // the login that makes the identity
	carol, _, _, err := e.store.Identity(ctx(t), "sub-carol")
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	if err := e.store.PutAgentTrust(ctx(t), directory.AgentTrust{Agent: "agent-carol", Owner: carol.Anchor, Channels: []string{"dev"},
		Home: "dev", Exp: now.Add(10 * time.Minute).Unix(), Iat: now.Unix()}); err != nil {
		t.Fatal(err)
	}
	body, got := e.trustHomesBody(t, e.console("carol", false))
	if got != "null" || !strings.Contains(body, `"name":"agent-carol"`) {
		t.Fatalf("trust_homes %q in %s, want null beside her agent", got, body)
	}
	if !strings.Contains(logs.String(), "the homes of the trust right were not read") || !strings.Contains(logs.String(), "the bucket is away") ||
		!strings.Contains(logs.String(), "level=ERROR") {
		t.Fatalf("the failed read is not in the log: %s", logs.String())
	}
	// a handler nothing reads the list for says null too, never an empty list
	bare := setupHomes(t, Config{})
	if _, got := bare.trustHomesBody(t, bare.console("carol", false)); got != "null" {
		t.Fatalf("with no read wired trust_homes is %q", got)
	}
}

func (e *homesEnv) personVerifier(t *testing.T) PersonVerifier {
	t.Helper()
	pc := e.realm.Config()
	pc.ClientID, pc.OtherClients = consoleClient, []string{testrealm.Client}
	c, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	pv, err := token.New(c, pc)
	if err != nil {
		t.Fatal(err)
	}
	return pv
}

// #1191 (RT-6.50 step 1, ADR-032's addition of 2026-12-18): the login rule on a
// console token is the bus's member group; the realm role offline_access is no
// longer asked, so a member's token without it, or without the realm_access
// claim at all (a console client without Keycloak's roles scope), comes in. The
// role without the group stays out (TestHomeConsoleTokenOutsideTheLoginRule's non-member).
func TestHomeConsoleTokenNeedsNoRealmRole(t *testing.T) {
	e := setupHomes(t, Config{})
	made := false
	for _, roles := range map[string]any{
		"no claim":      nil,
		"other roles":   map[string]any{"roles": []string{"default-roles-bus", "uma_authorization"}},
		"not a list":    map[string]any{"roles": "offline_access"},
		"not an object": []string{"offline_access"},
	} {
		tok := e.realm.Token("carol", func(c jwt.MapClaims) {
			c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
			c["groups"] = []string{"other", testrealm.MemberGroup}
			if roles == nil {
				delete(c, "realm_access")
			} else {
				c["realm_access"] = roles
			}
		})
		e.send(t, "GET", "/v1/homes", tok, "", 200) // under the rule, whatever the roles say
		if !made {
			e.send(t, "POST", "/v1/homes", tok, `{"name":"mine"}`, 201)
			made = true
		}
	}
}

// The home list also names the caller's own anchor, as one subject token, for a person the console holds
// no record of (a member who is no operator, ADR-024 amendment of 2026-12-13, RT-6.50, RT-6.52 step 10a):
// from the verified token's `sub` only, never the login name when the two differ (a held or renamed name,
// a dotted one), never another login's, and left out until the directory holds one.
func TestHomeListNamesTheCallersOwnAnchor(t *testing.T) {
	e := setupHomes(t, Config{})
	anchorField := func(tok string) (string, bool) {
		t.Helper()
		var got map[string]any
		if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", 200)), &got); err != nil {
			t.Fatal(err)
		}
		a, ok := got["anchor"].(string)
		return a, ok
	}
	// a dotted anchor comes as its token: "." becomes "~"; the sub has no dot, the login name has
	if _, err := e.store.Login(ctx(t), "sub-firstlast", "first.last", "first.last"); err != nil {
		t.Fatal(err)
	}
	if _, err := e.store.ClaimFreeAccount(ctx(t), "sub-firstlast", "mattermost", "first.last"); err != nil {
		t.Fatal(err)
	}
	dotted := e.realm.Token("first.last", func(c jwt.MapClaims) {
		c["sub"], c["azp"], c["aud"] = "sub-firstlast", consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access", "default-roles-bus"}}
		c["groups"] = []string{"other", testrealm.MemberGroup}
	})
	if a, ok := anchorField(dotted); !ok || a != "first~last" {
		t.Fatalf("a dotted anchor: %q %v", a, ok)
	}
	// A member of the dotted person's home reads the owner's anchor as it is, the dot kept (RT-6.54
	// step 7, the read of #1064): a host compares a follow record's persons with the owner anchor
	// of the holder's login record, which the callout writes from the identity's anchor unchanged.
	// The subject token "first~last" in a record would verify and never match.
	e.send(t, "POST", "/v1/homes", dotted, `{"name":"dotted"}`, 201)
	c := e.home(t, "dotted")
	c.Members = append(c.Members, "sub-bob")
	if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, "dotted")); err != nil {
		t.Fatal(err)
	}
	owner, _, _, err := e.store.Identity(ctx(t), "sub-firstlast")
	if err != nil || owner.Anchor != "first.last" {
		t.Fatalf("the identity's anchor: %+v %v", owner, err)
	}
	var list struct {
		Member []map[string]any `json:"member"`
	}
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", e.console("bob", false), "", 200)), &list); err != nil {
		t.Fatal(err)
	}
	if len(list.Member) != 1 || list.Member[0]["owner_anchor"] != "first.last" {
		t.Fatalf("the owner's anchor of a member row: %v", list.Member)
	}
	// an anchor that is not the login name (here the sub's own value, as for a name that was held): the
	// directory's, never the login name; and two logins are never told the same one
	person(t, e.env, "sub-zed", "zed")
	a, ok := anchorField(e.console("zed", false))
	if !ok || a != "sub-zed" || a == "zed" {
		t.Fatalf("an anchor that differs from the login name: %q %v", a, ok)
	}
	if b, _ := anchorField(e.console("carol", false)); b == a || b == "" {
		t.Fatalf("two logins were told the same anchor: %q %q", a, b)
	}
}

func btoi(b bool) int {
	if b {
		return 1
	}
	return 0
}

// flagsOf is a PresenceReads that answers from a table by "anchor/agent" and fails for "broken".
type flagsOf map[string]directory.AgentPresence

func (f flagsOf) TrustFlags(_ context.Context, owner, agent string) (directory.AgentPresence, bool, error) {
	if agent == "agent-broken" {
		return directory.AgentPresence{}, false, errors.New("no answer")
	}
	v, ok := f[owner+"/"+agent]
	return v, ok, nil
}

// RT-6.54 step 8, RT-6.52 step 13: her own agents' rows say what each agent's presence states about
// the follow and the level of signed approvals, read under her own anchor; a row whose presence is
// not known or not read says nothing, and the list still comes.
func TestMyAgentsSayWhatTheirPresenceStatesAboutTheFollow(t *testing.T) {
	e := setupHomes(t, Config{Presence: flagsOf{
		"first.last/agent-a": {Follows: true, Pinned: true, Approvals: &directory.AgentApprovals{Level: "host", Until: 9, Iat: 7, Asks: []string{"n1:dev:3"}},
			ForeignRequests: &directory.AgentForeignRequests{Iat: 11}},
		"first.last/agent-b": {Approvals: &directory.AgentApprovals{Level: "all", Asks: []string{}}},
		"other/agent-c": {Follows: true, Pinned: true, Approvals: &directory.AgentApprovals{Level: "none", Until: 9, Iat: 7},
			ForeignRequests: &directory.AgentForeignRequests{Iat: 13}}, // another person's: never asked for under her anchor
	}})
	if _, err := e.store.Login(ctx(t), "sub-firstlast", "first.last", "first.last"); err != nil {
		t.Fatal(err)
	}
	if _, err := e.store.ClaimFreeAccount(ctx(t), "sub-firstlast", "mattermost", "first.last"); err != nil {
		t.Fatal(err)
	}
	dotted := e.realm.Token("first.last", func(c jwt.MapClaims) {
		c["sub"], c["azp"], c["aud"] = "sub-firstlast", consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access", "default-roles-bus"}}
		c["groups"] = []string{"other", testrealm.MemberGroup}
	})
	now := time.Now()
	for _, a := range []string{"agent-a", "agent-b", "agent-broken", "agent-c"} {
		if err := e.store.PutAgentTrust(ctx(t), directory.AgentTrust{Agent: a, Owner: "first.last", Channels: []string{"dev"},
			Home: "dev", Exp: now.Add(10 * time.Minute).Unix(), Iat: now.Unix()}); err != nil {
			t.Fatal(err)
		}
	}
	var out struct {
		Agents []struct {
			Name      string          `json:"name"`
			Follows   *bool           `json:"follows"`
			Pinned    *bool           `json:"pinned"`
			Approvals json.RawMessage `json:"approvals"`
			Foreign   json.RawMessage `json:"foreign_requests"`
		} `json:"agents"`
	}
	if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/my-agents", dotted, "", 200)), &out); err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	for _, a := range out.Agents {
		got[a.Name] = "unknown"
		if a.Follows != nil && a.Pinned != nil {
			got[a.Name] = strconv.FormatBool(*a.Follows) + " " + strconv.FormatBool(*a.Pinned)
		}
		got[a.Name] += string(a.Approvals) + string(a.Foreign)
	}
	want := map[string]string{"agent-a": `true true{"level":"host","until":9,"iat":7,"asks":["n1:dev:3"]}{"iat":11}`, "agent-b": `false false{"level":"all"}`, "agent-broken": "unknown", "agent-c": "unknown"}
	if !maps.Equal(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}

// A retired home is in no served list of a member, and in its owner's only while the term runs
// (ADR-032 point 6, RT-6.50 step 4): after it the home counts no more at the limit either.
func TestHomeListLeavesARetiredHomeOutOfTheLists(t *testing.T) {
	e := setupHomes(t, Config{}) // two homes, a term of 24 hours
	for _, n := range []string{"live", "old"} {
		e.create(t, e.carol, n)
		c := e.home(t, n)
		c.Members = append(c.Members, "sub-bob")
		if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, n)); err != nil {
			t.Fatal(err)
		}
	}
	names := func(tok string) (owned, member []string, held int) {
		t.Helper()
		var list struct {
			Owned  []struct{ Name string } `json:"owned"`
			Member []struct{ Name string } `json:"member"`
			Held   int                     `json:"held"`
			Term   int64                   `json:"retired_term_sec"`
		}
		if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", 200)), &list); err != nil {
			t.Fatal(err)
		}
		for _, h := range list.Owned {
			owned = append(owned, h.Name)
		}
		for _, h := range list.Member {
			member = append(member, h.Name)
		}
		if list.Term != int64(24*time.Hour/time.Second) { // #1264: the term, for "counts until"
			t.Fatalf("retired_term_sec %d, want the configured term", list.Term)
		}
		return owned, member, list.Held
	}
	if o, m, held := names(e.bob); len(o) != 0 || len(m) != 2 || held != 0 {
		t.Fatalf("before the retirement bob has owned %v member %v held %d", o, m, held)
	}
	e.send(t, "POST", "/v1/homes/old/retire", e.carol, "", 200)
	if o, _, held := names(e.carol); len(o) != 2 || held != 2 {
		t.Fatalf("within the term the owner has %v held %d, want both homes and 2", o, held)
	}
	if o, m, _ := names(e.bob); len(o) != 0 || len(m) != 1 || m[0] != "live" {
		t.Fatalf("a member's list is %v, want only the home that lives", m)
	}
	*e.now = e.now.Add(25 * time.Hour)
	if o, _, held := names(e.carol); len(o) != 1 || o[0] != "live" || held != 1 {
		t.Fatalf("after the term the owner has %v held %d, want the live home and 1", o, held)
	}
}

// `retired_names` (#1859): the retired homes the caller owns or is on the member list of, after the
// term too, so a page that missed the retirement drops them; nobody else learns a name.
func TestHomeListNamesTheCallersRetiredHomes(t *testing.T) {
	e := setupHomes(t, Config{}) // a term of 24 hours
	for _, n := range []string{"old", "gone"} {
		e.create(t, e.carol, n)
		c := e.home(t, n)
		c.Members = append(c.Members, "sub-bob")
		if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, n)); err != nil {
			t.Fatal(err)
		}
	}
	retired := func(tok string) []string {
		t.Helper()
		var list struct {
			Retired []string `json:"retired_names"`
		}
		if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", 200)), &list); err != nil {
			t.Fatal(err)
		}
		return list.Retired
	}
	dave := e.realm.Token("dave", func(c jwt.MapClaims) { c["groups"] = []string{testrealm.MemberGroup} })
	if got := retired(e.bob); got != nil {
		t.Fatalf("no home is retired yet, got %v", got)
	}
	e.send(t, "POST", "/v1/homes/old/retire", e.carol, "", 200)
	e.send(t, "POST", "/v1/homes/gone/retire", e.carol, "", 200)
	for _, after := range []time.Duration{0, 25 * time.Hour} { // within the term and past it
		*e.now = e.now.Add(after)
		for who, tok := range map[string]string{"the owner": e.carol, "a member": e.bob} {
			if got := retired(tok); !slices.Equal(got, []string{"gone", "old"}) {
				t.Fatalf("%s after %v has %v, want both retired homes", who, after, got)
			}
		}
		if got := retired(dave); got != nil {
			t.Fatalf("someone who was never in them learns %v", got)
		}
	}
}

// A halted home stays in every list: only retiring takes it out.
func TestHomeListKeepsAHaltedHome(t *testing.T) {
	e := setupHomes(t, Config{})
	e.create(t, e.carol, "mine")
	c := e.home(t, "mine")
	c.Members = append(c.Members, "sub-bob")
	if _, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, "mine")); err != nil {
		t.Fatal(err)
	}
	e.halted(t, "mine", "sub-dave")
	for _, tok := range []string{e.carol, e.bob} {
		out := e.send(t, "GET", "/v1/homes", tok, "", 200)
		if !strings.Contains(out, `"mine"`) {
			t.Fatalf("a halted home is missing from a list: %s", out)
		}
	}
}

// #1192, RT-6.50 step 12: the page learns whether the person is in the home's Mattermost channel,
// and why not; the owner sees who else is missing, a member only their own row.
func TestHomeListSaysWhoIsInTheMattermostChannel(t *testing.T) {
	e := setupHomes(t, Config{HomesPerPerson: 3, HomesRetiredTerm: time.Hour, HomesBridges: []string{"mattermost"}})
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"mine","bridges":["mattermost"]}`, 201)
	e.send(t, "POST", "/v1/homes", e.carol, `{"name":"plain"}`, 201)
	c, rev, _, err := e.store.Channel(ctx(t), "mine")
	if err != nil {
		t.Fatal(err)
	}
	c.Members = append(c.Members, "sub-bob")
	if _, err := e.store.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	type rows struct {
		ChatPeople map[string]struct {
			State  string `json:"state"`
			Why    string `json:"why"`
			Others []struct {
				Sub, Label, Why string
			} `json:"others"`
		} `json:"chat_people"`
	}
	list := func(tok string) rows {
		var r rows
		if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", 200)), &r); err != nil {
			t.Fatal(err)
		}
		return r
	}
	if got := list(e.carol).ChatPeople["mine"].State; got != "unknown" { // the bridge reported nothing yet
		t.Fatalf("before a report: %q", got)
	}
	if _, ok := list(e.carol).ChatPeople["plain"]; ok {
		t.Fatal("a home without a binding has no channel row")
	}
	if err := e.store.SetChatPeople(ctx(t), "mine", directory.ChatReport{Gaps: []directory.ChatGap{
		{Anchor: "sub-carol", Why: directory.GapNoAccount}, {Anchor: "sub-bob", Why: directory.GapNotInTeam},
		{Anchor: "sub-nobody-knows-this-anchor-at-all-xx", Why: directory.GapBot},
	}}, time.Now().Unix()); err != nil {
		t.Fatal(err)
	}
	owner := list(e.carol).ChatPeople["mine"]
	if owner.State != "not_in" || owner.Why != "no_account" || len(owner.Others) != 2 ||
		owner.Others[0].Sub != "sub-bob" || owner.Others[0].Why != "not_in_team" ||
		owner.Others[1].Sub != "" || owner.Others[1].Label != "sub-nobody-k…" {
		t.Fatalf("owner %+v", owner)
	}
	member := list(e.bob).ChatPeople["mine"]
	if member.State != "not_in" || member.Why != "not_in_team" || len(member.Others) != 0 {
		t.Fatalf("member %+v", member)
	}
	if err := e.store.SetChatPeople(ctx(t), "mine", directory.ChatReport{Added: 2}, time.Now().Unix()); err != nil {
		t.Fatal(err)
	}
	if got := list(e.carol).ChatPeople["mine"]; got.State != "in" || len(got.Others) != 0 {
		t.Fatalf("all in: %+v", got)
	}
	e.send(t, "POST", "/v1/homes/mine/retire", e.carol, "", 200)
	if _, ok := list(e.carol).ChatPeople["mine"]; ok {
		t.Fatal("a retired home's channel is archived: no row")
	}
}
