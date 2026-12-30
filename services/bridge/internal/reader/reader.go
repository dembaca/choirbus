// Package reader reads a home's push consumer and hands its messages to the
// mirror. The consumer is not the bridge's: the operator creates it and the
// server delivers to `deliver.bridge.<home>`; the bridge only subscribes and
// acks. It holds no consumer-create and no message-next right, because a pull
// names its own reply subject — which the server checks against no publish
// permission — and a pulled message is stored again under its original subject:
// a replay of the whole home, a trusted human's "go" re-issued (RT-6.36 step 1).
package reader

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"strings"
	"sync/atomic"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/message"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// Reader mirrors one home.
type Reader struct {
	Home        string
	Deliver     string // deliver.bridge.<home>: the operator's push consumer's subject
	Stream      string // "BUS", for the ack reply's prefix
	Log         *slog.Logger
	Mirror      *mirror.Mirror
	Store       mirror.Store
	Prefix      string        // the bus prefix, "bus" unless configured
	PropsPrefix string        // the homes' MM_PROPS_PREFIX, for the message decode
	Ready       chan struct{} // closed once the subscription is active (tests wait on it)
	// Stuck is told when this home has been retrying one message for more than
	// StuckAfter, and false when it went through: the probe fails meanwhile, the
	// reader keeps trying (a revoked token is fixed, not skipped).
	Stuck      func(bool)
	StuckAfter time.Duration
	// PausedEvery is how often a home paused by ADR-016 decision 4 asks again (default 30 s).
	PausedEvery time.Duration
	// since is when the post now waiting first failed or was paused, nil with
	// none; the metrics page reads it from another goroutine.
	since atomic.Pointer[time.Time]
}

// MarkUndelivered keeps at as the waiting post's start, unless one is kept: a
// reader that starts again gets the same unacked post, which is as old as before.
func (r *Reader) MarkUndelivered(at time.Time) { r.since.CompareAndSwap(nil, &at) }

// Undelivered is when the post this home waits to deliver first failed or was
// paused; false while none waits.
func (r *Reader) Undelivered() (time.Time, bool) {
	if at := r.since.Load(); at != nil {
		return *at, true
	}
	return time.Time{}, false
}

// delivered ends a post's wait, however it ended: in Mattermost or skipped.
func (r *Reader) delivered(err error) error {
	if err == nil {
		r.since.Store(nil)
	}
	return err
}

// foldTick is how often the reader lists the console answers counted beyond a
// person's notes of a minute whose minute is over.
const foldTick = 10 * time.Second

// ConsumerName is the operator's consumer for a home: bridge_<home>, with
// anything but letters, digits, - and _ replaced.
func ConsumerName(home string) string {
	return "bridge_" + strings.Map(func(r rune) rune {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9', r == '-', r == '_':
			return r
		default:
			return '_'
		}
	}, home)
}

// delivery says whether m is a real delivery of this home's consumer. The
// server also publishes idle heartbeats and flow-control messages to the
// delivery subject, and anyone who may publish there can put a message there;
// such a message has no $JS.ACK reply and no sequence of this stream, and it
// must not touch the position (an empty one once set it to zero, and every
// later post would be mirrored twice).
func (r *Reader) delivery(m *nats.Msg) bool {
	return m.Header.Get("Status") == "" &&
		strings.HasPrefix(m.Reply, "$JS.ACK."+r.Stream+"."+ConsumerName(r.Home)+".")
}

// Run consumes until ctx ends.
func (r *Reader) Run(ctx context.Context, nc *nats.Conn,
	channelID func(context.Context) (string, error)) error {
	ch := make(chan *nats.Msg, 256)
	// A core subscription never acks by itself: Ack is the bridge's call, after
	// the mirror is written.
	sub, err := nc.ChanSubscribe(r.Deliver, ch)
	if err != nil {
		return fmt.Errorf("reader: subscribe %s: %w", r.Deliver, err)
	}
	defer func() { _ = sub.Unsubscribe() }()
	// The subscription must be in place before the server delivers: a push
	// consumer counts a delivery with no listener as delivered.
	if err := nc.Flush(); err != nil {
		return fmt.Errorf("reader: subscribe %s: %w", r.Deliver, err)
	}
	if r.Ready != nil {
		close(r.Ready)
	}
	r.Log.Info("bridge: reading a home", "home", r.Home, "deliver", r.Deliver)
	// The console answers counted beyond a person's notes of a minute are
	// listed once that minute is over (RT-6.42 step 14), on this goroutine
	// between messages.
	tick := time.NewTicker(foldTick)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-tick.C:
			if err := r.Mirror.FlushFolded(ctx, channelID); err != nil {
				r.Log.Warn("bridge: the counted console answers not listed yet", "home", r.Home, "error", err)
			}
		case m := <-ch:
			if !r.delivery(m) {
				r.Log.Warn("bridge: not a delivery, dropped", "home", r.Home, "subject", m.Subject)
				continue
			}
			if err := r.retry(ctx, m, channelID); err != nil {
				return err
			}
			if ctx.Err() != nil {
				return nil
			}
			// Ack after the mirror is written: an unacked message is delivered
			// again, and the store's position then skips what is already done.
			if err := m.Ack(); err != nil {
				r.Log.Warn("bridge: ack refused", "home", r.Home, "error", err)
			}
		}
	}
}

// retry mirrors one message; a refusal is skipped, everything else retried in
// place with a backoff, so a message never kills the home nor disappears.
func (r *Reader) retry(ctx context.Context, m *nats.Msg,
	channelID func(context.Context) (string, error)) error {
	wait := time.Second
	since := time.Now()
	stuck, paused := false, false
	defer func() {
		if stuck && r.Stuck != nil {
			r.Stuck(false)
		}
	}()
	for {
		err := r.one(ctx, m, channelID)
		if err == nil {
			return r.delivered(nil)
		}
		var refused *mirror.Refused
		if errors.As(err, &refused) {
			r.Log.Warn("bridge: refused, skipped", "home", r.Home,
				"subject", m.Subject, "error", err)
			return r.skip(ctx, m, refused.Status, since)
		}
		if ctx.Err() != nil {
			return nil
		}
		r.MarkUndelivered(since)
		if errors.Is(err, homes.ErrOpenChannel) {
			if !r.pause(ctx, &paused, err) {
				return nil
			}
			continue
		}
		stuck = r.checkStuck(stuck, since)
		r.Log.Error("bridge: not mirrored, retrying", "home", r.Home,
			"subject", m.Subject, "in", wait.String(), "error", err)
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(wait):
		}
		if wait < 30*time.Second {
			wait *= 2
		}
	}
}

// skip ends the wait of a refused post. A skip that cannot be stored stops the
// reader with the post still undelivered, so it counts in the age from since.
func (r *Reader) skip(ctx context.Context, m *nats.Msg, status int, since time.Time) error {
	err := r.skipRefused(ctx, m, status)
	if err != nil {
		r.MarkUndelivered(since)
	}
	return r.delivered(err)
}

// skipRefused moves past a message Mattermost refused for good and then reports it to
// its agent (RT-6.47 step 13): a post of an agent only.
func (r *Reader) skipRefused(ctx context.Context, m *nats.Msg, status int) error {
	seq := mustSeq(m)
	if err := r.save(ctx, seq, mirror.Post{}); err != nil {
		return err
	}
	parts := strings.Split(m.Subject, ".")
	if seq == 0 || r.kind(parts) != KindChat {
		return nil
	}
	if msg, err := message.Decode(m.Data, r.PropsPrefix); err == nil {
		r.Mirror.ReportRefused(parts[3], seq, msg, status)
	}
	return nil
}

// pause is ADR-016 decision 4: the home is paused, not broken. What it carries waits, unacked, until
// its channel is private or it is public; it is no failure of the bridge, so it never counts as stuck
// (a restart of the whole bridge would help nobody). Said once. False when ctx ended meanwhile.
func (r *Reader) pause(ctx context.Context, paused *bool, err error) bool {
	if !*paused {
		*paused = true
		r.Log.Warn("bridge: home paused, its channel is open and the home is not public", "home", r.Home, "error", err)
	}
	every := r.PausedEvery
	if every == 0 {
		every = 30 * time.Second
	}
	select {
	case <-ctx.Done():
		return false
	case <-time.After(every):
		return true
	}
}

// checkStuck tells the health counter once a message has not gone through for StuckAfter.
func (r *Reader) checkStuck(stuck bool, since time.Time) bool {
	if stuck || r.Stuck == nil {
		return stuck
	}
	after := r.StuckAfter
	if after == 0 {
		after = time.Minute
	}
	if time.Since(since) > after {
		r.Stuck(true)
		return true
	}
	return false
}

// save remembers a skipped message although the reader may be stopping.
func (r *Reader) save(ctx context.Context, seq uint64, p mirror.Post) error {
	if seq == 0 {
		// No stream sequence, nothing to remember: writing 0 would make every
		// later message look already handled.
		return nil
	}
	sctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer cancel()
	return r.Store.Save(sctx, r.Home, seq, p)
}

func mustSeq(m *nats.Msg) uint64 {
	md, err := m.Metadata()
	if err != nil {
		return 0
	}
	return md.Sequence.Stream
}

func (r *Reader) one(ctx context.Context, m *nats.Msg,
	channelID func(context.Context) (string, error)) error {
	parts := strings.Split(m.Subject, ".")
	// <prefix>.ch.<home>.<sender>, <prefix>.hu.<home>.<anchor> for a person's
	// event the bridge carried itself, <prefix>.ans.<home>.<anchor> for a
	// person's answer from the console or <prefix>.note.<home>.<anchor> for
	// their text in an ask's thread; anything else under the consumer's
	// filter is not this home's post and must not stop the reader (a
	// sub-subject).
	switch r.kind(parts) {
	case KindPerson:
		return r.person(ctx, m, parts[3])
	case KindAnswer, KindRemark:
		return r.console(ctx, m, parts, channelID)
	case KindChat:
	default:
		r.Log.Warn("bridge: unexpected subject skipped", "subject", m.Subject)
		return r.save(ctx, mustSeq(m), mirror.Post{})
	}
	seq := mustSeq(m)
	// The consumer delivers again what was not acked (a restart, an ack that
	// timed out): the position says what is done, so nothing is mirrored twice.
	pos, ok, err := r.Store.Position(ctx, r.Home)
	if err != nil {
		return err
	}
	if ok && seq <= pos {
		return nil
	}
	msg, err := message.Decode(m.Data, r.PropsPrefix)
	if err != nil {
		// A message this bridge cannot read is not the bridge's to fix: log it
		// and move past it, so one broken post does not stop the home.
		r.Log.Warn("bridge: unreadable message skipped", "subject", m.Subject, "error", err)
		return r.save(ctx, seq, mirror.Post{})
	}
	if md, err := m.Metadata(); err == nil {
		msg.At = md.Timestamp // the original's time for the id map (ADR-046)
	}
	return r.Mirror.Handle(ctx, channelID, parts[3], seq, msg)
}

// kind is the second token of a subject <prefix>.<kind>.<home>.<sender> of
// this home, "" for any other subject. It reads the subject by homeSubject,
// which also makes the consumer's filters the FilterCheck looks for.
func (r *Reader) kind(parts []string) string {
	if len(parts) != 4 || strings.Join(parts, ".") != homeSubject(r.Prefix, parts[1], r.Home, parts[3]) {
		return ""
	}
	return parts[1]
}

// person reads a person's event the bridge carried (RT-6.42 step 6): never
// mirrored back into Mattermost (the post is already there, point 17), only
// its stream sequence is remembered with its Mattermost post, so a person's
// reply or reaction can name its `root` or `ref`, and an agent's reply or
// reaction by that sequence lands on the person's post. A bound person's
// reaction that answers an ask is kept as their last answer to it, beside a
// console answer, and its removal clears it (RT-6.42 step 14).
func (r *Reader) person(ctx context.Context, m *nats.Msg, token string) error {
	seq := mustSeq(m)
	if done, err := r.handled(ctx, seq); err != nil || done {
		return err
	}
	var body struct {
		V      int    `json:"v"`
		Kind   string `json:"kind"`
		MM     string `json:"mm"`
		MMRoot string `json:"mm_root"`
		Text   string `json:"text"`
		Name   string `json:"name"`
		Emoji  string `json:"emoji"`
		Ref    uint64 `json:"ref"`
	}
	err := json.Unmarshal(m.Data, &body)
	if err == nil && body.V == 1 && reacted(body.Kind) && body.Ref > 0 && mmID.MatchString(body.MM) {
		if err := r.Mirror.ChatAnswer(ctx, token, body.Ref, body.MM, mirror.ChoiceOf(body.Emoji),
			body.Kind == "reaction"); err != nil {
			return err
		}
	}
	if err != nil || body.V != 1 || body.Kind != "post" ||
		!mmID.MatchString(body.MM) || (body.MMRoot != "" && !mmID.MatchString(body.MMRoot)) {
		// a reaction, or nothing the bridge wrote: only the position moves
		return r.save(ctx, seq, mirror.Post{})
	}
	// RT-6.36 step 10: the question an agent's next answer in the thread quotes
	r.Mirror.PersonPosted(body.MMRoot, body.MM, body.Name, body.Text)
	return r.save(ctx, seq, mirror.Post{ID: body.MM, RootID: body.MMRoot})
}

// reacted says a person's event kind is a reaction or its removal.
func reacted(kind string) bool { return kind == "reaction" || kind == "unreaction" }

// console hands a person's answer or text from the console to the mirror, which
// notes (RT-6.42 step 14) or copies (ADR-031 point 6) it in the ask's thread,
// with the stream's time.
func (r *Reader) console(ctx context.Context, m *nats.Msg, parts []string,
	channelID func(context.Context) (string, error)) error {
	post := r.Mirror.ConsoleAnswer
	if parts[1] == KindRemark {
		post = r.Mirror.ConsoleRemark
	}
	seq := mustSeq(m)
	if done, err := r.handled(ctx, seq); err != nil || done {
		return err
	}
	at := time.Now()
	if md, err := m.Metadata(); err == nil {
		at = md.Timestamp
	}
	return post(ctx, channelID, parts[3], seq, at, m.Data)
}

// handled says the home's position is at or past seq: a message delivered
// again (a restart, an ack that timed out) is done already.
func (r *Reader) handled(ctx context.Context, seq uint64) (bool, error) {
	pos, ok, err := r.Store.Position(ctx, r.Home)
	if err != nil {
		return false, err
	}
	return ok && seq <= pos, nil
}

// mmID is a Mattermost id: 26 characters of [a-z0-9].
var mmID = regexp.MustCompile(`^[a-z0-9]{26}$`)
