package callout

import (
	"encoding/json"

	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// The console's chat link request (#796) over the real server, with the real rights of
// both credentials: the person's login asks on req.chatlinks.<anchor>.<login> — the
// anchor the credential fixed — and the bridge's user, which subscribes the requests,
// answers on the person's own deliver subject, deliver.person.<login>.req.<id>, which
// the person's credential subscribes. Neither may step outside its right: another
// anchor's request subject is refused, and the bridge's answer would not go out without
// its own new right (this is the test that would have caught it).
func TestTheChatLinkRequestRunsOnBothCredentialsRealRights(t *testing.T) {
	bridge, _ := nkeys.CreateUser()
	bridgePub, _ := bridge.PublicKey()
	l := newLabCfg(t, nil, 2800*time.Millisecond, func(c *Config) {
		c.Console = Console{ClientID: consoleClient, OperatorGroup: operators}.withDefaults()
		c.Bridge = Bridge{Nkey: bridgePub}
	})
	c := &cl{lab: l}
	c.nc, c.js = l.admin()
	var err error
	if c.mgr, err = consumers.New(c.nc, consumers.Config{Bus: "bus", Presence: "presence",
		Log: slogTo(l.logs)}); err != nil {
		t.Fatal(err)
	}
	if err := c.mgr.EnsureStreams(ctx5(t)); err != nil {
		t.Fatal(err)
	}
	l.svc.SetConsumers(c.mgr)
	c.personPath()

	// the bridge's credential: it subscribes the requests and answers where the person
	// listens
	b, err := connectBridge(l, bridge, bridge)
	if err != nil {
		t.Fatalf("the bridge cannot log in: %v", err)
	}
	asked := make(chan *nats.Msg, 8)
	if _, err := b.nc.ChanSubscribe("req.>", asked); err != nil {
		t.Fatal(err)
	}
	if err := b.nc.Flush(); err != nil {
		t.Fatal(err)
	}

	// the person's login: the console's own path (an operator's credential, the same
	// right a member's carries)
	key := newHost()
	person, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatalf("the person cannot log in: %v", err)
	}
	login := loginToken(key)
	answers := make(chan *nats.Msg, 8)
	if _, err := person.nc.ChanSubscribe("deliver.person."+login+".req.>", answers); err != nil {
		t.Fatal(err)
	}
	if err := person.nc.Flush(); err != nil {
		t.Fatal(err)
	}

	// the ask: the ids of the posts the console shows, the reply the person's own
	rid := "0123456789abcdef"
	body := `{"v":1,"ids":["n1:dev:3"]}`
	if err := person.nc.PublishRequest("req.chatlinks.ann~k."+login,
		"deliver.person."+login+".req."+rid, []byte(body)); err != nil {
		t.Fatal(err)
	}
	if err := person.nc.Flush(); err != nil {
		t.Fatal(err)
	}
	if person.denied(t) {
		t.Fatal("the person's credential may not ask for its chat links")
	}
	// another anchor's subject is not the person's: the credential fixes the anchor
	if err := person.nc.PublishRequest("req.chatlinks.bob~k."+login,
		"deliver.person."+login+".req."+rid, []byte(body)); err != nil {
		t.Fatal(err)
	}
	if err := person.nc.Flush(); err != nil {
		t.Fatal(err)
	}
	if !person.denied(t) {
		t.Fatal("the person's credential asked under another anchor")
	}

	// the bridge answers, on the reply subject the person set
	select {
	case m := <-asked:
		if m.Subject != "req.chatlinks.ann~k."+login || string(m.Data) != body {
			t.Fatalf("the bridge was asked on %s: %s", m.Subject, m.Data)
		}
		answer := `{"v":1,"links":[{"id":"n1:dev:3","link":"https://chat.example/team/pl/mmabc"}]}`
		if err := b.nc.Publish(m.Reply, []byte(answer)); err != nil {
			t.Fatal(err)
		}
		if err := b.nc.Flush(); err != nil {
			t.Fatal(err)
		}
		if b.denied(t) {
			t.Fatal("the bridge's credential may not answer on the person's deliver subject")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the bridge was not asked")
	}

	// the person receives its links
	deadline := time.After(2 * time.Second)
	for {
		select {
		case m := <-answers:
			if m.Subject != "deliver.person."+login+".req."+rid {
				t.Fatalf("an answer on %s", m.Subject)
			}
			var got struct {
				V     int `json:"v"`
				Links []struct {
					Id   string `json:"id"`
					Link string `json:"link"`
				} `json:"links"`
			}
			if err := json.Unmarshal(m.Data, &got); err != nil || got.V != 1 ||
				len(got.Links) != 1 || got.Links[0].Id != "n1:dev:3" ||
				!strings.HasPrefix(got.Links[0].Link, "https://") {
				t.Fatalf("the links: %s", m.Data)
			}
			return
		case <-deadline:
			t.Fatal("the person got no answer")
		}
	}
}

// TestAMembersLoginAsksForItsChatLinks: a member's reading credential carries the chat
// link request right like an operator's: the ask under the anchor the credential fixed
// and this login goes out, a wrong kind's or another anchor's does not.
func TestAMembersLoginAsksForItsChatLinks(t *testing.T) {
	c, _ := memberLab(t)
	key := newHost()
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatalf("a member cannot log in: %v", err)
	}
	login := loginToken(key)
	// the ask under the anchor the credential fixed
	if err := a.nc.Publish("req.chatlinks.ann~k."+login, []byte(`{"v":1,"ids":["n1:dev:3"]}`)); err != nil {
		t.Fatal(err)
	}
	if a.denied(t) {
		t.Fatal("a member's login may not ask for its chat links")
	}
	// a wrong kind under the same prefix, and another anchor, are not the person's right
	if err := a.nc.Publish("req.chatlink.ann~k."+login, []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if !a.denied(t) {
		t.Fatal("a member's login asked under a wrong kind")
	}
	if err := a.nc.Publish("req.chatlinks.bob~k."+login, []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if !a.denied(t) {
		t.Fatal("a member's login asked under another anchor")
	}
}
