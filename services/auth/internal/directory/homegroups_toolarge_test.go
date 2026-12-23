package directory

// #1432 (RT-6.61 step 7): a home's group past homegroups.MaxGroupMembers drops out alone and is
// named (TooLarge); the people of the home's other groups still reach the bridge. Any other failed
// read stays fail closed: no group people, GroupsUnread.

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// pathPeople is a GroupReader with a failure per path.
type pathPeople struct {
	people map[string][]string
	fail   map[string]error
}

func (r pathPeople) GroupMembers(_ context.Context, path string) ([]string, error) {
	if err := r.fail[path]; err != nil {
		return nil, err
	}
	return r.people[path], nil
}

// tooLarge is the Expander's error for a home's group past its bound.
func tooLarge(path string) error {
	return fmt.Errorf("group %q: %w", path, homegroups.ErrGroupTooLarge)
}

// membersWith is the bridge's answer for groupLab's home with the alpha person logged in, read
// through r.
func membersWith(t *testing.T, r GroupReader) HomeMembers {
	t.Helper()
	s := groupLab(t)
	loginAll(t, s, "sub-owner", "sub-direct", "sub-alpha")
	s.UseHomeGroups(s.AllowedGroups(), r)
	return homeMembers(t, s)
}

func TestAGroupPastItsBoundDropsOutAloneAndIsNamed(t *testing.T) {
	got := membersWith(t, pathPeople{people: map[string][]string{"/teams/alpha": {"sub-alpha"}},
		fail: map[string]error{"/Team Blue": tooLarge("/Team Blue")}})
	members := []string{"sub-owner.k", "sub-direct.k", "sub-alpha.k"}
	want(t, slices.Equal(got.Members, members), "members %v, want %v", got.Members, members)
	want(t, slices.Equal(got.TooLarge, []string{"/Team Blue"}), "too large %v", got.TooLarge)
	want(t, !got.GroupsUnread, "a group too large said unread")
}

func TestAGroupPastItsBoundBesideAnUnreadOneKeepsTheDirectMembers(t *testing.T) {
	got := membersWith(t, pathPeople{people: map[string][]string{},
		fail: map[string]error{"/Team Blue": tooLarge("/Team Blue"), "/teams/alpha": errors.New("realm slow")}})
	direct := []string{"sub-owner.k", "sub-direct.k"}
	want(t, slices.Equal(got.Members, direct), "members %v, want %v", got.Members, direct)
	want(t, slices.Equal(got.TooLarge, []string{"/Team Blue"}), "too large %v", got.TooLarge)
	want(t, got.GroupsUnread, "the unread group not said unread")
}

func TestEveryGroupPastItsBoundIsNamedSorted(t *testing.T) {
	got := membersWith(t, pathPeople{fail: map[string]error{"/teams/alpha": tooLarge("/teams/alpha"),
		"/Team Blue": tooLarge("/Team Blue")}})
	want(t, slices.Equal(got.TooLarge, []string{"/Team Blue", "/teams/alpha"}), "too large %v", got.TooLarge)
	want(t, !got.GroupsUnread, "groups too large said unread")
	want(t, slices.Equal(got.Members, []string{"sub-owner.k", "sub-direct.k"}), "members %v", got.Members)
}
