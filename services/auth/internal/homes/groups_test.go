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

func membersAnswer(t *testing.T, got directory.HomeMembers) []byte {
	t.Helper()
	s := &Server{Dir: &fakeDir{members: got}, Log: slog.New(slog.DiscardHandler)}
	b, err := json.Marshal(s.members(context.Background(), "dev", nil))
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestAnOlderBridgeReadsTheAnswerWithGroupPeopleAsBefore(t *testing.T) {
	b := membersAnswer(t, directory.HomeMembers{Owner: "ann", Members: []string{"ann", "bob", "grp1"}})
	var old olderBridgeAnswer
	if err := json.Unmarshal(b, &old); err != nil || old.V != 1 || old.Channel != "dev" || old.Owner != "ann" ||
		!slices.Equal(old.Members, []string{"ann", "bob", "grp1"}) {
		t.Fatalf("%s: %+v %v", b, old, err)
	}
	if string(b) != `{"v":1,"channel":"dev","owner":"ann","members":["ann","bob","grp1"]}` {
		t.Fatalf("a read of all groups adds no field: %s", b)
	}
	b = membersAnswer(t, directory.HomeMembers{Owner: "ann", Members: []string{"ann", "bob"}, GroupsUnread: true})
	var cur Members
	if err := json.Unmarshal(b, &cur); err != nil || !cur.GroupsUnread || !slices.Equal(cur.Members, []string{"ann", "bob"}) {
		t.Fatalf("unread: %s", b)
	}
	old = olderBridgeAnswer{}
	if err := json.Unmarshal(b, &old); err != nil || old.Error != "" || !slices.Equal(old.Members, []string{"ann", "bob"}) {
		t.Fatalf("an older bridge reads an unread answer as an error or without its direct members: %s", b)
	}
}
