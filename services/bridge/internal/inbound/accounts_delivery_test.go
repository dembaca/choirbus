package inbound

import (
	"fmt"
	"testing"

	"github.com/nats-io/nats.go"
)

// ack is a JetStream delivery's reply:
// $JS.ACK.<stream>.<consumer>.<delivered>.<streamSeq>.<consumerSeq>.<ns>.<pending>.
func ack(consumer string, seq, pending uint64) string {
	return fmt.Sprintf("$JS.ACK.PRESENCE.%s.1.%d.%d.1700000000000000000.%d", consumer, seq, seq, pending)
}

// message is a hand-built delivery or heartbeat: no server, no consumer, only
// what delivery reads.
func message(reply string, header map[string]string, subject, body string) *nats.Msg {
	m := &nats.Msg{Subject: subject, Data: []byte(body), Sub: &nats.Subscription{}, Reply: reply}
	if header != nil {
		m.Header = nats.Header{}
		for k, v := range header {
			m.Header.Set(k, v)
		}
	}
	return m
}

// TestDeliveryReadsOneMessage pins the six answers a consumer's message can be
// against the identity records' delivery: a record with more pending and one
// that empties the backlog, a gap in the sequence, another consumer's delivery,
// and the idle heartbeat with and without a loss.
//
// #1892: delivery is a function of one message and the last sequence, so the
// refusals can be pinned without a server and without a seam.
func TestDeliveryReadsOneMessage(t *testing.T) {
	idle := func(seen string) map[string]string {
		return map[string]string{"Status": "100", "Description": "Idle", "Nats-Last-Consumer": seen}
	}
	body := identityBody("sub-alice", "alice", "", true)
	for _, tc := range []struct {
		name       string
		reply      string
		header     map[string]string
		last       uint64
		wantStop   bool
		wantCaught bool
		wantLast   uint64
	}{
		{name: "a record with more pending", reply: ack(IdentityConsumer, 4, 2),
			last: 3, wantStop: false, wantCaught: false, wantLast: 4},
		{name: "a record that empties the backlog", reply: ack(IdentityConsumer, 4, 0),
			last: 3, wantStop: false, wantCaught: true, wantLast: 4},
		{name: "a gap in the sequence", reply: ack(IdentityConsumer, 6, 0),
			last: 3, wantStop: true, wantCaught: false, wantLast: 3},
		{name: "a redelivery of the last record", reply: ack(IdentityConsumer, 3, 0),
			last: 3, wantStop: true, wantCaught: false, wantLast: 3},
		{name: "another consumer's delivery", reply: ack("other", 4, 0),
			last: 3, wantStop: false, wantCaught: false, wantLast: 3},
		{name: "a heartbeat with nothing lost", header: idle("3"),
			last: 3, wantStop: false, wantCaught: true, wantLast: 3},
		{name: "a heartbeat that shows a loss", header: idle("5"),
			last: 3, wantStop: true, wantCaught: false, wantLast: 3},
	} {
		t.Run(tc.name, func(t *testing.T) {
			// a reader of its own: the caught-up is a flag that stays
			a := &Accounts{Log: quiet()}
			last := tc.last
			stop := a.delivery(message(tc.reply, tc.header, "presence.identity.alice.v1", body),
				"$JS.ACK.PRESENCE."+IdentityConsumer+".", &last)
			if stop != tc.wantStop {
				t.Fatalf("stop %v, want %v", stop, tc.wantStop)
			}
			if got := a.CaughtUp(); got != tc.wantCaught {
				t.Fatalf("counts as read %v, want %v", got, tc.wantCaught)
			}
			if last != tc.wantLast {
				t.Fatalf("last %d, want %d", last, tc.wantLast)
			}
		})
	}
}
