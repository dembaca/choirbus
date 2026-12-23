package realm

// RT-6.61 step 7 through the real realm client and the real directory: the bridge's answer for a
// home with a counting group, against a Keycloak that hangs or is slow.

import (
	"context"
	"net/http"
	"net/http/httptest"
	"slices"
	"strconv"
	"sync"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// openStore is a directory on a NATS server of its own, on 127.0.0.1 only.
func openStore(t *testing.T) *directory.Store {
	t.Helper()
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true})
	must(t, err)
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	must(t, err)
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	must(t, err)
	s, err := directory.Open(context.Background(), js, "", false)
	must(t, err)
	return s
}

// groupHome is a directory with the home teamhome of sub-owner, bound to Mattermost, with the
// direct member sub-direct and the counting group /teams/alpha, its people read through c.
func groupHome(t *testing.T, c *Client) *directory.Store {
	t.Helper()
	s := openStore(t)
	ctx := context.Background()
	a, err := homegroups.Parse([]byte("/teams/alpha\n"), "")
	must(t, err)
	s.UseHomeGroups(a, homegroups.NewExpander(c, "/bus-members"))
	_, err = s.PutChannel(ctx, directory.Channel{Name: "teamhome", Owner: "sub-owner",
		Members: []string{"sub-owner", "sub-direct"}, Bindings: map[string]string{"mattermost": "teamhome"}}, 0)
	must(t, err)
	_, err = s.PutHomeGroups(ctx, directory.HomeGroups{Name: "teamhome", Groups: []directory.HomeGroup{
		{Path: "/teams/alpha", Owner: "sub-owner", By: "sub-owner", At: time.Now().UTC()}}}, 0)
	must(t, err)
	for _, sub := range []string{"sub-owner", "sub-direct", "sub-g"} {
		_, err := s.Login(ctx, sub, sub+".k", sub+".k")
		must(t, err)
	}
	return s
}

// fakeRealm serves h on 127.0.0.1; stop ends every hanging answer before the server closes.
func fakeRealm(t *testing.T, h func(stop <-chan struct{}) http.HandlerFunc) *Client {
	t.Helper()
	stop := make(chan struct{})
	srv := httptest.NewServer(h(stop))
	t.Cleanup(srv.Close)
	t.Cleanup(func() { close(stop) })
	c, err := New(Config{Issuer: srv.URL + "/realms/bus", ClientID: "cl", Secret: secretValue})
	must(t, err)
	return c
}

// hanging is a Keycloak whose token endpoint never answers.
func hanging(stop <-chan struct{}) http.HandlerFunc {
	return func(http.ResponseWriter, *http.Request) { <-stop }
}

// answer is one members request of the bridge: what it got and how long it took.
type answer struct {
	got  directory.HomeMembers
	err  error
	took time.Duration
}

// askMembers is the bridge's members request under its own 5 s.
func askMembers(s *directory.Store) answer {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	start := time.Now()
	got, err := s.MembersOf(ctx, "teamhome", "mattermost")
	return answer{got: got, err: err, took: time.Since(start)}
}

// askAtOnce sends n members requests at the same time.
func askAtOnce(s *directory.Store, n int) []answer {
	out := make([]answer, n)
	var wg sync.WaitGroup
	for i := range out {
		wg.Go(func() { out[i] = askMembers(s) })
	}
	wg.Wait()
	return out
}

// RT-6.61 step 7 (the reviewer's first point): a hanging Keycloak costs each members request only
// its own group read deadline, also while another read with a longer one (the orphan check's
// 5 s) waits for the same token.
func TestAHangingKeycloakHoldsUpNoConcurrentMembersRequest(t *testing.T) {
	c := fakeRealm(t, hanging)
	s := groupHome(t, c)
	go func() { _, _ = c.Exists(context.Background(), "sub-other") }()
	time.Sleep(50 * time.Millisecond)
	for i, a := range askAtOnce(s, 3) {
		must(t, a.err)
		t.Logf("request %d answered after %v", i, a.took)
		want(t, a.took < 2500*time.Millisecond, "request %d took %v", i, a.took)
		want(t, a.got.GroupsUnread, "request %d: groups not said unread", i)
		want(t, slices.Equal(a.got.Members, []string{"sub-owner.k", "sub-direct.k"}), "request %d: %v", i, a.got.Members)
	}
}

// slowRealm is a Keycloak whose member group /bus-members has n members, sub-g first, and answers
// each page of its members after 60 ms; /teams/alpha has sub-g alone.
func slowRealm(n int) func(stop <-chan struct{}) http.HandlerFunc {
	return func(stop <-chan struct{}) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			switch r.URL.EscapedPath() {
			case "/realms/bus/protocol/openid-connect/token":
				tok, _ := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.RegisteredClaims{Subject: "svc"}).SignedString([]byte("k"))
				_, _ = w.Write([]byte(`{"access_token":"` + tok + `","expires_in":300}`))
			case "/admin/realms/bus/group-by-path/teams/alpha":
				_, _ = w.Write([]byte(`{"id":"ga","path":"/teams/alpha"}`))
			case "/admin/realms/bus/group-by-path/bus-members":
				_, _ = w.Write([]byte(`{"id":"gm","path":"/bus-members"}`))
			case "/admin/realms/bus/groups/ga/members":
				_, _ = w.Write([]byte(`[{"id":"sub-g"}]`))
			case "/admin/realms/bus/groups/gm/members":
				slowPage(w, r, n, stop)
			default:
				w.WriteHeader(http.StatusNotFound)
			}
		}
	}
}

// slowPage answers one page of n members after 60 ms.
func slowPage(w http.ResponseWriter, r *http.Request, n int, stop <-chan struct{}) {
	select {
	case <-time.After(60 * time.Millisecond):
	case <-stop:
		return
	}
	first, _ := strconv.Atoi(r.URL.Query().Get("first"))
	size, _ := strconv.Atoi(r.URL.Query().Get("max"))
	b := []byte("[")
	for i := first; i < min(first+size, n); i++ {
		if i > first {
			b = append(b, ',')
		}
		b = append(b, `{"id":"`+memberID(i)+`"}`...)
	}
	_, _ = w.Write(append(b, ']'))
}

func memberID(i int) string {
	if i == 0 {
		return "sub-g"
	}
	return "u" + strconv.Itoa(i)
}

// RT-6.61 step 7 (the reviewer's second point): a member group of 20000 takes 40 pages, 2.4 s at
// 60 ms a page, longer than one members request may wait. The first request says groups_unread;
// the read goes on without it and fills the cache, so a later request has the group's people.
func TestALargeMemberGroupIsReadOnAndALaterRequestHasThePeople(t *testing.T) {
	s := groupHome(t, fakeRealm(t, slowRealm(20000)))
	first := askMembers(s)
	must(t, first.err)
	want(t, first.got.GroupsUnread, "the first request: %+v after %v", first.got, first.took)
	deadline := time.Now().Add(10 * time.Second)
	later := askMembers(s)
	for later.got.GroupsUnread && time.Now().Before(deadline) {
		time.Sleep(200 * time.Millisecond)
		later = askMembers(s)
	}
	must(t, later.err)
	t.Logf("the first request answered after %v; the people came %v after the start", first.took, time.Since(deadline.Add(-10*time.Second)))
	want(t, !later.got.GroupsUnread, "no request had the people within 10 s")
	want(t, slices.Contains(later.got.Members, "sub-g.k"), "a later request: %v", later.got.Members)
}
