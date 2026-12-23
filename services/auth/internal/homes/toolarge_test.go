package homes

// #1432 (RT-6.61 step 7): an answer naming a group too large keeps groups_unread, so a bridge that
// knows no too_large never takes it for a full read of the home's people; groups_unread_other rides
// only beside too_large.

import (
	"encoding/json"
	"slices"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// bridge1431Answer is the answer as a bridge with #1431 but before #1432 decodes it: it knows
// groups_unread, not too_large.
type bridge1431Answer struct {
	Members      []string `json:"members"`
	GroupsUnread bool     `json:"groups_unread"`
}

func TestAnAnswerWithAGroupTooLargeKeepsGroupsUnread(t *testing.T) {
	for _, tc := range []struct {
		name string
		in   directory.HomeMembers
		want string
	}{
		{"too large only", directory.HomeMembers{Owner: "ann", Members: []string{"ann", "grp1"}, TooLarge: []string{"/teams/all-staff"}},
			`{"v":1,"channel":"dev","owner":"ann","members":["ann","grp1"],"groups_unread":true,"too_large":["/teams/all-staff"]}`},
		{"too large and unread", directory.HomeMembers{Owner: "ann", Members: []string{"ann"}, GroupsUnread: true, TooLarge: []string{"/x"}},
			`{"v":1,"channel":"dev","owner":"ann","members":["ann"],"groups_unread":true,"too_large":["/x"],"groups_unread_other":true}`},
		{"unread only, as before", directory.HomeMembers{Owner: "ann", Members: []string{"ann"}, GroupsUnread: true},
			`{"v":1,"channel":"dev","owner":"ann","members":["ann"],"groups_unread":true}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			b := membersAnswer(t, tc.in)
			want(t, string(b) == tc.want, "answer %s, want %s", b, tc.want)
			var older bridge1431Answer
			must(t, json.Unmarshal(b, &older))
			want(t, older.GroupsUnread, "a bridge before #1432 reads a full read: %s", b)
			want(t, slices.Equal(older.Members, tc.in.Members), "a bridge before #1432 reads members %v", older.Members)
			want(t, slices.Equal(olderReads(t, b).Members, tc.in.Members), "a bridge of 0.131.0 reads other members: %s", b)
		})
	}
}
