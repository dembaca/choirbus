package admin

// #1432 (RT-6.61 step 3): the owner's view says of a counting group past its bound that it is too
// large, beside members_unread for a console that knows no too_large; a group unread for another
// reason is not too large.

import (
	"context"
	"fmt"
	"net/http"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// tooLargePeople is a realm whose every group is past its bound.
type tooLargePeople struct{}

func (tooLargePeople) GroupMembers(_ context.Context, path string) ([]string, error) {
	return nil, fmt.Errorf("group %q: %w", path, homegroups.ErrGroupTooLarge)
}

// addedRow is the owner's view row of /teams/alpha, added by an administrator, read through people.
func addedRow(t *testing.T, e *homesEnv) groupRow {
	t.Helper()
	v, _ := e.groups(t, groupsCall{path: adminGroups, tok: e.admin, body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	return onlyRow(t, v, "the administrator's add")
}

func TestTheOwnersViewSaysAGroupIsTooLarge(t *testing.T) {
	r := addedRow(t, groupsEnv(t, tooLargePeople{}))
	expect(t, r.TooLarge && r.MembersUnread && r.Members == nil, "a group too large: %+v", r)
	r = addedRow(t, groupsEnv(t, peopleOf{}))
	expect(t, !r.TooLarge && r.MembersUnread, "a realm down: %+v", r)
}
