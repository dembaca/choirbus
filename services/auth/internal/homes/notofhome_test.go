package homes

import (
	"context"
	"log/slog"
	"reflect"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// #1429, RT-6.61 step 7: the people in a home's channel who are not of the home ride the chat id
// request beside the gaps, and a bridge of an older release, which sends neither field, reports
// them as not compared, never as "none".
func TestChatIDTakesThePeopleNotOfTheHome(t *testing.T) {
	for _, tc := range []struct {
		name, body string
		want       directory.ChatReport
	}{
		{"new bridge", `{"v":1,"id":"abcdefghijklmnopqrstuvwxyz","people":{"added":1,"missing":[],` +
			`"not_of_home":["carol"],"unbound":2,"members_read":true}}`,
			directory.ChatReport{Added: 1, Gaps: []directory.ChatGap{}, NotOfHome: []string{"carol"}, Unbound: 2, MembersRead: true}},
		{"older bridge", `{"v":1,"id":"abcdefghijklmnopqrstuvwxyz","people":{"added":1,"missing":[]}}`,
			directory.ChatReport{Added: 1, Gaps: []directory.ChatGap{}}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := &fakeDir{}
			s := &Server{Dir: dir, Log: slog.New(slog.DiscardHandler)}
			if a, ok := s.chatID(context.Background(), "dev", []byte(tc.body)).(Answer); !ok || !a.OK {
				t.Fatalf("answer %+v", a)
			}
			if len(dir.reports) != 1 || !reflect.DeepEqual(dir.reports[0], tc.want) {
				t.Fatalf("reports %+v", dir.reports)
			}
		})
	}
}
