package admin

// RT-6.61 (the reviewer's third point): the owner's view of a home's groups reads each counting
// group's people under one overall deadline, well below the console's 10 s, so a slow realm never
// turns a saved change into a failed one.

import (
	"context"
	"net/http"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// slowPeople is a realm that answers each group's people after a second, or at its context's end.
type slowPeople struct{}

func (slowPeople) GroupMembers(ctx context.Context, _ string) ([]string, error) {
	select {
	case <-time.After(time.Second):
		return []string{"sub-carol"}, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// slowGroupsEnv: carol owns teamhome, the operator allows every group below /teams, and the realm
// takes a second for each group.
func slowGroupsEnv(t *testing.T) *homesEnv {
	t.Helper()
	e := groupsEnv(t, slowPeople{})
	a, err := homegroups.Parse(nil, "/teams")
	noErr(t, err)
	e.store.UseHomeGroups(a, slowPeople{})
	return e
}

// unreadRows counts the rows whose people were not read.
func unreadRows(v groupsView) int {
	n := 0
	for _, g := range v.Groups {
		if g.MembersUnread {
			n++
		}
	}
	return n
}

// timedGroups is one call of a groups route and how long its answer took.
func (e *homesEnv) timedGroups(t *testing.T, c groupsCall) (groupsView, string, time.Duration) {
	t.Helper()
	start := time.Now()
	v, tag := e.groups(t, c)
	return v, tag, time.Since(start)
}

func TestASlowRealmLetsTheGroupsChangeAnswerWithinItsDeadline(t *testing.T) {
	e := slowGroupsEnv(t)
	carol := e.console("carol", false)
	body := `{"add":["/teams/a","/teams/b","/teams/c","/teams/d","/teams/e"]}`
	v, tag, took := e.timedGroups(t, groupsCall{path: ownerGroups, tok: carol, body: body, code: http.StatusOK})
	t.Logf("the PATCH answered after %v", took)
	expect(t, took < groupViewDeadline+500*time.Millisecond, "the PATCH took %v", took)
	expect(t, tag != "" && len(v.Groups) == 5, "the change: %q %+v", tag, v)
	expect(t, unreadRows(v) > 0, "no row said unread after %v: %+v", took, v)
	_, _, took = e.timedGroups(t, groupsCall{path: ownerGroups, tok: carol, code: http.StatusOK})
	t.Logf("the GET answered after %v", took)
	expect(t, took < groupViewDeadline+500*time.Millisecond, "the GET took %v", took)
	g, _, _, err := e.store.HomeGroups(ctx(t), "teamhome")
	noErr(t, err)
	expect(t, len(g.Groups) == 5, "the write: %+v", g)
}

var _ directory.GroupReader = slowPeople{}
