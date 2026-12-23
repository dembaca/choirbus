package homes

import (
	"context"
	"encoding/json"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

func loginRig(t *testing.T) (NATSLogin, *nats.Conn) {
	t.Helper()
	srv, err := natsserver.NewServer(&natsserver.Options{Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	return NATSLogin{NC: nc}, nc
}

func respond(t *testing.T, nc *nats.Conn, subject, reply string) chan []byte {
	t.Helper()
	got := make(chan []byte, 4)
	if _, err := nc.Subscribe(subject, func(m *nats.Msg) {
		got <- m.Data
		_ = m.Respond([]byte(reply))
	}); err != nil {
		t.Fatal(err)
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	return got
}

func TestReportChatID(t *testing.T) {
	l, nc := loginRig(t)
	ctx := context.Background()
	reply := `{"v":1,"ok":true}`
	sub, err := nc.Subscribe("bridge.chatid.mattermost.web-app", func(m *nats.Msg) { _ = m.Respond([]byte(reply)) })
	if err != nil {
		t.Fatal(err)
	}
	_ = nc.Flush()
	if err := l.ReportChatID(ctx, "web-app", mmID); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ reply, want string }{
		{`{"v":1,"error":"already set"}`, "already set"},
		{`{"v":1}`, "not acknowledged"},
		{`not json`, "not of the form"},
		{`{"v":2,"ok":true}`, "not of the form"},
	} {
		reply = c.reply
		err := l.ReportChatID(ctx, "web-app", mmID)
		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s: err %v, want %q", c.reply, err, c.want)
		}
	}
	_ = sub.Unsubscribe()
	_ = nc.Flush()
	if err := l.ReportChatID(ctx, "web-app", mmID); err == nil {
		t.Error("no responder: no error")
	}
}

func TestReportChatIDSendsTheID(t *testing.T) {
	l, nc := loginRig(t)
	got := respond(t, nc, "bridge.chatid.mattermost.web-app", `{"v":1,"ok":true}`)
	if err := l.ReportChatID(context.Background(), "web-app", mmID); err != nil {
		t.Fatal(err)
	}
	var body map[string]any
	if err := json.Unmarshal(<-got, &body); err != nil || body["v"] != float64(1) || body["id"] != mmID {
		t.Fatalf("body %v %v", body, err)
	}
}

func TestPeople(t *testing.T) {
	l, nc := loginRig(t)
	ctx := context.Background()
	reply := `{"v":1,"channel":"web-app","owner":"a1","members":["a2","","a1","a3","a2"]}`
	if _, err := nc.Subscribe("bridge.members.mattermost.web-app", func(m *nats.Msg) { _ = m.Respond([]byte(reply)) }); err != nil {
		t.Fatal(err)
	}
	_ = nc.Flush()
	for _, c := range []struct {
		reply string
		want  PeopleAnswer
		fails bool
	}{
		{reply: reply, want: PeopleAnswer{Anchors: []string{"a1", "a2", "a3"}}},
		{reply: `{"v":1,"channel":"other","owner":"a1"}`, fails: true}, // another channel
		{reply: `{"v":1,"channel":"web-app","owner":"","members":[]}`},
	} {
		reply = c.reply
		got, err := l.People(ctx, "web-app")
		if (err != nil) != c.fails || !samePeople(got, c.want) {
			t.Fatalf("%s: got %+v %v", c.reply, got, err)
		}
	}
}

// samePeople compares two answers, an empty list of anchors alike to none.
func samePeople(got, want PeopleAnswer) bool {
	return slices.Equal(got.Anchors, want.Anchors) && got.GroupsUnread == want.GroupsUnread
}

// RT-6.61 step 7: an answer whose groups were not read in time says so, with the direct members.
func TestPeopleReadsGroupsUnread(t *testing.T) {
	l, nc := loginRig(t)
	reply := `{"v":1,"channel":"web-app","owner":"a1","members":["a2"],"groups_unread":true}`
	if _, err := nc.Subscribe("bridge.members.mattermost.web-app", func(m *nats.Msg) { _ = m.Respond([]byte(reply)) }); err != nil {
		t.Fatal(err)
	}
	_ = nc.Flush()
	got, err := l.People(context.Background(), "web-app")
	if err != nil || !reflect.DeepEqual(got, PeopleAnswer{Anchors: []string{"a1", "a2"}, GroupsUnread: true}) {
		t.Fatalf("got %+v %v", got, err)
	}
}

// #1192: the people report rides the chat id request; an older login service ignores it.
func TestReportPeopleSendsTheIDAndWhoIsMissing(t *testing.T) {
	l, nc := loginRig(t)
	got := respond(t, nc, "bridge.chatid.mattermost.web-app", `{"v":1,"ok":true}`)
	rep := PeopleReport{Added: 1, Missing: []Gap{{Anchor: "bob", Why: WhyNoAccount}}}
	if err := l.ReportPeople(context.Background(), "web-app", mmID, rep); err != nil {
		t.Fatal(err)
	}
	var body struct {
		V      int
		ID     string
		People PeopleReport
	}
	if err := json.Unmarshal(<-got, &body); err != nil || body.V != 1 || body.ID != mmID ||
		body.People.Added != 1 || len(body.People.Missing) != 1 || body.People.Missing[0] != (Gap{"bob", WhyNoAccount}) {
		t.Fatalf("body %+v %v", body, err)
	}
	got = respond(t, nc, "bridge.chatid.mattermost.web-app", `{"v":1,"ok":true}`)
	if err := l.ReportPeople(context.Background(), "web-app", mmID, PeopleReport{}); err != nil {
		t.Fatal(err)
	}
	if raw := string(<-got); !strings.Contains(raw, `"missing":[]`) {
		t.Fatalf("an empty list goes as [], not null: %s", raw)
	}
}
