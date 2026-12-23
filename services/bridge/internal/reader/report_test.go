package reader

import (
	"context"
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

type refusingSink struct{ sink }

func (s *refusingSink) Create(context.Context, string, string, string, map[string]any) (string, error) {
	return "", &mirror.Refused{Status: 400}
}

type chanPublisher struct{ got chan string }

func (p chanPublisher) Publish(subject string, data []byte) error {
	p.got <- subject + " " + string(data)
	return nil
}

// RT-6.47 step 13 (#1354): a post Mattermost refuses for good is moved past and then
// reported once; a restart of the reader does not report it again.
func TestARefusedPostIsReportedAfterThePositionMoved(t *testing.T) {
	nc, js := lab(t)
	kv := operatorBucket(t, nc, js)
	pub := chanPublisher{got: make(chan string, 4)}
	run := func() context.CancelFunc {
		ctx, cancel := context.WithCancel(context.Background())
		m := &mirror.Mirror{Home: "home", Prefix: "a2a.", Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Sink: &refusingSink{}, Store: kv,
			Links: mirror.LinksNone{}, Reports: &mirror.Reports{Publisher: pub, BusPrefix: "bus", BotID: "bot"}}
		r := &Reader{Home: "home", Deliver: "deliver.bridge.home", Stream: "BUS", Log: m.Log, Mirror: m,
			Store: kv, Prefix: "bus", PropsPrefix: "a2a.", Ready: make(chan struct{})}
		done := make(chan error, 1)
		go func() {
			done <- r.Run(ctx, nc, func(context.Context) (string, error) { return "chan", nil })
		}()
		<-r.Ready
		return func() { cancel(); <-done }
	}
	stop := run()
	mustPublish(t, nc, "bus.ch.home.agent-a", `{"v":1,"kind":"post","text":"hello"}`)
	select {
	case got := <-pub.got:
		want := `bus.relay.dm.agent-a.bot {"v":2,"kind":"mirror_refused","home":"home","seq":1,"what":"post","why":"refused"}`
		if got != want {
			t.Fatal(got)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("no report")
	}
	if pos, _, err := kv.Position(context.Background(), "home"); err != nil || pos != 1 {
		t.Fatal(pos, err)
	}
	stop()
	// the same delivery again, as after a crash before the ack
	defer run()()
	if err := nc.PublishMsg(&nats.Msg{Subject: "deliver.bridge.home", Reply: "$JS.ACK.BUS.bridge_home.2.1.2.1.0",
		Data: []byte(`{"v":1,"kind":"post","text":"hello"}`)}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(300 * time.Millisecond)
	if len(pub.got) != 0 {
		t.Fatal(<-pub.got)
	}
}
