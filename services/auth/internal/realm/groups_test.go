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

func groupsFake(t *testing.T, members string) *Client {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch p := r.URL.EscapedPath(); {
		case p == "/realms/bus/protocol/openid-connect/token":
			tok, _ := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.RegisteredClaims{Subject: "svc"}).SignedString([]byte("k"))
			_, _ = w.Write([]byte(`{"access_token":"` + tok + `","expires_in":300}`))
		case p == "/admin/realms/bus/group-by-path/teams/Team%20Blue":
			_, _ = w.Write([]byte(`{"id":"g1","path":"/teams/Team Blue"}`))
		case p == "/admin/realms/bus/group-by-path/other":
			_, _ = w.Write([]byte(`{"id":"g2","path":"/elsewhere"}`))
		case p == "/admin/realms/bus/groups/g1/members" && r.URL.Query().Get("max") == "1001" && r.URL.Query().Get("briefRepresentation") == "true":
			_, _ = w.Write([]byte(members))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	t.Cleanup(srv.Close)
	c, err := New(Config{Issuer: srv.URL + "/realms/bus", ClientID: "cl", Secret: secretValue})
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func TestAGroupsDirectMembersAreReadByItsPath(t *testing.T) {
	c := groupsFake(t, `[{"id":"u1","username":"a"},{"id":"u2"}]`)
	got, err := c.GroupMembers(context.Background(), "/teams/Team Blue")
	if err != nil || !slices.Equal(got, []string{"u1", "u2"}) {
		t.Fatalf("%v %v", got, err)
	}
	for path, want := range map[string]error{"/none": homegroups.ErrNoGroup, "/other": homegroups.ErrNoGroup, "/a  b": homegroups.ErrPath} {
		if _, err := c.GroupMembers(context.Background(), path); !errors.Is(err, want) {
			t.Errorf("%s: %v", path, err)
		}
	}
	big := "[" + strings.TrimSuffix(strings.Repeat(`{"id":"u"},`, homegroups.MaxGroupMembers+1), ",") + "]"
	if _, err := groupsFake(t, big).GroupMembers(context.Background(), "/teams/Team Blue"); !errors.Is(err, homegroups.ErrTooMany) {
		t.Fatalf("a group over the bound: %v", err)
	}
	if _, err := groupsFake(t, `{"no":"list"}`).GroupMembers(context.Background(), "/teams/Team Blue"); err == nil {
		t.Fatal("an unreadable answer read")
	}
}
