package consumers

import (
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// RT-6.45 (#1253): a durable consumer made without a replica count sits on its
// stream's nodes (nats-server's consumer.go: only a non-durable one gets 1), so
// the login service gives its durable consumers no count. CONSUMER.INFO reports
// config.num_replicas 0 for it; the placement (leader plus replicas) is what counts.
func TestAPlainDurableConsumerFollowsItsStreamAndSurvivesItsLeader(t *testing.T) {
	for _, memory := range []bool{false, true} {
		t.Run(fmt.Sprintf("memory=%v", memory), func(t *testing.T) {
			c := startThree(t, 0)
			nc := c.conn(t)
			js, _ := nc.JetStream()
			// a fresh cluster may answer a first request late: try again for a while
			var ci *nats.ConsumerInfo
			var err error
			for end := time.Now().Add(40 * time.Second); ; time.Sleep(200 * time.Millisecond) {
				if _, err = js.AddStream(&nats.StreamConfig{Name: "S", Subjects: []string{"s.>"}, Replicas: 3, NoAck: true}); err == nil || errors.Is(err, nats.ErrStreamNameAlreadyInUse) {
					if ci, err = js.AddConsumer("S", &nats.ConsumerConfig{Durable: "plain", DeliverSubject: "deliver.plain",
						AckPolicy: nats.AckNonePolicy, MemoryStorage: memory}); err == nil {
						break
					}
				}
				if time.Now().After(end) {
					t.Fatal(err)
				}
			}
			if got := peers(ci.Cluster); got != 3 {
				t.Fatalf("a durable consumer (memory %v) without a count has %d nodes, want 3: %+v", memory, got, ci.Cluster)
			}
			sub, err := c.conn(t).SubscribeSync("deliver.plain")
			if err != nil {
				t.Fatal(err)
			}
			if err := nc.Publish("s.one", []byte("1")); err != nil {
				t.Fatal(err)
			}
			if _, err := sub.NextMsg(10 * time.Second); err != nil {
				t.Fatalf("before: %v", err)
			}
			var down *server.Server
			for _, s := range c.srvs {
				if s.Name() == ci.Cluster.Leader {
					down = s
				}
			}
			if down == nil {
				t.Fatalf("leader %q is no node", ci.Cluster.Leader)
			}
			down.Shutdown()
			down.WaitForShutdown()
			for end := time.Now().Add(30 * time.Second); ; {
				if nc.Publish("s.two", []byte("2")) == nil {
					if msg, err := sub.NextMsg(2 * time.Second); err == nil && string(msg.Data) == "2" {
						return
					}
				}
				if time.Now().After(end) {
					t.Fatalf("the plain consumer is silent after its leader %s went down", down.Name())
				}
			}
		})
	}
}
