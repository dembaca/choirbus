package dircli

// RT-6.61: `authd dir group` checks its words and says whether each group counts and why not.

import (
	"strings"
	"testing"
)

// want fails the test with the message when ok is false.
func want(t *testing.T, ok bool, format string, args ...any) {
	t.Helper()
	if !ok {
		t.Errorf(format, args...)
	}
}

func TestGroupWantsItsWords(t *testing.T) {
	for _, pos := range [][]string{{"group"}, {"group", "set", "h"}, {"group", "ls"}, {"group", "add", "h"},
		{"group", "rm", "h", "/a", "/b"}} {
		want(t, checkGroup(pos) != nil, "%q accepted", pos)
	}
	for _, pos := range [][]string{{"group", "ls", "h"}, {"group", "add", "h", "/Team Blue"}, {"group", "rm", "h", "/a"}} {
		err := checkGroup(pos)
		want(t, err == nil, "%q: %v", pos, err)
	}
}

// wantWords checks that the row's words hold the text.
func wantWords(t *testing.T, g groupRow, text string) {
	t.Helper()
	got := groupWords(g)
	want(t, strings.Contains(got, text), "%+v: %q, want %q", g, got, text)
}

func TestAGroupSaysWhyItDoesNotCount(t *testing.T) {
	wantWords(t, groupRow{Counts: true, Allowed: true, By: "sub-a", Members: []string{"ann"}}, "counts; set by sub-a; members: ann")
	wantWords(t, groupRow{Allowed: false, By: "sub-a"}, "no longer allowed")
	wantWords(t, groupRow{Allowed: true, PreviousOwner: true, By: "sub-a"}, "set by a previous owner")
	wantWords(t, groupRow{Allowed: true, By: "sub-a"}, "not open")
	wantWords(t, groupRow{Counts: true, Allowed: true, By: "sub-a", MembersUnread: true}, "members unread")
	got := allowedText(groupsView{})
	want(t, strings.Contains(got, "CB_AUTH_HOME_GROUPS_FILE"), "no allowed groups: %q", got)
}
