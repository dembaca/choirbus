package admin

// The emergency brake holds the admin API as it holds a login (RT-6.39 step 4): a person a key
// line holds is refused on every route kind, administrators included; a line "*" refuses
// everyone except an administrator with the bus client's token, who keeps the API to clean up;
// a configured brake file that cannot be read refuses everyone with 503.

import (
	"bytes"
	"context"
	"log/slog"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/callout"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// brakeOn is a brake on a file with these lines; nil lines: a configured file that is missing.
func brakeOn(t *testing.T, lines ...string) *callout.Brake {
	t.Helper()
	path := filepath.Join(t.TempDir(), "brake")
	if lines != nil {
		if err := os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return callout.NewBrake(path, nil)
}

// sameStore is a second handler over e's realm and store with cfg, as setupWith builds it.
func sameStore(t *testing.T, e *env, cfg Config) *env {
	t.Helper()
	cfg.AdminGroup, cfg.MemberGroup, cfg.Burst = testrealm.Group, testrealm.MemberGroup, 1000
	h, err := New(cfg, e.realm.Verifier(), e.store)
	if err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	return &env{realm: e.realm, store: e.store, srv: srv, admin: e.admin, bob: e.bob, carol: e.carol}
}

// wantHeld checks a 403 of the brake.
func wantHeld(t *testing.T, what string, code int, body string) {
	t.Helper()
	want(t, what, code, 403, body)
	if !strings.Contains(body, "stopped by the emergency brake") {
		t.Fatalf("%s: not the brake's refusal: %s", what, body)
	}
}

// closeStore ends the store's connection: every read of the directory fails from here.
func closeStore(t *testing.T, e *env) {
	t.Helper()
	js, ok := storeJS.Load(e.store)
	if !ok {
		t.Fatal("no JetStream for the store")
	}
	js.(interface{ Conn() *nats.Conn }).Conn().Close()
}

func TestTheBrakeHoldsAPersonBySubOnAnyPersonRoutes(t *testing.T) {
	var logs bytes.Buffer
	e := byName(t, Config{Brake: brakeOn(t, "sub:sub-bob"), Log: slog.New(slog.NewTextHandler(&logs, nil))}, "bob")
	code, body, _ := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
	wantHeld(t, "bob lists channels", code, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels", e.carol, "")
	want(t, "carol lists channels", code, 200, body)
	for _, w := range []string{`msg="emergency brake"`, "event=held", "by=sub", "sub=sub-bob", "anchor=sub-bob"} {
		if !strings.Contains(logs.String(), w) {
			t.Fatalf("the log lacks %q: %s", w, logs.String())
		}
	}
}

func TestTheBrakeHoldsAPersonBySubOnConsolePersonRoutes(t *testing.T) {
	e := setupHomes(t, Config{Brake: brakeOn(t, "sub:sub-bob")})
	code, body, _ := e.do(t, "GET", "/v1/me/keys", e.console("bob", false), "")
	wantHeld(t, "bob reads his keys", code, body)
	code, body, _ = e.do(t, "GET", "/v1/me/keys", e.console("carol", false), "")
	want(t, "carol reads her keys", code, 200, body)
}

func TestTheBrakeHoldsAnAdministratorBySubOnAdminRoutes(t *testing.T) {
	e := setup(t, Config{Brake: brakeOn(t, "sub:sub-alice")})
	code, body, _ := e.do(t, "GET", "/v1/directory/pending", e.admin, "")
	wantHeld(t, "alice lists the pending claims", code, body)
}

func TestTheBrakeHoldsAPersonByTheAnchorTheDirectoryHolds(t *testing.T) {
	e := byName(t, Config{}, "bob")
	if _, err := e.store.Login(ctx(t), "sub-alice", "alice", "alice"); err != nil {
		t.Fatal(err)
	}
	// the anchor is the directory's, not today's name: bob's is his sub (person writes none)
	for _, c := range []struct{ line, path, tok string }{
		{"Alice", "/v1/directory/pending", e.admin},
		{"sub-bob", "/v1/directory/channels", e.bob},
	} {
		f := sameStore(t, e, Config{Brake: brakeOn(t, c.line)})
		code, body, _ := f.do(t, "GET", c.path, c.tok, "")
		wantHeld(t, "held by the anchor line "+c.line, code, body)
	}
	f := sameStore(t, e, Config{Brake: brakeOn(t, "bob")}) // today's name is no key
	code, body, _ := f.do(t, "GET", "/v1/directory/channels", e.bob, "")
	want(t, "bob by today's name", code, 200, body)
}

// An identity the directory does not know yet is compared by its username, the anchor its first
// login would write; one it knows by its own anchor alone, never by today's name (#336).
func TestTheBrakeHoldsAnIdentityTheDirectoryDoesNotKnowByItsUsername(t *testing.T) {
	e := setup(t, Config{})
	for _, line := range []string{"alice", "ALICE"} {
		f := sameStore(t, e, Config{Brake: brakeOn(t, line)})
		code, body, _ := f.do(t, "GET", "/v1/directory/pending", e.admin, "")
		wantHeld(t, "an administrator the directory does not know, by the line "+line, code, body)
	}
	f := sameStore(t, e, Config{Brake: brakeOn(t, "*", "alice")})
	code, body, _ := f.do(t, "GET", "/v1/directory/channels", e.admin, "")
	wantHeld(t, "an unknown administrator by name beside *", code, body)
	if _, err := e.store.Login(ctx(t), "sub-alice", "alice", "alice-anchor"); err != nil {
		t.Fatal(err)
	}
	code, body, _ = sameStore(t, e, Config{Brake: brakeOn(t, "alice")}).do(t, "GET", "/v1/directory/pending", e.admin, "")
	want(t, "a known administrator with another anchor, by today's name", code, 200, body)
}

func TestAStarLineHoldsEveryPersonButLeavesAnAdministratorsBusTokenThrough(t *testing.T) {
	e := setupHomes(t, Config{Brake: brakeOn(t, "*")})
	code, body, _ := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
	wantHeld(t, "bob on an anyPerson route", code, body)
	code, body, _ = e.do(t, "GET", "/v1/me/keys", e.console("bob", false), "")
	wantHeld(t, "bob on a consolePerson route", code, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels", e.console("alice", true), "")
	wantHeld(t, "an administrator's console token", code, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/pending", e.admin, "")
	want(t, "an administrator on an adminOnly route", code, 200, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels", e.admin, "")
	want(t, "an administrator on an anyPerson route", code, 200, body)
}

// `authd dir members rm` is the members PATCH, an anyPerson route that takes the home's owner and
// adds as well as removes: with a line "*" it holds an administrator in a home they own too.
func TestAStarLineHoldsMembersRmForAnAdministratorToo(t *testing.T) {
	e := byName(t, Config{}, "bob")
	if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "office", Owner: "sub-alice", Members: []string{"sub-bob"}}, 0); err != nil {
		t.Fatal(err)
	}
	if code, body := e.patch(t, e.carol, `{"add_names":["bob"]}`); code != 200 {
		t.Fatalf("add bob: %d %s", code, body)
	}
	f := sameStore(t, e, Config{Brake: brakeOn(t, "*")})
	rm := func(tok, home string) (int, string) {
		_, rev, _, err := e.store.Channel(ctx(t), home)
		if err != nil {
			t.Fatal(err)
		}
		code, body, _ := f.do(t, "PATCH", "/v1/directory/channels/"+home+"/members", tok, `{"remove_names":["bob"]}`, "If-Match", etag(rev))
		return code, body
	}
	code, body := rm(e.carol, "home")
	wantHeld(t, "a plain member removes bob from her home", code, body)
	code, body = rm(e.admin, "office")
	wantHeld(t, "an administrator removes bob from her home", code, body)
	if c, _, _, _ := e.store.Channel(ctx(t), "office"); len(c.Members) != 1 {
		t.Fatalf("office's members after a refused removal: %v", c.Members)
	}
	if m := e.members(t); len(m) != 1 {
		t.Fatalf("home's members: %v", m)
	}
}

func TestAKeyLineHoldsAnAdministratorDespiteAStarLine(t *testing.T) {
	e := setup(t, Config{})
	if _, err := e.store.Login(ctx(t), "sub-alice", "alice", "alice"); err != nil {
		t.Fatal(err)
	}
	for _, line := range []string{"sub:sub-alice", "alice"} {
		f := sameStore(t, e, Config{Brake: brakeOn(t, "*", line)})
		for pattern := range cleanupRoutes {
			method, path, _ := strings.Cut(pattern, " ")
			code, body, _ := f.do(t, method, strings.ReplaceAll(path, "{name}", "home"), e.admin, "{}")
			wantHeld(t, "alice by "+line+" beside * on "+pattern, code, body)
		}
	}
}

func TestAnUnreadableBrakeFileRefusesEveryoneWith503(t *testing.T) {
	e := setup(t, Config{Brake: brakeOn(t)})
	for _, c := range []struct{ name, path, tok string }{
		{"an administrator", "/v1/directory/pending", e.admin}, {"bob", "/v1/directory/channels", e.bob},
	} {
		code, body, _ := e.do(t, "GET", c.path, c.tok, "")
		want(t, c.name, code, 503, body)
		if !strings.Contains(body, "the emergency brake cannot be read") {
			t.Fatalf("%s: %s", c.name, body)
		}
	}
}

// A request that fails before the handler reads the store (428) tells whether the brake read it.
func TestTheBrakeReadsTheAnchorOnlyWithALineAndAFailedReadIs503(t *testing.T) {
	e := setup(t, Config{Brake: brakeOn(t, "# no line")})
	closeStore(t, e)
	code, body, _ := e.do(t, "PUT", "/v1/directory/channels/x", e.admin, "{}")
	want(t, "a brake without a line", code, 428, body)
	f := sameStore(t, e, Config{Brake: brakeOn(t, "sub:sub-someone")})
	code, body, _ = f.do(t, "PUT", "/v1/directory/channels/x", e.admin, "{}")
	want(t, "a brake with a line and no directory", code, 503, body)
	if !strings.Contains(body, "the directory could not be asked") {
		t.Fatalf("not the directory's 503: %s", body)
	}
}

// With a line "*" an administrator's bus client token keeps the routes that clean up, and only
// those: nothing that adds, lifts a halt, hands a home on or reads beyond the directory.
func TestAStarLineLeavesAnAdministratorOnlyTheRoutesThatCleanUp(t *testing.T) {
	e := setupHomes(t, Config{Brake: brakeOn(t, "*")})
	for _, r := range [][3]string{
		{"POST", "/v1/homes", `{"name":"another"}`},
		{"GET", "/v1/homes", ""},
		{"GET", "/v1/my-agents", ""},
		{"DELETE", "/v1/admin/homes/home/halt", ""},
		{"POST", "/v1/admin/homes/home/offer", `{"to":"bob"}`},
		{"POST", "/v1/admin/homes/home/retire", ""},
		{"PATCH", "/v1/directory/channels/home/members", `{"remove_names":["bob"]}`},
		{"GET", "/v1/admin/homes/home/groups", ""},
		{"POST", "/v1/directory/init", ""},
		{"PUT", "/v1/directory/accounts/mattermost/bob", `{"sub":"sub-bob"}`},
	} {
		code, body, _ := e.do(t, r[0], r[1], e.admin, r[2])
		wantHeld(t, "an administrator on "+r[0]+" "+r[1], code, body)
	}
	code, body, _ := e.do(t, "GET", "/v1/directory/pending", e.admin, "")
	want(t, "an administrator reads the claims to drop", code, 200, body)
	if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "office", Owner: "sub-bob"}, 0); err != nil {
		t.Fatal(err)
	}
	code, body, _ = e.do(t, "POST", "/v1/admin/homes/office/halt", e.admin, "")
	want(t, "an administrator halts a home", code, 200, body)
}

// Every route the brake leaves to an administrator under a line "*" is a route of the API: a
// pattern with a typo would name nothing and hold nothing back.
func TestEveryRouteThatCleansUpIsARouteOfTheAPI(t *testing.T) {
	e := setupHomes(t, Config{Brake: brakeOn(t, "*")})
	for pattern := range cleanupRoutes {
		method, path, _ := strings.Cut(pattern, " ")
		path = strings.ReplaceAll(path, "{name}", "home")
		code, body, _ := e.do(t, method, path, e.admin, "{}")
		if strings.Contains(body, "404 page not found") || code == 405 || strings.Contains(body, "stopped by the emergency brake") {
			t.Fatalf("%s: %d %s", pattern, code, body)
		}
	}
}

// The brake comes before the login rule, which enrols a console person the directory does not
// know yet: a person the brake holds is refused before anything is written of them.
func TestABrakedConsolePersonIsRefusedBeforeTheyAreEnrolled(t *testing.T) {
	for _, line := range []string{"sub:sub-newbie", "newbie", "*"} {
		var enrolled []string
		e := setupHomes(t, Config{Brake: brakeOn(t, line), Enrol: func(_ context.Context, id token.Identity) error {
			enrolled = append(enrolled, id.Owner)
			return nil
		}})
		code, body, _ := e.do(t, "GET", "/v1/homes", e.console("newbie", false), "")
		wantHeld(t, "newbie by "+line, code, body)
		if len(enrolled) != 0 {
			t.Fatalf("newbie by %s: enrolled %v", line, enrolled)
		}
	}
}

// Every route of the API runs through the brake: with a line "*" each pattern this package
// registers answers 403 to a person's bus client token and console token, and the brake's
// refusal to the one its route takes. A route added later without `auth` fails here.
func TestAStarLineHoldsEveryRouteOfTheAPI(t *testing.T) {
	files, err := filepath.Glob("*.go")
	if err != nil {
		t.Fatal(err)
	}
	registered := regexp.MustCompile(`mux\.HandleFunc\("([A-Z]+) ([^"]+)"`)
	e := setupHomes(t, Config{Brake: brakeOn(t, "*"), PreAuthBurst: 1000})
	n := 0
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		src, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		for _, m := range registered.FindAllStringSubmatch(string(src), -1) {
			n++
			path := regexp.MustCompile(`\{[a-z_]+\}`).ReplaceAllString(m[2], "home")
			held := false
			for _, tok := range []string{e.bob, e.console("bob", false)} {
				code, body, _ := e.do(t, m[1], path, tok, "{}")
				if code != 403 {
					t.Fatalf("%s %s under a line *: %d %s", m[1], m[2], code, body)
				}
				held = held || strings.Contains(body, "stopped by the emergency brake")
			}
			if !held {
				t.Fatalf("%s %s: the brake never answered", m[1], m[2])
			}
		}
	}
	if n < 30 {
		t.Fatalf("found %d routes, the pattern no longer matches the registrations", n)
	}
}

// The console's read of posts runs on the brake as every route does: a person a key line holds,
// everyone under a line "*" (an administrator's console token too) and everyone under a brake
// file that cannot be read are refused, and no read reaches the consumers manager.
func TestTheBrakeHoldsTheReadOfPostsAndMakesNoConsumer(t *testing.T) {
	body := `{"login":"` + readLogin + `","home":"devhome","ids":["n1:devhome:3"]}`
	for _, c := range []struct {
		name  string
		lines []string
		code  int
		toks  func(e *homesEnv) []string
	}{
		{"a sub line", []string{"sub:sub-bob"}, 403, func(e *homesEnv) []string { return []string{e.console("bob", false)} }},
		// the homes setup's anchor of bob is his sub
		{"an anchor line", []string{"sub-bob"}, 403, func(e *homesEnv) []string { return []string{e.console("bob", false)} }},
		{"a line *", []string{"*"}, 403, func(e *homesEnv) []string {
			return []string{e.console("bob", false), e.console("alice", true)}
		}},
		{"an unreadable brake file", nil, 503, func(e *homesEnv) []string { return []string{e.console("bob", false)} }},
	} {
		rec := &readRec{}
		e := setupHomes(t, Config{PersonPrefix: "person-", Reads: rec, Brake: brakeOn(t, c.lines...)})
		if anchor := anchorOfSub(t, e, "sub-bob"); anchor != "sub-bob" {
			t.Fatalf("bob's anchor: %s", anchor)
		}
		if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "devhome", Owner: "sub-carol", Members: []string{"sub-bob"}}, 0); err != nil {
			t.Fatal(err)
		}
		for _, tok := range c.toks(e) {
			code, out, _ := e.do(t, "POST", "/v1/post-read", tok, body)
			if c.code == 403 {
				wantHeld(t, c.name, code, out)
			} else {
				want(t, c.name, code, c.code, out)
			}
		}
		if n := len(rec.calls()); n != 0 {
			t.Fatalf("%s: %d reads reached the consumers manager", c.name, n)
		}
	}
}

// TestTheBrakesWordsAreTheCallouts: the causes the admin API tells apart and its refusal's text are
// the callout's own (RT-6.39 step 4).
func TestTheBrakesWordsAreTheCallouts(t *testing.T) {
	for name, pair := range map[string][2]string{
		"all":        {brakeByAll, callout.ByAll},
		"unreadable": {brakeByUnreadable, callout.ByUnreadable},
		"stopped":    {brakeStopped, callout.ErrStopped.Error()},
	} {
		if pair[0] != pair[1] {
			t.Errorf("%s: the admin API says %q, the callout %q", name, pair[0], pair[1])
		}
	}
}
