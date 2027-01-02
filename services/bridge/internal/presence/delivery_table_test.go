package presence

import (
	"fmt"
	"io"
	"log/slog"
	"testing"
	"time"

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

// deliveryRow is one answer a consumer's message can be.
type deliveryRow struct {
	name       string
	reply      func(consumer string) string // "" on a heartbeat
	header     map[string]string
	last       uint64
	wantStop   bool
	wantCaught bool
	wantLast   uint64
}

// beat is the server's idle heartbeat with the last consumer sequence it saw.
func beat(seen string) map[string]string {
	return map[string]string{"Status": "100", "Description": "Idle", "Nats-Last-Consumer": seen}
}

// deliveryRows are the six: a record with more pending and one that empties the
// backlog, a gap in the sequence, another consumer's delivery, and the idle
// heartbeat with and without a loss.
func deliveryRows() []deliveryRow {
	return []deliveryRow{
		{name: "a record with more pending", reply: func(c string) string { return ack(c, 4, 2) },
			last: 3, wantStop: false, wantCaught: false, wantLast: 4},
		{name: "a record that empties the backlog", reply: func(c string) string { return ack(c, 4, 0) },
			last: 3, wantStop: false, wantCaught: true, wantLast: 4},
		{name: "a gap in the sequence", reply: func(c string) string { return ack(c, 6, 0) },
			last: 3, wantStop: true, wantCaught: false, wantLast: 3},
		{name: "a redelivery of the last record", reply: func(c string) string { return ack(c, 3, 0) },
			last: 3, wantStop: true, wantCaught: false, wantLast: 3},
		{name: "another consumer's delivery", reply: func(string) string { return ack("other", 4, 0) },
			last: 3, wantStop: false, wantCaught: false, wantLast: 3},
		{name: "a heartbeat with nothing lost", header: beat("3"),
			last: 3, wantStop: false, wantCaught: true, wantLast: 3},
		{name: "a heartbeat that shows a loss", header: beat("5"),
			last: 3, wantStop: true, wantCaught: false, wantLast: 3},
	}
}

// TestDeliveryReadsOneMessage pins the six on both readers' delivery - the
// function the split made: one message and the last sequence in, the stop, the
// caught-up and the new last out. No server and no seam: the message is built
// by hand, as the ack reply the reader parses.
//
// #1892.
func TestDeliveryReadsOneMessage(t *testing.T) {
	t.Run("the memberships", func(t *testing.T) {
		runDeliveryRows(t, MembersConsumer, "presence.member.home.agent-a", `{"v":1}`,
			func(t *testing.T) (func(*nats.Msg, *uint64) bool, func() bool) {
				snap := New()
				r := &MembersReader{Log: quiet(), Into: snap, CaughtUp: make(chan struct{})}
				return func(m *nats.Msg, last *uint64) bool {
					return r.delivery(m, "$JS.ACK.PRESENCE."+MembersConsumer+".", last)
				}, snap.MembersRead
			})
	})

	t.Run("the attestations", func(t *testing.T) {
		far := fmt.Sprint(time.Now().Add(time.Hour).Unix())
		body := attestBody(map[string]string{"iat": `1`, "exp": far})
		runDeliveryRows(t, AttestConsumer, "presence.attest.coder.v1", body,
			func(t *testing.T) (func(*nats.Msg, *uint64) bool, func() bool) {
				at := &Attestations{Now: time.Now}
				r := &AttestReader{Log: quiet(), Into: at, CaughtUp: make(chan struct{})}
				return func(m *nats.Msg, last *uint64) bool {
					return r.delivery(m, "$JS.ACK.PRESENCE."+AttestConsumer+".", last)
				}, at.Read
			})
	})
}

// runDeliveryRows drives one reader's delivery with each row, on a reader of its
// own: the caught-up is a flag that stays, so a row must not read another's.
func runDeliveryRows(t *testing.T, consumer, subject, body string,
	newReader func(t *testing.T) (func(*nats.Msg, *uint64) bool, func() bool)) {
	t.Helper()
	for _, tc := range deliveryRows() {
		t.Run(tc.name, func(t *testing.T) {
			delivery, caught := newReader(t)
			reply := ""
			if tc.reply != nil {
				reply = tc.reply(consumer)
			}
			last := tc.last
			stop := delivery(message(reply, tc.header, subject, body), &last)
			if stop != tc.wantStop {
				t.Fatalf("stop %v, want %v", stop, tc.wantStop)
			}
			if got := caught(); got != tc.wantCaught {
				t.Fatalf("counts as read %v, want %v", got, tc.wantCaught)
			}
			if last != tc.wantLast {
				t.Fatalf("last %d, want %d", last, tc.wantLast)
			}
		})
	}
}

// quiet is a logger that writes nothing.
func quiet() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }
