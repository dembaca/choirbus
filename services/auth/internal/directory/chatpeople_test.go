package directory

import (
	"context"
	"encoding/json"
	"errors"
	"reflect"
	"testing"
)

// #1429, ADR-043 point 10: the people in the channel who are not of the home are kept with the
// identity of each, once, malformed anchors dropped, bounded; a change of them or of whether
// they were compared is a new write.
func TestSetChatPeopleKeepsThePeopleNotOfTheHome(t *testing.T) {
	s, c := boundHome(t)
	if err := s.SetChatPeople(c, "bound", ChatReport{NotOfHome: make([]string, MaxChatNotOfHome+1)}, 1); !errors.Is(err, ErrBadChatPeople) {
		t.Fatalf("over the bound: %v", err)
	}
	rep := ChatReport{Added: 1, NotOfHome: []string{"sub-ann", "NOT AN ANCHOR!", "sub-ann", "stranger"}, MembersRead: true}
	if err := s.SetChatPeople(c, "bound", rep, 100); err != nil {
		t.Fatal(err)
	}
	got, _, _ := s.ChatPeople(c, "bound")
	want := []ChatOther{{Anchor: "sub-ann", Sub: "sub-ann"}, {Anchor: "stranger"}}
	if !got.MembersRead || !reflect.DeepEqual(got.NotOfHome, want) {
		t.Fatalf("kept %+v", got)
	}
	rep.MembersRead = false
	if err := s.SetChatPeople(c, "bound", rep, 200); err != nil {
		t.Fatal(err)
	}
	if again, _, _ := s.ChatPeople(c, "bound"); again.At != 200 || again.MembersRead {
		t.Fatalf("a change of members_read was not written: %+v", again)
	}
}

// boundHome is a store with ann's home "bound", bound to mattermost.
func boundHome(t *testing.T) (*Store, context.Context) {
	t.Helper()
	s, _ := open(t)
	c := ctx(t)
	if _, err := s.Login(c, "sub-ann", "ann", ""); err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutChannel(c, Channel{Name: "bound", Owner: "sub-ann", Members: []string{"sub-ann"},
		Bindings: map[string]string{"mattermost": "bound"}}, 0); err != nil {
		t.Fatal(err)
	}
	return s, c
}

// #1429: a record written before the people not of the home reads as not compared, and a login
// service of an older release, whose record has no such fields, reads a new one.
func TestChatPeopleRecordReadsBothWays(t *testing.T) {
	var fromOld ChatPeople
	if err := json.Unmarshal([]byte(`{"name":"h","at":1,"added":2,"gaps":[]}`), &fromOld); err != nil {
		t.Fatal(err)
	}
	if want := (ChatPeople{Name: "h", At: 1, Added: 2, Gaps: []ChatGap{}}); !reflect.DeepEqual(fromOld, want) {
		t.Fatalf("an old record: %+v", fromOld)
	}
	type olderChatPeople struct { // ChatPeople before #1429
		Name  string    `json:"name"`
		At    int64     `json:"at"`
		Added int       `json:"added"`
		Gaps  []ChatGap `json:"gaps"`
	}
	data, _ := json.Marshal(ChatPeople{Name: "h", At: 1, Added: 2, Gaps: []ChatGap{},
		NotOfHome: []ChatOther{{Anchor: "x", Sub: "sub-x"}}, Unbound: 5, MembersRead: true})
	var old olderChatPeople
	if err := json.Unmarshal(data, &old); err != nil {
		t.Fatal(err)
	}
	if want := (olderChatPeople{Name: "h", At: 1, Added: 2, Gaps: []ChatGap{}}); !reflect.DeepEqual(old, want) {
		t.Fatalf("an older reader: %+v", old)
	}
}

// #1429: the count of accounts in the channel bound to no person is kept, a negative one is
// refused, and a change of it alone is a new write.
func TestSetChatPeopleKeepsTheUnboundCount(t *testing.T) {
	s, c := boundHome(t)
	if err := s.SetChatPeople(c, "bound", ChatReport{Unbound: -1, MembersRead: true}, 1); !errors.Is(err, ErrBadChatPeople) {
		t.Fatalf("a negative count: %v", err)
	}
	var ats []int64
	for at, n := range []int{3, 3, 4} {
		if err := s.SetChatPeople(c, "bound", ChatReport{Unbound: n, MembersRead: true}, int64(100+at)); err != nil {
			t.Fatal(err)
		}
		got, _, _ := s.ChatPeople(c, "bound")
		ats = append(ats, got.At, int64(got.Unbound))
	}
	if want := []int64{100, 3, 100, 3, 102, 4}; !reflect.DeepEqual(ats, want) {
		t.Fatalf("(at, unbound) %v, want %v", ats, want)
	}
}
