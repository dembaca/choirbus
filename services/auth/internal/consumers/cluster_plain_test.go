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
			for _, s := range c.servers() {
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

// RT-6.45 (#1253): a stream whose count changes takes its plain durable consumers along (the test
// sends the STREAM.UPDATE that EnsureReplicas sends, with js.UpdateStream; EnsureReplicas itself is
// tested against a fake JetStream in replicas_test.go): made at 1 and raised to 3 the consumer sits on three nodes and survives its leader; made
// at 3 and lowered to 1 it follows back to one node.
func TestAPlainDurableConsumerFollowsAStreamsCountChange(t *testing.T) {
	retry := func(t *testing.T, what string, f func() error) {
		t.Helper()
		var err error
		for end := time.Now().Add(40 * time.Second); time.Now().Before(end); time.Sleep(200 * time.Millisecond) {
			if err = f(); err == nil {
				return
			}
		}
		t.Fatalf("%s: %v", what, err)
	}
	setup := func(t *testing.T, from, to int) (*threeNodes, nats.JetStreamContext, *nats.Conn) {
		c := startThree(t, 0)
		nc := c.conn(t)
		js, _ := nc.JetStream()
		cfg := &nats.StreamConfig{Name: "S", Subjects: []string{"s.>"}, Replicas: from, NoAck: true}
		retry(t, "add stream", func() error {
			_, err := js.AddStream(cfg)
			if errors.Is(err, nats.ErrStreamNameAlreadyInUse) {
				return nil
			}
			return err
		})
		retry(t, "add consumer", func() error {
			_, err := js.AddConsumer("S", &nats.ConsumerConfig{Durable: "plain", DeliverSubject: "deliver.plain", AckPolicy: nats.AckNonePolicy})
			return err
		})
		cfg.Replicas = to
		retry(t, "update stream", func() error { _, err := js.UpdateStream(cfg); return err })
		retry(t, fmt.Sprintf("stream on %d node(s), all current", to), func() error {
			si, err := js.StreamInfo("S")
			if err != nil {
				return err
			}
			if got := peers(si.Cluster); got != to {
				return fmt.Errorf("%d nodes, want %d: %+v", got, to, si.Cluster)
			}
			if si.Cluster != nil {
				for _, r := range si.Cluster.Replicas {
					if !r.Current || r.Offline {
						return fmt.Errorf("stream replica %s not current yet: %+v", r.Name, r)
					}
				}
			}
			return nil
		})
		retry(t, fmt.Sprintf("consumer on %d node(s)", to), func() error {
			ci, err := js.ConsumerInfo("S", "plain")
			if err != nil {
				return err
			}
			if got := peers(ci.Cluster); got != to {
				return fmt.Errorf("%d nodes, want %d: %+v", got, to, ci.Cluster)
			}
			// the consumer shows its new nodes before they have caught up (measured: a leader
			// stopped then leaves it without an election): wait until every replica is current
			if ci.Cluster != nil {
				for _, r := range ci.Cluster.Replicas {
					if !r.Current || r.Offline {
						return fmt.Errorf("replica %s not current yet: %+v", r.Name, r)
					}
				}
			}
			return nil
		})
		return c, js, nc
	}
	t.Run("1 to 3, then the leader stops", func(t *testing.T) {
		c, js, nc := setup(t, 1, 3)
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
		ci, err := js.ConsumerInfo("S", "plain")
		if err != nil {
			t.Fatal(err)
		}
		var down *server.Server
		for _, s := range c.servers() {
			if s.Name() == ci.Cluster.Leader {
				down = s
			}
		}
		if down == nil {
			t.Fatalf("leader %q is no node", ci.Cluster.Leader)
		}
		down.Shutdown()
		down.WaitForShutdown()
		for end := time.Now().Add(40 * time.Second); ; {
			if nc.Publish("s.two", []byte("2")) == nil {
				if msg, err := sub.NextMsg(2 * time.Second); err == nil && string(msg.Data) == "2" {
					return
				}
			}
			if time.Now().After(end) {
				_, cerr := js.ConsumerInfo("S", "plain")
				_, serr := js.StreamInfo("S")
				t.Fatalf("the consumer is silent after its leader %s went down; consumer info: %v, stream info: %v", down.Name(), cerr, serr)
			}
		}
	})
	t.Run("3 to 1, the consumer follows", func(t *testing.T) {
		c, _, nc := setup(t, 3, 1)
		sub, err := c.conn(t).SubscribeSync("deliver.plain")
		if err != nil {
			t.Fatal(err)
		}
		for end := time.Now().Add(30 * time.Second); ; {
			if nc.Publish("s.one", []byte("1")) == nil {
				if msg, err := sub.NextMsg(2 * time.Second); err == nil && string(msg.Data) == "1" {
					return
				}
			}
			if time.Now().After(end) {
				t.Fatal("no delivery from the consumer after the stream went to one node")
			}
		}
	})
}
