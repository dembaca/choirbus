package realm

// RT-6.61 (ADR-043 point 7): a home group's direct members through the view-users right, the
// group found by its path with each segment percent-encoded.

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// want fails the test with the message when ok is false.
func want(t *testing.T, ok bool, format string, args ...any) {
	t.Helper()
	if !ok {
		t.Errorf(format, args...)
	}
}

// must stops the test at an unexpected error.
func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// membersQuery is whether the request asks for the bound's one more and the brief form.
func membersQuery(r *http.Request) bool {
	q := r.URL.Query()
	return q.Get("max") == "1001" && q.Get("briefRepresentation") == "true"
}

// groupsHandler answers the realm's token, two groups by path and the members of the first.
func groupsHandler(members string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.EscapedPath() {
		case "/realms/bus/protocol/openid-connect/token":
			tok, _ := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.RegisteredClaims{Subject: "svc"}).SignedString([]byte("k"))
			_, _ = w.Write([]byte(`{"access_token":"` + tok + `","expires_in":300}`))
		case "/admin/realms/bus/group-by-path/teams/Team%20Blue":
			_, _ = w.Write([]byte(`{"id":"g1","path":"/teams/Team Blue"}`))
		case "/admin/realms/bus/group-by-path/other":
			_, _ = w.Write([]byte(`{"id":"g2","path":"/elsewhere"}`))
		case "/admin/realms/bus/groups/g1/members":
			if !membersQuery(r) {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			_, _ = w.Write([]byte(members))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}
}

func groupsFake(t *testing.T, members string) *Client {
	t.Helper()
	srv := httptest.NewServer(groupsHandler(members))
	t.Cleanup(srv.Close)
	c, err := New(Config{Issuer: srv.URL + "/realms/bus", ClientID: "cl", Secret: secretValue})
	must(t, err)
	return c
}

// membersOf is the group's members and the error of reading them.
func membersOf(c *Client, path string) ([]string, error) {
	return c.GroupMembers(context.Background(), path)
}

func TestAGroupsDirectMembersAreReadByItsPath(t *testing.T) {
	c := groupsFake(t, `[{"id":"u1","username":"a"},{"id":"u2"}]`)
	got, err := membersOf(c, "/teams/Team Blue")
	must(t, err)
	want(t, slices.Equal(got, []string{"u1", "u2"}), "members %v", got)
	for path, target := range map[string]error{"/none": homegroups.ErrNoGroup, "/other": homegroups.ErrNoGroup, "/a  b": homegroups.ErrPath} {
		_, err := membersOf(c, path)
		want(t, errors.Is(err, target), "%s: %v", path, err)
	}
}

func TestAGroupOverTheBoundOrAnUnreadableAnswerIsRefused(t *testing.T) {
	big := "[" + strings.TrimSuffix(strings.Repeat(`{"id":"u"},`, homegroups.MaxGroupMembers+1), ",") + "]"
	_, err := membersOf(groupsFake(t, big), "/teams/Team Blue")
	want(t, errors.Is(err, homegroups.ErrTooMany), "a group over the bound: %v", err)
	_, err = membersOf(groupsFake(t, `{"no":"list"}`), "/teams/Team Blue")
	want(t, err != nil, "an unreadable answer read")
}
