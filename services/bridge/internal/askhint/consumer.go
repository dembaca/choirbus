package askhint

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
)

// Consumer is the bridge's own consumer of the hint records, made at every start. The bridge's
// create right names the consumer and the filter ($JS.API.CONSUMER.CREATE.PRESENCE.bridge_askhint.
// presence.askhint.*.*): it can make or change no other consumer. Last per subject, ack none, an
// idle heartbeat, gone 30 s after nobody listens; it holds no delete right, so a consumer of that
// name still there (a restart within the threshold) makes the create fail and the reader waits.
const Consumer = "bridge_askhint"

const (
	beat       = 5 * time.Second
	inactive   = 30 * time.Second
	errExists  = 10148 // JetStream's "consumer name already in use"
	createWait = 5 * time.Second
)

var errStale = errors.New("askhint: a consumer of an earlier start")

// Reader reads the hint records through its consumer and hands each to Handle with the home and
// the agent its subject names and the time the stream stamped it. A record lost on the way is no
// loss: the host renews a live hint every ten minutes.
type Reader struct {
	Log       *slog.Logger
	Prefix    string // the presence prefix, "presence"
	Deliver   string // deliver.bridge.askhint: the stem of the delivery subject
	Stream    string // "PRESENCE"
	Handle    func(ctx context.Context, d Delivery) error
	Heartbeat time.Duration
	Inactive  time.Duration

	backoff time.Duration // the wait after the last failure
	logged  time.Time     // when a failure was last logged
}

func (r *Reader) beats() (time.Duration, time.Duration) {
	hb, in := r.Heartbeat, r.Inactive
	if hb == 0 {
		hb = beat
	}
	if in == 0 {
		in = inactive
	}
	return hb, in
}

// Run makes consumers and reads them until ctx ends. A failure waits longer each time, up to a
// minute, and is logged at most once a minute: a bridge whose NATS user lacks the right must not
// fill its log.
func (r *Reader) Run(ctx context.Context, nc *nats.Conn) error {
	for ctx.Err() == nil {
		err := r.consume(ctx, nc)
		if err == nil || ctx.Err() != nil {
			r.backoff = 0
			continue
		}
		r.pause(ctx, err)
	}
	return nil
}

// nextBackoff doubles the wait after a failure: a second at first, a minute at most.
func nextBackoff(prev time.Duration) time.Duration {
	return min(max(2*prev, time.Second), time.Minute)
}

// pause waits after a failed consumer: the threshold of one of an earlier start, else a second
// that doubles up to a minute.
func (r *Reader) pause(ctx context.Context, err error) {
	r.backoff = nextBackoff(r.backoff)
	wait, level := r.backoff, slog.LevelError
	if errors.Is(err, errStale) { // a restart within the threshold: no fault, it goes by itself
		hb, in := r.beats()
		wait, level = in+hb, slog.LevelWarn
	}
	if r.logged.IsZero() || time.Since(r.logged) >= time.Minute {
		r.logged = time.Now()
		r.Log.Log(ctx, level, "askhint: the hint records cannot be read, so no link to the signing page is posted; trying again (logged at most once a minute)",
			"wait", wait.String(), "error", err)
	}
	select {
	case <-ctx.Done():
	case <-time.After(wait):
	}
}

// consume makes one consumer and reads it until it goes silent or ctx ends.
func (r *Reader) consume(ctx context.Context, nc *nats.Conn) error {
	nonce := make([]byte, 8)
	if _, err := rand.Read(nonce); err != nil {
		return err
	}
	deliver := r.Deliver + "." + hex.EncodeToString(nonce)
	ch := make(chan *nats.Msg, 64)
	sub, err := nc.ChanSubscribe(deliver, ch)
	if err != nil {
		return fmt.Errorf("askhint: subscribe %s: %w", deliver, err)
	}
	defer func() { _ = sub.Unsubscribe() }()
	if err := nc.Flush(); err != nil {
		return fmt.Errorf("askhint: subscribe %s: %w", deliver, err)
	}
	if err := r.create(ctx, nc, deliver); err != nil {
		return err
	}
	r.read(ctx, ch)
	return nil
}

// read hands the records on until ctx ends or the consumer is silent for three heartbeats.
func (r *Reader) read(ctx context.Context, ch <-chan *nats.Msg) {
	hb, _ := r.beats()
	silence := time.NewTimer(3 * hb)
	defer silence.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-silence.C:
			r.Log.Warn("askhint: the consumer went silent; making a new one")
			return
		case m := <-ch:
			silence.Reset(3 * hb)
			r.one(ctx, m)
		}
	}
}

// one hands a record on; a heartbeat or a status message is no record.
func (r *Reader) one(ctx context.Context, m *nats.Msg) {
	if m.Header.Get("Status") != "" {
		return
	}
	home, agent, ok := Subject(r.Prefix, m.Subject)
	if !ok {
		return
	}
	md, err := m.Metadata()
	if err != nil {
		return
	}
	if err := r.Handle(ctx, Delivery{Home: home, Agent: agent, Data: m.Data, At: md.Timestamp}); err != nil {
		r.Log.Warn("askhint: a hint was not posted; the host's next renewal tries again", "home", home, "agent", agent, "error", err)
	}
}

// create makes the consumer through the create API with the filter in the subject, the form
// the bridge's right names.
func (r *Reader) create(ctx context.Context, nc *nats.Conn, deliver string) error {
	hb, in := r.beats()
	filter := r.Prefix + ".askhint.*.*"
	body, err := json.Marshal(map[string]any{"stream_name": r.Stream, "action": "create", "config": map[string]any{
		"name": Consumer, "filter_subject": filter, "deliver_subject": deliver,
		"deliver_policy": "last_per_subject", "ack_policy": "none",
		"idle_heartbeat": int64(hb), "inactive_threshold": int64(in),
	}})
	if err != nil {
		return err
	}
	rctx, cancel := context.WithTimeout(ctx, createWait)
	defer cancel()
	m, err := nc.RequestWithContext(rctx, "$JS.API.CONSUMER.CREATE."+r.Stream+"."+Consumer+"."+filter, body)
	if err != nil {
		return fmt.Errorf("askhint: create %s: %w", Consumer, err)
	}
	return judge(m.Data, deliver)
}

// judge reads the server's answer to the create: a consumer of an earlier start (the name in
// use, or one that delivered before) is stale, any other error is the server's.
func judge(data []byte, deliver string) error {
	var resp struct {
		Config *struct {
			DeliverSubject string `json:"deliver_subject"`
		} `json:"config"`
		Delivered struct {
			Consumer uint64 `json:"consumer_seq"`
		} `json:"delivered"`
		Error *struct {
			Code    int    `json:"code"`
			ErrCode int    `json:"err_code"`
			Desc    string `json:"description"`
		} `json:"error"`
	}
	if err := json.Unmarshal(data, &resp); err != nil {
		return fmt.Errorf("askhint: create %s: %w", Consumer, err)
	}
	switch {
	case resp.Error != nil && resp.Error.ErrCode == errExists:
		return fmt.Errorf("%w: %s", errStale, resp.Error.Desc)
	case resp.Error != nil:
		return fmt.Errorf("askhint: create %s: %d %s", Consumer, resp.Error.Code, strings.TrimSpace(resp.Error.Desc))
	case resp.Delivered.Consumer > 0 || resp.Config == nil || resp.Config.DeliverSubject != deliver:
		return fmt.Errorf("%w: it delivered %d before", errStale, resp.Delivered.Consumer)
	}
	return nil
}
