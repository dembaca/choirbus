package realm

// RT-6.61 (ADR-043 point 7): a home group's direct members through the view-users right, the
// group found by its path with each segment percent-encoded.

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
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

// membersQuery is whether the request asks for a page of 500 in the brief form.
func membersQuery(r *http.Request) bool {
	q := r.URL.Query()
	return q.Get("max") == "500" && q.Get("briefRepresentation") == "true"
}

// pageOf is the page of members the query asks for (first, max), or the answer as it is when it
// is no list.
func pageOf(all []json.RawMessage, raw string, q url.Values) []byte {
	if all == nil {
		return []byte(raw)
	}
	first, _ := strconv.Atoi(q.Get("first"))
	n, _ := strconv.Atoi(q.Get("max"))
	end := min(first+n, len(all))
	b, _ := json.Marshal(all[min(first, end):end])
	return b
}

// groupsHandler answers the realm's token, two groups by path and the members of the first, page
// by page, counting the pages.
func groupsHandler(members string, pages *atomic.Int32) http.HandlerFunc {
	var all []json.RawMessage
	_ = json.Unmarshal([]byte(members), &all)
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
			pages.Add(1)
			_, _ = w.Write(pageOf(all, members, r.URL.Query()))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}
}

func groupsFake(t *testing.T, members string) *Client {
	t.Helper()
	c, _ := countingFake(t, members)
	return c
}

// countingFake is groupsFake with the count of the members pages read.
func countingFake(t *testing.T, members string) (*Client, *atomic.Int32) {
	t.Helper()
	pages := &atomic.Int32{}
	srv := httptest.NewServer(groupsHandler(members, pages))
	t.Cleanup(srv.Close)
	c, err := New(Config{Issuer: srv.URL + "/realms/bus", ClientID: "cl", Secret: secretValue})
	must(t, err)
	return c, pages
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

// usersJSON is the members answer of n users.
func usersJSON(n int) string {
	return "[" + strings.TrimSuffix(strings.Repeat(`{"id":"u"},`, n), ",") + "]"
}

func TestAGroupOverTheBoundOrAnUnreadableAnswerIsRefused(t *testing.T) {
	_, err := membersOf(groupsFake(t, usersJSON(homegroups.MaxGroupMembers+1)), "/teams/Team Blue")
	want(t, errors.Is(err, homegroups.ErrTooMany), "a group over the bound: %v", err)
	_, err = membersOf(groupsFake(t, `{"no":"list"}`), "/teams/Team Blue")
	want(t, err != nil, "an unreadable answer read")
}

// A disabled user is no group member: they cannot log in, and the bridge must not add them.
func TestADisabledUserIsNoGroupMember(t *testing.T) {
	c := groupsFake(t, `[{"id":"u1"},{"id":"u2","enabled":false},{"id":"u3","enabled":true}]`)
	got, err := membersOf(c, "/teams/Team Blue")
	must(t, err)
	want(t, slices.Equal(got, []string{"u1", "u3"}), "members %v", got)
}

// RT-6.61 step 7: the member group is read in pages of 500 up to its own bound, so 1500 members
// are read in full (four pages, the last one empty); a home's group of as many is refused.
func TestTheMemberGroupIsReadPageByPage(t *testing.T) {
	c, pages := countingFake(t, usersJSON(1500))
	got, err := c.MemberGroupMembers(context.Background(), "/teams/Team Blue")
	must(t, err)
	want(t, len(got) == 1500, "%d members", len(got))
	want(t, pages.Load() == 4, "%d pages", pages.Load())
	_, err = membersOf(c, "/teams/Team Blue")
	want(t, errors.Is(err, homegroups.ErrTooMany), "a home's group of 1500: %v", err)
}

func TestAMemberGroupPastItsBoundIsRefused(t *testing.T) {
	c := groupsFake(t, usersJSON(homegroups.MaxMemberGroup+1))
	_, err := c.MemberGroupMembers(context.Background(), "/teams/Team Blue")
	want(t, errors.Is(err, homegroups.ErrTooMany), "a member group past its bound: %v", err)
}
