package dircli

// RT-6.61: `authd dir group` checks its words and says whether each group counts and why not.

import (
	"strings"
	"testing"
)

func TestGroupWantsItsWords(t *testing.T) {
	for _, pos := range [][]string{{"group"}, {"group", "set", "h"}, {"group", "ls"}, {"group", "add", "h"},
		{"group", "rm", "h", "/a", "/b"}} {
		if checkGroup(pos) == nil {
			t.Errorf("%q accepted", pos)
		}
	}
	for _, pos := range [][]string{{"group", "ls", "h"}, {"group", "add", "h", "/Team Blue"}, {"group", "rm", "h", "/a"}} {
		if err := checkGroup(pos); err != nil {
			t.Errorf("%q: %v", pos, err)
		}
	}
}

func TestAGroupSaysWhyItDoesNotCount(t *testing.T) {
	for g, want := range map[*groupRow]string{
		{Counts: true, Allowed: true, By: "sub-a", Members: []string{"ann"}}: "counts; set by sub-a; members: ann",
		{Allowed: false, By: "sub-a"}:                                        "no longer allowed",
		{Allowed: true, PreviousOwner: true, By: "sub-a"}:                    "set by a previous owner",
		{Allowed: true, By: "sub-a"}:                                         "not open",
		{Counts: true, Allowed: true, By: "sub-a", MembersUnread: true}:      "members unread",
	} {
		if got := groupWords(*g); !strings.Contains(got, want) {
			t.Errorf("%+v: %q, want %q", *g, got, want)
		}
	}
	if got := allowedText(groupsView{}); !strings.Contains(got, "CB_AUTH_HOME_GROUPS_FILE") {
		t.Errorf("no allowed groups: %q", got)
	}
}
