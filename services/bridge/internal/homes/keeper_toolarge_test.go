package homes

// #1432 (RT-6.61 step 7): an answer naming groups too large adds everyone in it, compares no
// channel, and is asked again soon only when a group was also unread for another reason: a retry
// cannot make a group smaller. A login service before 0.132.0 sends no too_large: as before.

import (
	"context"
	"reflect"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

func TestPeopleReadsTheGroupsTooLarge(t *testing.T) {
	l, nc := loginRig(t)
	reply := ""
	if _, err := nc.Subscribe("bridge.members.mattermost.web-app", func(m *nats.Msg) { _ = m.Respond([]byte(reply)) }); err != nil {
		t.Fatal(err)
	}
	_ = nc.Flush()
	for _, c := range []struct {
		reply string
		want  PeopleAnswer
	}{
		{`{"v":1,"channel":"web-app","owner":"a1","members":["a2"],"groups_unread":true,"too_large":["/big"]}`,
			PeopleAnswer{Anchors: []string{"a1", "a2"}, GroupsUnread: true, TooLarge: []string{"/big"}}},
		{`{"v":1,"channel":"web-app","owner":"a1","members":["a2"],"groups_unread":true,"too_large":["/big"],"groups_unread_other":true}`,
			PeopleAnswer{Anchors: []string{"a1", "a2"}, GroupsUnread: true, TooLarge: []string{"/big"}, UnreadOther: true}},
		{`{"v":1,"channel":"web-app","owner":"a1","members":["a2"],"groups_unread":true}`, // an older login service
			PeopleAnswer{Anchors: []string{"a1", "a2"}, GroupsUnread: true}},
	} {
		reply = c.reply
		got, err := l.People(context.Background(), "web-app")
		if err != nil || !reflect.DeepEqual(got, c.want) {
			t.Fatalf("%s: got %+v %v", c.reply, got, err)
		}
	}
}

func TestKeeperComparesNoChannelWithAGroupTooLarge(t *testing.T) {
	for name, a := range map[string]PeopleAnswer{
		"too large, as the login service sends it": {Anchors: []string{"a1"}, GroupsUnread: true, TooLarge: []string{"/big"}},
		"too large without groups_unread":          {Anchors: []string{"a1"}, TooLarge: []string{"/big"}},
	} {
		t.Run(name, func(t *testing.T) {
			f := newFakes()
			f.own("z9", "u9")
			f.members = []MemberFacts{oidc("u9")}
			k := f.keeper(caught(bound("a", Active, "")), nil)
			rep, err := k.reportOf(t, a)
			if err != nil {
				t.Fatal(err)
			}
			got := compared{read: rep.MembersRead, notOfHome: rep.NotOfHome, asks: f.membersAsk, unbound: rep.Unbound}
			if !reflect.DeepEqual(got, compared{}) {
				t.Fatalf("compared: %+v", got)
			}
		})
	}
}

// askedAfterARetry is how often home "a" was asked once a pass after UnreadRetryEvery followed
// the first answer a.
func askedAfterARetry(t *testing.T, a PeopleAnswer) int {
	t.Helper()
	f := newFakes()
	f.own("a1", "u1")
	f.answers = []PeopleAnswer{a}
	f.people = []string{"a1"}
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	k, _ := provisioned(t, f, nil, at(t0, 0))
	k.Now = at(t0, UnreadRetryEvery)
	k.Once(context.Background())
	return f.asked
}

func TestKeeperDoesNotRetryOnlyForAGroupTooLarge(t *testing.T) {
	for _, tc := range []struct {
		name   string
		answer PeopleAnswer
		asked  int
	}{
		{"too large only", PeopleAnswer{Anchors: []string{"a1"}, GroupsUnread: true, TooLarge: []string{"/big"}}, 1},
		{"too large and unread", PeopleAnswer{Anchors: []string{"a1"}, GroupsUnread: true, TooLarge: []string{"/big"}, UnreadOther: true}, 2},
		{"an older login service's unread", PeopleAnswer{Anchors: []string{"a1"}, GroupsUnread: true}, 2},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := askedAfterARetry(t, tc.answer); got != tc.asked {
				t.Fatalf("asked %d times, want %d", got, tc.asked)
			}
		})
	}
}
