package mattermost

import (
	"context"
	"fmt"
	"net/http"
	"reflect"
	"strconv"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
)

// membersServer answers the paged user list of channel c1 with n members, u0..u<n-1>, every
// third a bot, the others OpenID accounts with their id as auth data.
func membersServer(t *testing.T, n int) (*Adapter, *homesRig) {
	return homesServer(t, func(w http.ResponseWriter, r *http.Request, _ map[string]string) {
		q := r.URL.Query()
		if r.URL.Path+" "+q.Get("in_channel")+" "+r.Header.Get("Authorization") != "/api/v4/users c1 Bearer "+adminToken {
			http.Error(w, `{"id":"api.context.permissions.app_error"}`, http.StatusForbidden)
			return
		}
		page, _ := strconv.Atoi(q.Get("page"))
		per, _ := strconv.Atoi(q.Get("per_page"))
		var parts []string
		for i := page * per; i < min(n, (page+1)*per); i++ {
			parts = append(parts, fmt.Sprintf(`{"id":"u%d","auth_service":"openid","auth_data":"u%d","is_bot":%t}`, i, i, i%3 == 0))
		}
		_, _ = w.Write([]byte("[" + strings.Join(parts, ",") + "]"))
	})
}

// #1429, RT-6.61 step 7: the members of a home's channel are read page by page with the admin
// token, with how each logs in and whether it is a bot.
func TestChannelMembersReadsEveryPage(t *testing.T) {
	m, rig := membersServer(t, channelMembersPage+1)
	got, err := m.ChannelMembers(context.Background(), "c1")
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != channelMembersPage+1 {
		t.Fatalf("%d members", len(got))
	}
	want := []homes.MemberFacts{{UserID: "u0", AuthService: "openid", AuthData: "u0", Bot: true},
		{UserID: "u1", AuthService: "openid", AuthData: "u1"}}
	if !reflect.DeepEqual(got[:2], want) {
		t.Fatalf("members %+v", got[:2])
	}
	var queries []string
	for _, r := range rig.all() {
		queries = append(queries, r.query)
	}
	if !reflect.DeepEqual(queries, []string{"active=true&in_channel=c1&page=0&per_page=200",
		"active=true&in_channel=c1&page=1&per_page=200"}) {
		t.Fatalf("requests %v", queries)
	}
}

// A channel with more members than the bound, or one that cannot be read, is an error, never a
// list read in part (#1429).
func TestChannelMembersFailsPastTheBoundOrOnARefusal(t *testing.T) {
	m, _ := membersServer(t, homes.MaxChannelMembers)
	if got, err := m.ChannelMembers(context.Background(), "c1"); err == nil {
		t.Fatalf("past the bound: %d members, no error", len(got))
	}
	if got, err := m.ChannelMembers(context.Background(), "c2"); err == nil || got != nil {
		t.Fatalf("a refused read: %+v %v", got, err)
	}
}
