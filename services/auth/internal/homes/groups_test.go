package homes

// RT-6.61 (ADR-043 point 7): the members answer carries the people of a home's groups among its
// members, and groups_unread when they could not be read; a bridge of an older release decodes it
// with the fields it knows and adds the members as before.

import (
	"context"
	"encoding/json"
	"log/slog"
	"slices"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// olderBridgeAnswer is the answer as services/bridge/internal/homes/login.go of 0.131.0 decodes it.
type olderBridgeAnswer struct {
	V       int      `json:"v"`
	OK      bool     `json:"ok"`
	Error   string   `json:"error"`
	Channel string   `json:"channel"`
	Owner   string   `json:"owner"`
	Members []string `json:"members"`
}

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

func membersAnswer(t *testing.T, got directory.HomeMembers) []byte {
	t.Helper()
	s := &Server{Dir: &fakeDir{members: got}, Log: slog.New(slog.DiscardHandler)}
	b, err := json.Marshal(s.members(context.Background(), "dev", nil))
	must(t, err)
	return b
}

// olderReads decodes the answer as the older bridge does.
func olderReads(t *testing.T, b []byte) olderBridgeAnswer {
	t.Helper()
	var old olderBridgeAnswer
	must(t, json.Unmarshal(b, &old))
	return old
}

func TestAnOlderBridgeReadsTheAnswerWithGroupPeopleAsBefore(t *testing.T) {
	b := membersAnswer(t, directory.HomeMembers{Owner: "ann", Members: []string{"ann", "bob", "grp1"}})
	old := olderReads(t, b)
	want(t, old.V == 1, "%s: v %d", b, old.V)
	want(t, old.Channel == "dev", "%s: channel %q", b, old.Channel)
	want(t, old.Owner == "ann", "%s: owner %q", b, old.Owner)
	want(t, slices.Equal(old.Members, []string{"ann", "bob", "grp1"}), "%s: members %v", b, old.Members)
	want(t, string(b) == `{"v":1,"channel":"dev","owner":"ann","members":["ann","bob","grp1"]}`,
		"a read of all groups adds no field: %s", b)
}

func TestAnUnreadGroupAnswerStaysReadableForAnOlderBridge(t *testing.T) {
	b := membersAnswer(t, directory.HomeMembers{Owner: "ann", Members: []string{"ann", "bob"}, GroupsUnread: true})
	var cur Members
	must(t, json.Unmarshal(b, &cur))
	want(t, cur.GroupsUnread, "unread not said: %s", b)
	want(t, slices.Equal(cur.Members, []string{"ann", "bob"}), "unread: %s", b)
	old := olderReads(t, b)
	want(t, old.Error == "", "an older bridge reads an unread answer as an error: %s", b)
	want(t, slices.Equal(old.Members, []string{"ann", "bob"}), "an older bridge reads an unread answer without its direct members: %s", b)
}
