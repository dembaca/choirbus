package admin

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/callout"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

func ctx(t *testing.T) context.Context {
	t.Helper()
	c, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	t.Cleanup(cancel)
	return c
}

// newStore starts a NATS server with JetStream and returns a directory over
// a fresh bucket.
func newStore(t *testing.T) *directory.Store {
	t.Helper()
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	s, err := directory.Open(ctx(t), js, "", false)
	if err != nil {
		t.Fatal(err)
	}
	storeJS.Store(s, js)
	return s
}

// withBrake gives a test's config a brake that holds nobody when it names none.
func withBrake(cfg *Config) {
	if cfg.Brake == nil {
		cfg.Brake = callout.NewBrake("", nil)
	}
}

// storeJS is each test store's JetStream, for a test that puts a raw value into its bucket.
var storeJS sync.Map

type env struct {
	realm *testrealm.Realm
	store *directory.Store
	srv   *httptest.Server
	admin string // alice, in the admin group
	bob   string // in another group
	carol string // in another group; owns channels
}

// moveAccount moves the chat name `name` to the identity `sub` as an
// administrator's confirmed move does (PutAccount over the index entry's
// current revision).
func moveAccount(t *testing.T, store *directory.Store, sub, name string) error {
	t.Helper()
	_, rev, _, ok, err := store.Account(ctx(t), "mattermost", name)
	if err != nil || !ok {
		t.Fatalf("the index entry of %s: ok %v, %v", name, ok, err)
	}
	_, err = store.PutAccount(ctx(t), sub, "mattermost", name, rev)
	return err
}

func setup(t *testing.T, cfg Config) *env {
	t.Helper()
	return setupWith(t, cfg, testrealm.NewChat("alice", "bob", "carol", "mal"))
}

func setupWith(t *testing.T, cfg Config, chat *testrealm.Chat) *env {
	t.Helper()
	realm := testrealm.New(t)
	v := realm.Verifier()
	store := newStore(t)
	cfg.AdminGroup = testrealm.Group
	cfg.MemberGroup = testrealm.MemberGroup
	withBrake(&cfg)
	h, err := New(cfg, v, store)
	if err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	other := func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} }
	return &env{realm: realm, store: store, srv: srv, admin: realm.Token("alice", nil),
		bob: realm.Token("bob", other), carol: realm.Token("carol", other)}
}

func (e *env) do(t *testing.T, method, path, tok, body string, hdr ...string) (int, string, http.Header) {
	t.Helper()
	req, err := http.NewRequest(method, e.srv.URL+path, strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	if tok != "" {
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	for i := 0; i+1 < len(hdr); i += 2 {
		req.Header.Set(hdr[i], hdr[i+1])
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b), resp.Header
}

func want(t *testing.T, what string, got, code int, body string) {
	t.Helper()
	if got != code {
		t.Fatalf("%s: HTTP %d, want %d: %s", what, got, code, body)
	}
}

func TestNewNeedsAnAdminGroup(t *testing.T) {
	if _, err := New(Config{}, nil, nil); err == nil {
		t.Fatal("no admin group accepted")
	}
	if _, err := New(Config{AdminGroup: "/"}, nil, nil); err == nil {
		t.Fatal("empty admin group accepted")
	}
	for _, g := range []string{"/x/", "x/", "a b", " x", "x\t"} {
		if _, err := New(Config{AdminGroup: g, MemberGroup: "m"}, nil, nil); err == nil {
			t.Fatalf("admin group %q accepted", g)
		}
	}
}

func TestAuthMatrix(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	expired := e.realm.Token("alice", func(c jwt.MapClaims) { c["exp"] = time.Now().Add(-time.Hour).Unix() })
	wrongAud := e.realm.Token("alice", func(c jwt.MapClaims) { c["aud"] = []string{"other-client"} })
	for name, tok := range map[string]string{"no token": "", "wrong audience": wrongAud, "expired": expired, "garbage": "abc"} {
		code, body, _ := e.do(t, "GET", "/v1/directory/channels", tok, "")
		want(t, name, code, 401, body)
		if tok != "" && strings.Contains(body, tok) {
			t.Fatalf("%s: the token is echoed", name)
		}
	}
	code, body, _ := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
	want(t, "non-admin list", code, 200, body)
	if strings.TrimSpace(body) != "[]" {
		t.Fatalf("empty directory: %s", body)
	}
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/town", e.bob, `{"owner":"sub-carol"}`, "If-None-Match", "*")
	want(t, "non-admin put", code, 403, body)
	for _, p := range []string{"/v1/directory/pending"} {
		m := "GET"
		code, body, _ = e.do(t, m, p, e.bob, "")
		want(t, "non-admin "+p, code, 403, body)
	}
	// the group with a leading slash, as Keycloak's full path gives it
	slash := e.realm.Token("bob", func(c jwt.MapClaims) { c["groups"] = []string{"/" + testrealm.Group} })
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/slash", slash, `{}`, "If-None-Match", "*")
	want(t, "slash group", code, 201, body)
}

func TestChannelPreconditions(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	const path = "/v1/directory/channels/town"
	h := seed(t, e, directory.Channel{Name: "town", Owner: "sub-carol", Public: true, Bindings: map[string]string{"mattermost": "town"}})
	tag := h.Get("ETag")
	if tag == "" {
		t.Fatal("no ETag")
	}
	code, body, _ := e.do(t, "PUT", path, e.admin, `{}`, "If-None-Match", "*")
	want(t, "create twice", code, 409, body)
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"owner":"sub-carol"}`)
	want(t, "no precondition", code, 428, body)
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"owner":"sub-carol"}`, "If-Match", `"999999"`)
	want(t, "stale", code, 409, body)
	// members are kept on update
	code, body, h = e.do(t, "PATCH", path+"/members", e.carol, `{"add":["sub-bob"]}`, "If-Match", tag)
	want(t, "add member", code, 200, body)
	code, body, h = e.do(t, "PUT", path, e.admin, `{"owner":"sub-carol","public":false}`, "If-Match", h.Get("ETag"))
	want(t, "update", code, 200, body)
	var c directory.Channel
	_ = json.Unmarshal([]byte(body), &c)
	if c.Public || len(c.Members) != 1 || c.Members[0] != "sub-bob" {
		t.Fatalf("members not kept: %+v", c)
	}
	code, body, h = e.do(t, "GET", path, e.bob, "")
	want(t, "get", code, 200, body)
	if h.Get("ETag") == "" {
		t.Fatal("no ETag on get")
	}
	code, body, _ = e.do(t, "GET", "/v1/directory/channels/none", e.bob, "")
	want(t, "missing", code, 404, body)
}

func TestMembersOnlyByTheOwner(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	const path = "/v1/directory/channels/home"
	h := seed(t, e, directory.Channel{Name: "home", Owner: "sub-carol"})
	tag := h.Get("ETag")
	code, body, _ := e.do(t, "PATCH", path+"/members", e.admin, `{"add":["sub-bob"]}`, "If-Match", tag)
	want(t, "admin, not owner", code, 403, body)
	code, body, _ = e.do(t, "PATCH", path+"/members", e.bob, `{"add":["sub-bob"]}`, "If-Match", tag)
	want(t, "other, who does not see the private channel", code, 404, body)
	code, body, _ = e.do(t, "PATCH", path+"/members", e.carol, `{"add":["sub-bob"]}`)
	want(t, "owner, no If-Match", code, 428, body)
	code, body, _ = e.do(t, "PATCH", path+"/members", e.carol, `{"add":["sub-bob"]}`, "If-Match", `"999999"`)
	want(t, "owner, stale", code, 409, body)
	code, body, _ = e.do(t, "PATCH", path+"/members", e.carol, `{"add":["sub-zed","sub-bob","sub-bob"]}`, "If-Match", tag)
	want(t, "owner", code, 200, body)
	var c directory.Channel
	_ = json.Unmarshal([]byte(body), &c)
	if strings.Join(c.Members, ",") != "sub-bob,sub-zed" {
		t.Fatalf("members: %v", c.Members)
	}
	code, body, h = e.do(t, "GET", path, e.bob, "")
	want(t, "get", code, 200, body)
	code, body, _ = e.do(t, "PATCH", path+"/members", e.carol, `{"remove":["sub-zed"]}`, "If-Match", h.Get("ETag"))
	want(t, "remove", code, 200, body)
	if strings.Contains(body, "sub-zed") {
		t.Fatalf("not removed: %s", body)
	}

	_, _, h = e.do(t, "PUT", "/v1/directory/channels/orphan", e.admin, `{"owner":""}`, "If-None-Match", "*")
	for name, tok := range map[string]string{"admin": e.admin, "owner-less carol": e.carol, "bob": e.bob} {
		code, body, _ = e.do(t, "PATCH", "/v1/directory/channels/orphan/members", tok, `{"add":["sub-bob"]}`, "If-Match", h.Get("ETag"))
		wantCode := 404 // a private channel one is not in looks missing
		if name == "admin" {
			wantCode = 403
		}
		want(t, "no owner, "+name, code, wantCode, body)
	}
}

func TestBodyRules(t *testing.T) {
	e := setup(t, Config{})
	big := `{"owner":"` + strings.Repeat("a", 70<<10) + `"}`
	code, body, _ := e.do(t, "PUT", "/v1/directory/channels/big", e.admin, big, "If-None-Match", "*")
	want(t, "too big", code, 413, body)
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/odd", e.admin, `{"owner":"","members":["x"]}`, "If-None-Match", "*")
	want(t, "unknown field", code, 400, body)
	code, body, _ = e.do(t, "PUT", "/v1/directory/channels/Odd", e.admin, `{}`, "If-None-Match", "*")
	want(t, "bad name", code, 400, body)
}

func TestRateLimit(t *testing.T) {
	e := setup(t, Config{Burst: 3, RatePerSec: 0.001})
	var codes []int
	for range 5 {
		code, _, _ := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
		codes = append(codes, code)
	}
	if codes[2] != 200 || codes[3] != 429 || codes[4] != 429 {
		t.Fatalf("codes %v", codes)
	}
}

// #1883: a refused request names the wait until a token is free, in whole seconds
// rounded up; and a refused try takes no token, so the next refusal names the same
// wait and never one further back.
func TestARefusalNamesTheWaitAndTakesNoToken(t *testing.T) {
	e := setup(t, Config{Burst: 1, RatePerSec: 0.5}) // one token, then one every two seconds
	code, body, _ := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
	want(t, "the burst", code, 200, body)
	var waits []string
	for range 2 {
		code, body, h := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
		want(t, "refused", code, 429, body)
		waits = append(waits, h.Get("Retry-After"))
	}
	if waits[0] != "2" || waits[1] != "2" {
		t.Fatalf("the refusals name %v, want [2 2]: not named, or a refused try pushed the wait back", waits)
	}
}

// RT-6.40 step 3, ADR-016 point 4: nobody reads the member list of a private channel they are
// not in; an admin reads every channel. A private channel looks missing.
func TestReadingShowsOnlyWhatOneMaySee(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	seed(t, e, directory.Channel{Name: "secret", Owner: "sub-carol"})
	seed(t, e, directory.Channel{Name: "town", Owner: "sub-carol", Public: true})
	names := func(tok string) string {
		t.Helper()
		code, body, _ := e.do(t, "GET", "/v1/directory/channels", tok, "")
		want(t, "list", code, 200, body)
		var chs []directory.Channel
		_ = json.Unmarshal([]byte(body), &chs)
		var out []string
		for _, c := range chs {
			out = append(out, c.Name)
		}
		return strings.Join(out, ",")
	}
	if got := names(e.bob); got != "town" {
		t.Fatalf("bob lists %q", got)
	}
	if got := names(e.carol); got != "secret,town" {
		t.Fatalf("carol, the owner, lists %q", got)
	}
	if got := names(e.admin); got != "secret,town" {
		t.Fatalf("the admin lists %q", got)
	}
	code, body, _ := e.do(t, "GET", "/v1/directory/channels/secret", e.bob, "")
	want(t, "bob reads secret", code, 404, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels/secret", e.carol, "")
	want(t, "carol reads secret", code, 200, body)
}

func TestPatchDoesNotRevealAPrivateChannel(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	h := seed(t, e, directory.Channel{Name: "secret", Owner: "sub-carol"})
	tag := h.Get("ETag")
	_, _, _ = e.do(t, "PATCH", "/v1/directory/channels/secret/members", e.carol, `{"add":["sub-bob"]}`, "If-Match", tag)
	_, _, h = e.do(t, "GET", "/v1/directory/channels/secret", e.carol, "")
	tag = h.Get("ETag")
	mal := e.realm.Token("mal", func(c jwt.MapClaims) { c["groups"] = []string{"other", testrealm.MemberGroup} })
	code, missing, _ := e.do(t, "PATCH", "/v1/directory/channels/nowhere/members", mal, `{"add":["x"]}`, "If-Match", tag)
	want(t, "missing", code, 404, missing)
	code, body, _ := e.do(t, "PATCH", "/v1/directory/channels/secret/members", mal, `{"add":["x"]}`, "If-Match", tag)
	want(t, "non-member, private", code, 404, body)
	if body != missing {
		t.Fatalf("a private channel answers differently from a missing one: %q vs %q", body, missing)
	}
	code, body, _ = e.do(t, "PATCH", "/v1/directory/channels/secret/members", e.bob, `{"add":["x"]}`, "If-Match", tag)
	want(t, "member, not owner", code, 403, body)
}

func TestARateLimitIsPerIdentityNotPerAddress(t *testing.T) {
	e := setup(t, Config{Burst: 2, RatePerSec: 0.001})
	var codes []int
	for range 3 {
		code, _, _ := e.do(t, "GET", "/v1/directory/channels", e.bob, "")
		codes = append(codes, code)
	}
	if codes[0] != 200 || codes[1] != 200 || codes[2] != 429 {
		t.Fatalf("bob: %v", codes)
	}
	code, body, _ := e.do(t, "GET", "/v1/directory/channels", e.carol, "")
	want(t, "another sub, same address", code, 200, body)
}

func TestThePreAuthLimitAnswersAFloodWithoutTokens(t *testing.T) {
	e := setup(t, Config{PreAuthBurst: 3, PreAuthRatePerSec: 0.001})
	var codes []int
	for range 5 {
		code, _, _ := e.do(t, "GET", "/v1/directory/channels", "", "")
		codes = append(codes, code)
	}
	if codes[2] != 401 || codes[3] != 429 || codes[4] != 429 {
		t.Fatalf("codes %v", codes)
	}
}

// #1883: the flood refusal, before the token is even checked, names its wait too.
func TestAFloodBeforeTheTokenIsCheckedNamesItsWait(t *testing.T) {
	e := setup(t, Config{PreAuthBurst: 1, PreAuthRatePerSec: 0.5})
	code, body, _ := e.do(t, "GET", "/v1/directory/channels", "", "")
	want(t, "no token", code, 401, body)
	code, body, h := e.do(t, "GET", "/v1/directory/channels", "", "")
	want(t, "refused", code, 429, body)
	if got := h.Get("Retry-After"); got != "2" {
		t.Fatalf("the flood refusal names %q, want \"2\"", got)
	}
}

func TestRefusalsAreLoggedWithoutTheToken(t *testing.T) {
	var buf bytes.Buffer
	e := setup(t, Config{Burst: 100, Log: slog.New(slog.NewTextHandler(&buf, nil))})
	code, body, _ := e.do(t, "PUT", "/v1/directory/channels/x", e.bob, `{}`, "If-None-Match", "*")
	want(t, "403", code, 403, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels", "", "")
	want(t, "401", code, 401, body)
	log := buf.String()
	for _, w := range []string{"sub-bob", "preferred_username=bob", "status=403", "status=401", "remote=127.0.0.1", "reason="} {
		if !strings.Contains(log, w) {
			t.Fatalf("log lacks %q: %s", w, log)
		}
	}
	if strings.Contains(log, e.bob) {
		t.Fatal("the token is logged")
	}
}

func TestTheConfirmRouteWantsTheAdminGroup(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	code, body, _ := e.do(t, "POST", "/v1/directory/pending/bob/confirm", e.bob, "", "If-Match", `"1"`)
	want(t, "non-admin confirm", code, 403, body)
}

// A token whose user name equals someone's sub string, with another sub, is
// not that someone: membership and ownership compare the sub.
func TestOwnershipComparesTheSubNotTheUserName(t *testing.T) {
	chat := testrealm.NewChat("alice", "carol", "mal")
	e := setupWith(t, Config{Burst: 100}, chat)
	_, _, h := e.do(t, "PUT", "/v1/directory/channels/secret", e.admin, `{"owner":"sub-carol","public":false,"bindings":{}}`, "If-None-Match", "*")
	mal := e.realm.Token("mal", func(c jwt.MapClaims) {
		c["groups"] = []string{"other", testrealm.MemberGroup}
		c["preferred_username"] = "sub-carol"
	})
	code, body, _ := e.do(t, "PATCH", "/v1/directory/channels/secret/members", mal, `{"add":["x"]}`, "If-Match", h.Get("ETag"))
	if code != 403 && code != 404 {
		t.Fatalf("patch by a look-alike: HTTP %d: %s", code, body)
	}
	code, body, _ = e.do(t, "GET", "/v1/directory/channels/secret", mal, "")
	want(t, "get by a look-alike", code, 404, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels", mal, "")
	want(t, "list", code, 200, body)
	if strings.TrimSpace(body) != "[]" {
		t.Fatalf("the look-alike lists %s", body)
	}
}

// ADR-016, the owner's decision 3: an entry in the directory empowers nobody. The right of an
// administrator comes from the token's group alone, so the owner of a channel and its members
// are refused on every admin-only route, while an owner keeps what is the owner's (the members).
func TestAnEntryInTheDirectoryMakesNobodyAnAdministrator(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	const path = "/v1/directory/channels/home"
	h := seed(t, e, directory.Channel{Name: "home", Owner: "sub-carol", Members: []string{"sub-bob"}})
	tag := h.Get("ETag")
	for name, tok := range map[string]string{"the owner": e.carol, "a member": e.bob} {
		for _, r := range []struct{ method, path, body string }{
			{"PUT", path, `{"owner":"sub-mal","public":true}`},
			{"POST", "/v1/directory/init", `{}`},
			{"GET", "/v1/directory/pending", ``},
			{"POST", "/v1/directory/pending/home/confirm", `{}`},
			{"DELETE", "/v1/directory/pending/home", ``},
			{"GET", "/v1/directory/accounts/mattermost/carol", ``},
			{"POST", "/v1/admin/homes/home/halt", `{}`},
			{"POST", "/v1/admin/homes/home/retire", `{}`},
			{"POST", "/v1/admin/homes/home/offer", `{}`},
			{"GET", "/v1/admin/homes/orphaned", ``},
		} {
			code, body, _ := e.do(t, r.method, r.path, tok, r.body, "If-Match", tag)
			want(t, name+" on "+r.method+" "+r.path, code, 403, body)
		}
	}
	// nothing changed: the owner is still carol and the channel is still private
	code, body, _ := e.do(t, "GET", path, e.carol, "")
	want(t, "the channel after the refusals", code, 200, body)
	var c directory.Channel
	_ = json.Unmarshal([]byte(body), &c)
	if c.Owner != "sub-carol" || c.Public || len(c.Members) != 1 || c.Members[0] != "sub-bob" {
		t.Fatalf("a refused request changed the channel: %+v", c)
	}
}

func TestTheAdminGroupMatchIsExact(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	g := testrealm.Group
	for _, groups := range [][]string{{"DIR-" + g}, {g + "-x"}, {"x-" + g}, {strings.ToUpper(g)}, {"//" + g}, {"/" + g + "/"}, {"x/" + g}} {
		tok := e.realm.Token("bob", func(c jwt.MapClaims) { c["groups"] = groups })
		code, body, _ := e.do(t, "PUT", "/v1/directory/channels/x", tok, `{}`, "If-None-Match", "*")
		want(t, "groups "+strings.Join(groups, ","), code, 403, body)
	}
}

// #376: the admin group follows the approvers' rule: a top-level group with or without
// its "/", a subgroup only by its full path.
func TestTheAdminGroupFollowsTheApproversRule(t *testing.T) {
	h := &handler{cfg: Config{AdminGroup: "/" + testrealm.Group}}
	g := testrealm.Group
	for groups, want := range map[string]bool{g: true, "/" + g: true, "/p/" + g: false, "p/" + g: false, "//" + g: false} {
		if got := h.isAdmin(token.Identity{Groups: []string{groups}}); got != want {
			t.Errorf("group %q: admin %v, want %v", groups, got, want)
		}
	}
	sub := &handler{cfg: Config{AdminGroup: "/p/" + g}}
	if !sub.isAdmin(token.Identity{Groups: []string{"/p/" + g}}) || sub.isAdmin(token.Identity{Groups: []string{g}}) {
		t.Error("a subgroup path matches only itself")
	}
}

func TestAMemberReadsAPrivateChannel(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	h := seed(t, e, directory.Channel{Name: "secret", Owner: "sub-carol"})
	code, body, _ := e.do(t, "PATCH", "/v1/directory/channels/secret/members", e.carol, `{"add":["sub-bob"]}`, "If-Match", h.Get("ETag"))
	want(t, "add", code, 200, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/channels/secret", e.bob, "")
	want(t, "member reads", code, 200, body)
}

func TestAnIDTokenIsRefusedEverywhere(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	id := e.realm.Token("alice", func(c jwt.MapClaims) { c["typ"] = "ID" })
	for _, r := range [][2]string{
		{"GET", "/v1/directory/channels"}, {"GET", "/v1/directory/channels/x"}, {"PUT", "/v1/directory/channels/x"},
		{"PATCH", "/v1/directory/channels/x/members"},
		{"GET", "/v1/directory/pending"}, {"POST", "/v1/directory/pending/x/confirm"},
	} {
		code, body, _ := e.do(t, r[0], r[1], id, `{}`, "If-None-Match", "*", "If-Match", `"1"`)
		want(t, r[0]+" "+r[1], code, 401, body)
	}
}

// RT-6.40 step 9, issue #59: the account index's admin API.
func TestAccountEndpoints(t *testing.T) {
	var logs bytes.Buffer
	e := setup(t, Config{Burst: 100, Log: slog.New(slog.NewTextHandler(&logs, nil))})
	for _, sub := range []string{"sub-a", "sub-b"} {
		if _, err := e.store.Login(ctx(t), sub, "x", ""); err != nil {
			t.Fatal(err)
		}
	}
	const path = "/v1/directory/accounts/mattermost/alice"
	code, body, _ := e.do(t, "GET", path, e.bob, "")
	want(t, "not an admin", code, 403, body)
	code, body, _ = e.do(t, "PUT", path, e.bob, `{"sub":"sub-a"}`, "If-None-Match", "*")
	want(t, "not an admin, put", code, 403, body)
	code, body, _ = e.do(t, "DELETE", path, e.bob, "", "If-Match", `"1"`)
	want(t, "not an admin, delete", code, 403, body)
	code, body, _ = e.do(t, "GET", path, e.admin, "")
	want(t, "missing", code, 404, body)
	code, body, _ = e.do(t, "GET", "/v1/directory/accounts/mattermost/Bad%20Name", e.admin, "")
	want(t, "bad name", code, 400, body)
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"sub":"sub-a"}`)
	want(t, "no precondition", code, 428, body)
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"sub":"sub-nobody"}`, "If-None-Match", "*")
	want(t, "unknown identity", code, 404, body)
	if !strings.Contains(body, "no identity") {
		t.Fatalf("unclear message: %s", body)
	}
	code, body, h := e.do(t, "PUT", path, e.admin, `{"sub":"sub-a"}`, "If-None-Match", "*")
	want(t, "create", code, 200, body)
	tag := h.Get("ETag")
	var v struct {
		Product, Name, Sub, MovedFrom string
		Revision                      uint64
	}
	_ = json.Unmarshal([]byte(body), &v)
	if tag == "" || v.Product != "mattermost" || v.Name != "alice" || v.Sub != "sub-a" || v.Revision == 0 || v.MovedFrom != "" {
		t.Fatalf("create answered %s (ETag %q)", body, tag)
	}
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"sub":"sub-b"}`, "If-None-Match", "*")
	want(t, "create twice", code, 409, body)
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"sub":"sub-b"}`, "If-Match", `"999999"`)
	want(t, "stale replace", code, 409, body)
	code, body, h = e.do(t, "GET", path, e.admin, "")
	want(t, "get", code, 200, body)
	if h.Get("ETag") != tag {
		t.Fatalf("ETag %q, want %q", h.Get("ETag"), tag)
	}
	code, body, h = e.do(t, "PUT", path, e.admin, `{"sub":"sub-b"}`, "If-Match", tag)
	want(t, "replace", code, 200, body)
	if !strings.Contains(body, `"moved_from":"sub-a"`) || !strings.Contains(body, `"sub":"sub-b"`) {
		t.Fatalf("replace answered %s", body)
	}
	if id, ok, _ := e.store.ByAccount(ctx(t), "mattermost", "alice"); !ok || id.Sub != "sub-b" {
		t.Fatalf("after replace: %+v", id)
	}
	for _, w := range []string{"account set", "name=alice", "old_sub=sub-a", "new_sub=sub-b"} {
		if !strings.Contains(logs.String(), w) {
			t.Errorf("log lacks %q: %s", w, logs.String())
		}
	}
	code, body, _ = e.do(t, "GET", path, e.admin, "")
	want(t, "get moved", code, 200, body)
	if !strings.Contains(body, `"moved_from":"sub-a"`) {
		t.Fatalf("get lacks moved_from: %s", body)
	}
	code, body, _ = e.do(t, "DELETE", path, e.admin, "")
	want(t, "delete without precondition", code, 428, body)
	code, body, _ = e.do(t, "DELETE", path, e.admin, "", "If-Match", tag)
	want(t, "delete over an old revision", code, 409, body)
	code, body, h = e.do(t, "GET", path, e.admin, "")
	want(t, "get again", code, 200, body)
	code, body, _ = e.do(t, "DELETE", path, e.admin, "", "If-Match", h.Get("ETag"))
	want(t, "delete", code, 204, body)
	if !strings.Contains(logs.String(), "account removed") {
		t.Errorf("no log of the delete: %s", logs.String())
	}
	code, body, _ = e.do(t, "GET", path, e.admin, "")
	want(t, "gone", code, 404, body)
}

// RT-6.40 step 9: an admin's PUT whose records do not all follow the key is
// logged as incomplete, with both subs.
func TestAnIncompleteAccountPutIsLogged(t *testing.T) {
	var logs bytes.Buffer
	e := setup(t, Config{Burst: 100, Log: slog.New(slog.NewTextHandler(&logs, nil))})
	for _, sub := range []string{"sub-a", "sub-b"} {
		if _, err := e.store.Login(ctx(t), sub, "x", ""); err != nil {
			t.Fatal(err)
		}
	}
	const path = "/v1/directory/accounts/mattermost/alice"
	code, body, h := e.do(t, "PUT", path, e.admin, `{"sub":"sub-a"}`, "If-None-Match", "*")
	want(t, "create", code, 200, body)
	t.Cleanup(directory.SetAccountStepForTest(func(at string) error {
		if at == "key moved" {
			return errors.New("stopped")
		}
		return nil
	}))
	code, body, _ = e.do(t, "PUT", path, e.admin, `{"sub":"sub-b"}`, "If-Match", h.Get("ETag"))
	if code < 500 {
		t.Fatalf("the stopped PUT answered %d: %s", code, body)
	}
	for _, w := range []string{"account set, incomplete", "old_sub=sub-a", "new_sub=sub-b"} {
		if !strings.Contains(logs.String(), w) {
			t.Errorf("log lacks %q: %s", w, logs.String())
		}
	}
}

// RT-6.40 step 9: an admin's PUT or DELETE that finishes an unfinished move
// logs the old holder it released.
func TestAnAdminWriteLogsTheUnfinishedMoveItFinishes(t *testing.T) {
	for _, method := range []string{"PUT", "DELETE"} {
		t.Run(method, func(t *testing.T) {
			var logs bytes.Buffer
			e := setup(t, Config{Burst: 100, Log: slog.New(slog.NewTextHandler(&logs, nil))})
			for _, sub := range []string{"sub-a", "sub-b", "sub-c"} {
				if _, err := e.store.Login(ctx(t), sub, "x", ""); err != nil {
					t.Fatal(err)
				}
			}
			if _, err := e.store.ClaimFreeAccount(ctx(t), "sub-a", "mattermost", "alice"); err != nil {
				t.Fatal(err)
			}
			restore := directory.SetAccountStepForTest(func(at string) error {
				if at == "key moved" {
					return errors.New("stopped")
				}
				return nil
			})
			if err := moveAccount(t, e.store, "sub-b", "alice"); err == nil {
				t.Fatal("the move did not stop")
			}
			restore()
			const path = "/v1/directory/accounts/mattermost/alice"
			code, body, h := e.do(t, "GET", path, e.admin, "")
			want(t, "get", code, 200, body)
			if method == "PUT" {
				code, body, _ = e.do(t, "PUT", path, e.admin, `{"sub":"sub-c"}`, "If-Match", h.Get("ETag"))
				want(t, "put", code, 200, body)
			} else {
				code, body, _ = e.do(t, "DELETE", path, e.admin, "", "If-Match", h.Get("ETag"))
				want(t, "delete", code, 204, body)
			}
			for _, w := range []string{"unfinished account move finished", "released=sub-a"} {
				if !strings.Contains(logs.String(), w) {
					t.Errorf("log lacks %q: %s", w, logs.String())
				}
			}
		})
	}
}

// seed writes a channel straight into the store, as the import does: an
// administrator no longer creates a home for another person over the API
// (that is an offer, ADR-023 point 5). It returns the ETag as a header.
func seed(t *testing.T, e *env, c directory.Channel) http.Header {
	t.Helper()
	rev, err := e.store.PutChannel(ctx(t), c, 0)
	if err != nil {
		t.Fatal(err)
	}
	return http.Header{"Etag": []string{etag(rev)}}
}

// ADR-032 point 1, RT-6.39 step 5: plan B has no switch. A console or authd
// before 0.118.0 may still send `planb` in a PUT: it is accepted, ignored and
// never stored or answered.
func TestAPlanBKeyInAPutIsIgnored(t *testing.T) {
	e := setup(t, Config{})
	code, body, _ := e.do(t, "PUT", "/v1/directory/channels/old", e.admin, `{"owner":"","planb":[1,2,99]}`, "If-None-Match", "*")
	want(t, "create with planb", code, 201, body)
	if strings.Contains(body, "planb") {
		t.Errorf("the answer names planb: %s", body)
	}
	c, _, ok, err := e.store.Channel(ctx(t), "old")
	raw, _ := json.Marshal(c)
	if err != nil || !ok || strings.Contains(string(raw), "planb") {
		t.Errorf("stored %s, %v", raw, err)
	}
}

// ADR-032 point 3: an installation with nothing to import marks its directory
// with `POST /v1/directory/init` (`authd dir init`), an administrator's, once.
func TestAnAdminMarksTheDirectoryOnce(t *testing.T) {
	e := setup(t, Config{Burst: 100})
	code, body, _ := e.do(t, "POST", "/v1/directory/init", e.bob, "")
	want(t, "non-admin init", code, 403, body)
	if ok, err := e.store.Imported(ctx(t)); err != nil || ok {
		t.Fatalf("marked by a non-admin: %v %v", ok, err)
	}
	code, body, _ = e.do(t, "POST", "/v1/directory/init", e.admin, "")
	want(t, "init", code, 200, body)
	if ok, err := e.store.Imported(ctx(t)); err != nil || !ok {
		t.Fatalf("not marked: %v %v", ok, err)
	}
	code, body, _ = e.do(t, "POST", "/v1/directory/init", e.admin, "")
	want(t, "second init", code, 409, body)
}

func TestNewNeedsTheEmergencyBrake(t *testing.T) {
	_, err := New(Config{AdminGroup: testrealm.Group, MemberGroup: testrealm.MemberGroup}, testrealm.New(t).Verifier(), newStore(t))
	if err == nil || !strings.Contains(err.Error(), "emergency brake") {
		t.Fatalf("a handler without a brake: %v", err)
	}
}
