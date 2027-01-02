// Package store is the bridge's id map, its position per home and its reaction
// counts, in one JetStream KV bucket of the bus account: `pos.<home>` holds the
// last stream sequence that home's reader has handled, `p.<home>.<seq>` the
// Mattermost post a mirrored message became, `m.<home>.<post>` the way back
// from a Mattermost post to its stream sequence (the `root` and `ref` of a
// person's post or reaction, RT-6.42 step 5), `wm.<home>` the newest
// `create_at` of a person's post or reaction the bridge carried onto NATS (the
// catch-up's watermark, RT-6.42 step 1), and `r.<post>.<emoji>` how many
// agents reacted with that emoji (the bridge's bot holds one reaction per post
// and emoji), `j.<name>.<channel>` that an agent's bot was joined to a
// channel (#434) and `u.<name>` the readable usernames the bridge made for an
// agent's bot (#525, RT-6.44 steps 3 and 8), and `ans.<home>.<ask>.<token>`
// a person's last answer to an ask, from the console or the chat, and
// `fold.<home>` the answers counted beyond a person's notes of a minute
// (RT-6.42 step 14) and the console texts beyond their copies, and
// `rem.<home>.<ask>.<token>` the mark of a person's copied console texts on an
// ask (ADR-031). The keys of people's events it
// carried live in a bucket of their own with an age limit (Seen).
package store

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// KV is a Store over JetStream KV.
type KV struct {
	kv       jetstream.KeyValue
	maxBytes int64 // the bucket's max_bytes, -1 when it has no limit
}

// Open binds to the bucket the operator created (OperatorConfig), and refuses a
// bucket it cannot hold safe. The bridge's NATS user creates no stream: a
// stream's sources would let it read what it must not (a DM filter into its own
// bucket), so the bucket is not the bridge's to make.
//
// Nor may the bucket answer direct gets: a direct get returns a key's value as
// the request's reply payload, and the server checks a reply subject against no
// publish permission, so with direct get the credential could carry chosen
// bytes onto any subject — a forged post in another home, a forged attestation.
// Through the message-get API the same trick delivers wrapped JSON instead.
func Open(ctx context.Context, nc *nats.Conn, bucket string) (*KV, error) {
	kv, cfg, err := openBucket(ctx, nc, bucket, "services/bridge/internal/store/bucket.json", nil)
	if err != nil {
		return nil, err
	}
	return &KV{kv: kv, maxBytes: cfg.MaxBytes}, nil
}

// openBucket binds to an operator's bucket, refusing direct get and whatever else
// check says is unsafe.
func openBucket(ctx context.Context, nc *nats.Conn, bucket, file string,
	check func(jetstream.StreamConfig) error) (jetstream.KeyValue, jetstream.StreamConfig, error) {
	none := jetstream.StreamConfig{}
	js, err := jetstream.New(nc)
	if err != nil {
		return nil, none, fmt.Errorf("store: %w", err)
	}
	stream, err := js.Stream(ctx, "KV_"+bucket)
	if errors.Is(err, jetstream.ErrStreamNotFound) {
		return nil, none, fmt.Errorf("store: the bucket %q does not exist; the login service makes it from "+
			"0.120.0 (its JetStream user needs $JS.API.STREAM.CREATE.KV_%s), else the operator creates it "+
			"from %s (nats stream add --config %s): %w", bucket, bucket, file, file, err)
	}
	if err != nil {
		return nil, none, fmt.Errorf("store: %w", err)
	}
	info, err := stream.Info(ctx)
	if err != nil {
		return nil, none, fmt.Errorf("store: %w", err)
	}
	if info.Config.AllowDirect {
		return nil, none, fmt.Errorf("store: the bucket %q has direct get on; the operator creates it "+
			"from %s (allow_direct false), "+
			"since a direct get answers with a key's value onto a reply subject the server does not check",
			bucket, file)
	}
	if err := checkShape(bucket, info.Config); err != nil {
		return nil, none, fmt.Errorf("store: the bucket %q: %w; the operator creates it from %s", bucket, err, file)
	}
	if check != nil {
		if err := check(info.Config); err != nil {
			return nil, none, fmt.Errorf("store: the bucket %q: %w; the operator creates it from %s", bucket, err, file)
		}
	}
	kv, err := js.KeyValue(ctx, bucket)
	if err != nil {
		return nil, none, fmt.Errorf("store: %w", err)
	}
	return kv, info.Config, nil
}

// Position is the last stream sequence this home's reader has handled.
func (s *KV) Position(ctx context.Context, home string) (uint64, bool, error) {
	e, err := s.kv.Get(ctx, "pos."+home)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return 0, false, nil
	}
	if err != nil {
		return 0, false, err
	}
	n, err := strconv.ParseUint(string(e.Value()), 10, 64)
	if err != nil {
		return 0, false, fmt.Errorf("store: position %q: %w", e.Value(), err)
	}
	return n, true, nil
}

// Post finds the mirror of a message.
func (s *KV) Post(ctx context.Context, home string, seq uint64) (mirror.Post, bool, error) {
	e, err := s.kv.Get(ctx, postKey(home, seq))
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return mirror.Post{}, false, nil
	}
	if err != nil {
		return mirror.Post{}, false, err
	}
	var p mirror.Post
	if err := json.Unmarshal(e.Value(), &p); err != nil {
		return mirror.Post{}, false, fmt.Errorf("store: %s: %w", e.Key(), err)
	}
	return p, true, nil
}

// Save remembers a mirror and moves the home's position. A message that
// became a Mattermost post also gets the way back (Seq), written first, so a
// position never runs ahead of it. A reaction's entry (Reaction) holds the
// reacted post for the sequence but writes no way back: the post's own stays,
// so a person's reply or reaction on the copy names the post's sequence (#297).
func (s *KV) Save(ctx context.Context, home string, seq uint64, p mirror.Post) error {
	raw, err := json.Marshal(p)
	if err != nil {
		return err
	}
	if validKey(p.ID) && !p.Reaction {
		if _, err := s.kv.Put(ctx, "m."+home+"."+p.ID, []byte(strconv.FormatUint(seq, 10))); err != nil {
			return err
		}
	}
	if _, err := s.kv.Put(ctx, postKey(home, seq), raw); err != nil {
		return err
	}
	_, err = s.kv.Put(ctx, "pos."+home, []byte(strconv.FormatUint(seq, 10)))
	return err
}

// Seq is the stream sequence of the message a Mattermost post of this home
// mirrors or carries (RT-6.42 step 5: `root` and `ref`); false when the bridge
// does not know one.
func (s *KV) Seq(ctx context.Context, home, post string) (uint64, bool, error) {
	if !validKey(post) {
		return 0, false, nil
	}
	return s.uint(ctx, "m."+home+"."+post)
}

// Joined says whether a bot of name was joined to channel before, across
// restarts (#434): the bridge joins a bot once per channel, and a later read
// that finds it gone refuses instead of joining it again, so a person's
// removal stands. A key that is not one channel's token reads as not joined.
func (s *KV) Joined(ctx context.Context, name, channel string) (bool, error) {
	if !validKey(name) || !validKey(channel) {
		return false, nil
	}
	e, err := s.kv.Get(ctx, "j."+name+"."+channel)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return len(e.Value()) > 0, nil
}

// MarkJoined records that the bot of name was joined to channel. It is written
// after the join, so a failed join leaves no mark and the next read may try.
func (s *KV) MarkJoined(ctx context.Context, name, channel string) error {
	if !validKey(name) || !validKey(channel) {
		return fmt.Errorf("store: %q or %q is no channel token", name, channel)
	}
	_, err := s.kv.Put(ctx, "j."+name+"."+channel, []byte("1"))
	return err
}

// UnmarkJoined drops one join mark, for a join that failed after its mark was
// written (#434); the product of a bot that went keeps its marks, so a
// person's removal stands until a person adds the bot again.
func (s *KV) UnmarkJoined(ctx context.Context, name, channel string) error {
	if !validKey(name) || !validKey(channel) {
		return nil
	}
	return s.kv.Delete(ctx, "j."+name+"."+channel)
}

// UsernameForm is the Mattermost username form of an agent's bot, the bridge's
// own (agentbots' username, pinned equal by its test): what `u.<name>` holds.
const UsernameForm = `^[a-z][a-z0-9._-]{2,63}$`

// MaxMadeUsernames bounds `u.<name>`: a ninth username drops the oldest.
const MaxMadeUsernames = 8

// ErrBadUsernames is a `u.<name>` value that is not a JSON list of at most
// MaxMadeUsernames usernames of UsernameForm. Its error names the key, never
// the value.
var ErrBadUsernames = errors.New("holds no list of the bridge's usernames")

var usernameRE = regexp.MustCompile(UsernameForm)

// MadeUsernames are the readable usernames the bridge made (or found under the
// fresh alias) for the bot of the agent name, newest last (#525, RT-6.44 step
// 8): after a restart past the presence stream's age the sweep still knows its
// own readable bot by them. A name that is no key token holds none; a bad value
// is ErrBadUsernames, a read failure the store's error.
func (s *KV) MadeUsernames(ctx context.Context, name string) ([]string, error) {
	if !validKey(name) {
		return nil, nil
	}
	list, _, err := s.madeUsernames(ctx, "u."+name)
	return list, err
}

// RememberUsername adds a readable username of the agent name's bot to
// `u.<name>` (#525, RT-6.44 step 3): de-duplicated, newest last, the oldest
// dropped past MaxMadeUsernames. A bad stored value is replaced by a list of
// this one. The entry stays after a sweep: the agent's return needs it.
func (s *KV) RememberUsername(ctx context.Context, name, username string) error {
	if !validKey(name) || !usernameRE.MatchString(username) {
		return fmt.Errorf("store: %q is no key token, or its bot's username is off the form", name)
	}
	key := "u." + name
	for range 5 {
		list, rev, err := s.madeUsernames(ctx, key)
		if err != nil && !errors.Is(err, ErrBadUsernames) {
			return err
		}
		if n := len(list); n > 0 && list[n-1] == username {
			return nil // the newest already: no write
		}
		value, err := json.Marshal(withUsername(list, username))
		if err != nil {
			return err
		}
		if rev == 0 {
			_, err = s.kv.Create(ctx, key, value)
		} else {
			_, err = s.kv.Update(ctx, key, value, rev)
		}
		if err == nil || !isWrongSequence(err) && !errors.Is(err, jetstream.ErrKeyExists) {
			return err
		}
	}
	return jetstream.ErrKeyExists
}

// madeUsernames reads key's list and its revision (0 when there is none); a bad
// value gives ErrBadUsernames with the revision, so a write may replace it.
func (s *KV) madeUsernames(ctx context.Context, key string) ([]string, uint64, error) {
	e, err := s.kv.Get(ctx, key)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return nil, 0, nil
	}
	if err != nil {
		return nil, 0, err
	}
	var list []string
	if json.Unmarshal(e.Value(), &list) != nil || len(list) > MaxMadeUsernames ||
		slices.ContainsFunc(list, func(u string) bool { return !usernameRE.MatchString(u) }) {
		return nil, e.Revision(), fmt.Errorf("store: %s %w", key, ErrBadUsernames)
	}
	return list, e.Revision(), nil
}

// withUsername is list with username moved or added last, the oldest dropped
// past MaxMadeUsernames.
func withUsername(list []string, username string) []string {
	list = append(slices.DeleteFunc(slices.Clone(list), func(u string) bool { return u == username }), username)
	if len(list) > MaxMadeUsernames {
		list = list[len(list)-MaxMadeUsernames:]
	}
	return list
}

// Watermark is the newest `create_at` (ms) of a person's post or reaction this
// home carried onto NATS (RT-6.42 step 1); false before the first.
func (s *KV) Watermark(ctx context.Context, home string) (int64, bool, error) {
	n, ok, err := s.uint(ctx, "wm."+home)
	return int64(n), ok, err
}

// SetWatermark moves a home's watermark.
func (s *KV) SetWatermark(ctx context.Context, home string, ms int64) error {
	if ms < 0 {
		ms = 0
	}
	_, err := s.kv.Put(ctx, "wm."+home, []byte(strconv.FormatInt(ms, 10)))
	return err
}

// PDM reads one of the person-DM reader's keys (RT-6.67): `pdm.w.<agent>`, a
// bot's watermark, and `pdm.n.<agent>.<account>`, the last notice to a person.
func (s *KV) PDM(ctx context.Context, key string) ([]byte, bool, error) {
	if !pdmKey(key) {
		return nil, false, fmt.Errorf("store: %q is no person-DM key", key)
	}
	e, err := s.kv.Get(ctx, key)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return e.Value(), true, nil
}

// SetPDM writes one of the person-DM reader's keys.
func (s *KV) SetPDM(ctx context.Context, key string, value []byte) error {
	if !pdmKey(key) {
		return fmt.Errorf("store: %q is no person-DM key", key)
	}
	_, err := s.kv.Put(ctx, key, value)
	return err
}

// DeletePDM drops one of the person-DM reader's keys; a missing one is no error.
func (s *KV) DeletePDM(ctx context.Context, key string) error {
	if !pdmKey(key) {
		return fmt.Errorf("store: %q is no person-DM key", key)
	}
	err := s.kv.Delete(ctx, key)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return nil
	}
	return err
}

// DMFileKeep is how long a carried DM's file mark holds (RT-6.67 step 10).
const DMFileKeep = 14 * 24 * time.Hour

// dmFileIndex is the key listing the file marks and their times, so the sweep
// finds them without listing the bucket's keys (the bridge's NATS user may only
// get and put keys, ADR-014's rights).
const dmFileIndex = "pdm.ci"

// maxDMFileMarks bounds the index: a full one refuses a new mark (ErrDMFilesFull)
// and drops none before its 14 days.
var maxDMFileMarks = 8192

// ErrDMFilesFull refuses a mark while the index holds maxDMFileMarks.
var ErrDMFilesFull = errors.New("store: the index of the DM file marks is full")

// DMFileMark is the mark of a carried DM with files: the agent it was carried to,
// its DM and when.
type DMFileMark struct {
	Agent, Channel string
	At             time.Time
}

// MarkDMFile writes the mark `pdm.c.<post>` of a carried DM with files (RT-6.67
// step 10), and its entry in the index the sweep reads.
func (s *KV) MarkDMFile(ctx context.Context, post string, m DMFileMark) error {
	if !validKey(post) || !validKey(m.Agent) || !validKey(m.Channel) {
		return fmt.Errorf("store: %q, %q or %q is no key token", post, m.Agent, m.Channel)
	}
	index, err := s.dmFileIndex(ctx)
	if err != nil {
		return err
	}
	if _, ok := index[post]; !ok && len(index) >= maxDMFileMarks {
		return ErrDMFilesFull // nothing goes before its 14 days
	}
	value := m.Agent + " " + m.Channel + " " + strconv.FormatInt(m.At.UnixMilli(), 10)
	if _, err := s.kv.Put(ctx, "pdm.c."+post, []byte(value)); err != nil {
		return err
	}
	index[post] = m.At.UnixMilli()
	return s.putDMFileIndex(ctx, index)
}

// DMFile reads a carried DM's file mark; false when there is none.
func (s *KV) DMFile(ctx context.Context, post string) (DMFileMark, bool, error) {
	if !validKey(post) {
		return DMFileMark{}, false, nil
	}
	raw, ok, err := s.PDM(ctx, "pdm.c."+post)
	if err != nil || !ok {
		return DMFileMark{}, false, err
	}
	parts := strings.Split(string(raw), " ")
	if len(parts) != 3 {
		return DMFileMark{}, false, fmt.Errorf("store: pdm.c.%s %q", post, raw)
	}
	ms, err := strconv.ParseInt(parts[2], 10, 64)
	if err != nil {
		return DMFileMark{}, false, fmt.Errorf("store: pdm.c.%s %q: %w", post, raw, err)
	}
	return DMFileMark{Agent: parts[0], Channel: parts[1], At: time.UnixMilli(ms)}, true, nil
}

// SweepDMFiles deletes the file marks older than before and answers how many.
func (s *KV) SweepDMFiles(ctx context.Context, before time.Time) (int, error) {
	index, err := s.dmFileIndex(ctx)
	if err != nil {
		return 0, err
	}
	n := 0
	for post, at := range index {
		if at >= before.UnixMilli() {
			continue
		}
		if err := s.DeletePDM(ctx, "pdm.c."+post); err != nil {
			return n, err
		}
		delete(index, post)
		n++
	}
	if n == 0 {
		return 0, nil
	}
	return n, s.putDMFileIndex(ctx, index)
}

func (s *KV) dmFileIndex(ctx context.Context) (map[string]int64, error) {
	index := map[string]int64{}
	raw, ok, err := s.PDM(ctx, dmFileIndex)
	if err != nil || !ok {
		return index, err
	}
	if err := json.Unmarshal(raw, &index); err != nil {
		return map[string]int64{}, fmt.Errorf("store: %s: %w", dmFileIndex, err)
	}
	return index, nil
}

func (s *KV) putDMFileIndex(ctx context.Context, index map[string]int64) error {
	raw, err := json.Marshal(index)
	if err != nil {
		return err
	}
	return s.SetPDM(ctx, dmFileIndex, raw)
}

// pdmKey is "pdm." and then one to three tokens of validKey.
func pdmKey(key string) bool {
	rest, ok := strings.CutPrefix(key, "pdm.")
	if !ok {
		return false
	}
	parts := strings.Split(rest, ".")
	if len(parts) > 3 {
		return false
	}
	for _, p := range parts {
		if !validKey(p) {
			return false
		}
	}
	return true
}

func (s *KV) uint(ctx context.Context, key string) (uint64, bool, error) {
	e, err := s.kv.Get(ctx, key)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return 0, false, nil
	}
	if err != nil {
		return 0, false, err
	}
	n, err := strconv.ParseUint(string(e.Value()), 10, 64)
	if err != nil {
		return 0, false, fmt.Errorf("store: %s %q: %w", key, e.Value(), err)
	}
	return n, true, nil
}

// validKey is a Mattermost id or emoji name that is one KV key token.
func validKey(s string) bool {
	if s == "" || len(s) > 64 {
		return false
	}
	for _, r := range s {
		if !(r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || r == '_' || r == '-') {
			return false
		}
	}
	return true
}

// Reaction adds or removes one sender's reaction of a home's message (its
// stream sequence in decimal, or "m" and a Mattermost post id for a post
// named by its id, plan B piece 7: mirror.MMRef) and emoji, and returns how many senders reacted: the
// bridge's bot reacts on 1 and unreacts on 0. A sender reacting twice is one
// reaction, as on the bus, so a replay counts nothing.
func (s *KV) Reaction(ctx context.Context, home, ref, emoji, sender string, add bool) (int, error) {
	key := countKey(home, ref, emoji)
	for range 5 {
		senders, rev, err := s.reactionSenders(ctx, key)
		if err != nil {
			return 0, err
		}
		if add {
			senders[sender] = true
		} else {
			delete(senders, sender)
		}
		n := len(senders)
		if n == 0 {
			if rev == 0 {
				return 0, nil
			}
			done, err := s.reactionClear(ctx, key, rev)
			if err != nil {
				return 0, err
			}
			if done {
				return 0, nil
			}
			continue
		}
		done, err := s.reactionWrite(ctx, key, senders, rev)
		if err != nil {
			return 0, err
		}
		if done {
			return n, nil
		}
	}
	return 0, jetstream.ErrKeyExists
}

// reactionSenders reads a reaction's senders and the revision the value has,
// an empty set and 0 when the key is not there yet.
func (s *KV) reactionSenders(ctx context.Context, key string) (map[string]bool, uint64, error) {
	senders := map[string]bool{}
	e, err := s.kv.Get(ctx, key)
	switch {
	case errors.Is(err, jetstream.ErrKeyNotFound):
		return senders, 0, nil
	case err != nil:
		return nil, 0, err
	}
	if err := json.Unmarshal(e.Value(), &senders); err != nil {
		return nil, 0, fmt.Errorf("store: %s: %w", key, err)
	}
	return senders, e.Revision(), nil
}

// reactionClear removes a reaction's key at the revision read, false when the
// key moved on and the set is to be read again.
func (s *KV) reactionClear(ctx context.Context, key string, rev uint64) (bool, error) {
	err := s.kv.Delete(ctx, key, jetstream.LastRevision(rev))
	switch {
	case err == nil, errors.Is(err, jetstream.ErrKeyNotFound), errors.Is(err, jetstream.ErrKeyDeleted):
		return true, nil
	case isWrongSequence(err):
		return false, nil
	}
	return false, err
}

// reactionWrite keeps the senders under the key, creating it or updating it at
// the revision read, false when the key moved on and the set is to be read
// again.
func (s *KV) reactionWrite(ctx context.Context, key string, senders map[string]bool, rev uint64) (bool, error) {
	value, err := json.Marshal(senders)
	if err != nil {
		return false, err
	}
	if rev == 0 {
		_, err = s.kv.Create(ctx, key, value)
	} else {
		_, err = s.kv.Update(ctx, key, value, rev)
	}
	switch {
	case err == nil:
		return true, nil
	case isWrongSequence(err), errors.Is(err, jetstream.ErrKeyExists):
		return false, nil
	}
	return false, err
}

// ReactionSenders is the senders counted in the bridge bot's reaction emoji of
// a home's message (Reaction), sorted; none where nothing is recorded.
func (s *KV) ReactionSenders(ctx context.Context, home, ref, emoji string) ([]string, error) {
	key := countKey(home, ref, emoji)
	e, err := s.kv.Get(ctx, key)
	switch {
	case errors.Is(err, jetstream.ErrKeyNotFound):
		return nil, nil
	case err != nil:
		return nil, err
	}
	senders := map[string]bool{}
	if err := json.Unmarshal(e.Value(), &senders); err != nil {
		return nil, fmt.Errorf("store: %s: %w", key, err)
	}
	return slices.Sorted(maps.Keys(senders)), nil
}

func countKey(home, ref, emoji string) string {
	return "r." + home + "." + ref + "." + hex.EncodeToString([]byte(emoji))
}

// OwnReaction says whether sender's own bot holds its reaction of a home's
// message and emoji (RT-6.44): the removal goes to that bot, whatever state
// the bot is in by then.
func (s *KV) OwnReaction(ctx context.Context, home, ref, emoji, sender string) (bool, error) {
	_, err := s.kv.Get(ctx, ownKey(home, ref, emoji, sender))
	switch {
	case errors.Is(err, jetstream.ErrKeyNotFound):
		return false, nil
	case err != nil:
		return false, err
	}
	return true, nil
}

// SetOwnReaction records or clears sender's own bot's reaction.
func (s *KV) SetOwnReaction(ctx context.Context, home, ref, emoji, sender string, on bool) error {
	key := ownKey(home, ref, emoji, sender)
	if on {
		_, err := s.kv.Put(ctx, key, []byte("1"))
		return err
	}
	if err := s.kv.Delete(ctx, key); err != nil && !errors.Is(err, jetstream.ErrKeyNotFound) {
		return err
	}
	return nil
}

func ownKey(home, ref, emoji, sender string) string {
	return "o." + home + "." + ref + "." + hex.EncodeToString([]byte(emoji)) +
		"." + hex.EncodeToString([]byte(sender))
}

func isWrongSequence(err error) bool {
	var jsErr *jetstream.APIError
	if errors.As(err, &jsErr) {
		return jsErr.ErrorCode == jetstream.JSErrCodeStreamWrongLastSequence
	}
	return false
}

// Answer is the last answer of the person with the anchor token to the ask
// of a home (RT-6.42 step 14), false when none is kept.
func (s *KV) Answer(ctx context.Context, home string, ask uint64, token string) (mirror.Answer, bool, error) {
	return getJSON[mirror.Answer](ctx, s.kv, answerKey(home, ask, token))
}

// SetAnswer keeps a person's last answer to an ask, over the one before.
func (s *KV) SetAnswer(ctx context.Context, home string, ask uint64, token string, a mirror.Answer) error {
	return putJSON(ctx, s.kv, answerKey(home, ask, token), a)
}

// Remark is what the bridge keeps of one person's copied console texts on an
// ask of a home (rem.<home>.<ask>.<token>, ADR-031), false when none is kept.
func (s *KV) Remark(ctx context.Context, home string, ask uint64, token string) (mirror.RemarkMark, bool, error) {
	return getJSON[mirror.RemarkMark](ctx, s.kv, remarkMarkKey(home, ask, token))
}

// SetRemark keeps a person's mark of an ask, over the one before.
func (s *KV) SetRemark(ctx context.Context, home string, ask uint64, token string, r mirror.RemarkMark) error {
	return putJSON(ctx, s.kv, remarkMarkKey(home, ask, token), r)
}

func remarkMarkKey(home string, ask uint64, token string) string {
	return "rem." + strings.TrimPrefix(answerKey(home, ask, token), "ans.")
}

// getJSON reads a key's JSON value, false when the key is not there.
func getJSON[T any](ctx context.Context, kv jetstream.KeyValue, key string) (T, bool, error) {
	var v T
	e, err := kv.Get(ctx, key)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return v, false, nil
	}
	if err != nil {
		return v, false, err
	}
	if err := json.Unmarshal(e.Value(), &v); err != nil {
		var none T
		return none, false, fmt.Errorf("store: %s: %w", e.Key(), err)
	}
	return v, true, nil
}

func putJSON(ctx context.Context, kv jetstream.KeyValue, key string, v any) error {
	raw, err := json.Marshal(v)
	if err != nil {
		return err
	}
	_, err = kv.Put(ctx, key, raw)
	return err
}

// Folds is the home's console answers counted beyond a person's notes of a
// minute, not yet listed (RT-6.42 step 14): one key, fold.<home>.
func (s *KV) Folds(ctx context.Context, home string) (map[string]mirror.Fold, error) {
	e, err := s.kv.Get(ctx, "fold."+home)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return map[string]mirror.Fold{}, nil
	}
	if err != nil {
		return nil, err
	}
	out := map[string]mirror.Fold{}
	if err := json.Unmarshal(e.Value(), &out); err != nil {
		return nil, fmt.Errorf("store: %s: %w", e.Key(), err)
	}
	return out, nil
}

// SetFolds writes the home's counted answers whole; a write refused for its
// size is mirror.ErrFoldsTooBig.
func (s *KV) SetFolds(ctx context.Context, home string, f map[string]mirror.Fold) error {
	raw, err := json.Marshal(f)
	if err != nil {
		return err
	}
	_, err = s.kv.Put(ctx, "fold."+home, raw)
	if errors.Is(err, nats.ErrMaxPayload) || errors.Is(err, jetstream.ErrStreamMessageExceedsMaximum) {
		return fmt.Errorf("%w: %w", mirror.ErrFoldsTooBig, err)
	}
	return err
}

// answerKey is ans.<home>.<ask>.<the token in hex>: the token's "~" is no
// key character.
func answerKey(home string, ask uint64, token string) string {
	return "ans." + home + "." + strconv.FormatUint(ask, 10) + "." + hex.EncodeToString([]byte(token))
}

func postKey(home string, seq uint64) string {
	return "p." + home + "." + strconv.FormatUint(seq, 10)
}

// HomeNote reads the home's note; ok false when there is none.
func (s *KV) HomeNote(ctx context.Context, home string) (homes.Note, bool, error) {
	if !validKey(home) {
		return homes.Note{}, false, nil
	}
	e, err := s.kv.Get(ctx, "h."+home)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return homes.Note{}, false, nil
	}
	if err != nil {
		return homes.Note{}, false, err
	}
	var n homes.Note
	if err := json.Unmarshal(e.Value(), &n); err != nil {
		return homes.Note{}, false, fmt.Errorf("store: the note of %s: %w", home, err)
	}
	return n, true, nil
}

// SetHomeNote writes the home's note whole.
func (s *KV) SetHomeNote(ctx context.Context, home string, n homes.Note) error {
	if !validKey(home) {
		return fmt.Errorf("store: %q is no channel token", home)
	}
	b, err := json.Marshal(n)
	if err != nil {
		return err
	}
	_, err = s.kv.Put(ctx, "h."+home, b)
	return err
}

// checkShape refuses a bucket whose configuration lets its values travel past the bridge's
// rights or be changed from outside, whoever made it: a stream made before the bridge's start
// (by the operator, or by anyone with the right to create one) may carry what the files do
// not (0.120.0, since the login service makes the buckets too). It must hold exactly the
// bucket's own subjects, copy nothing from or to another stream, republish nothing onto a
// subject, rewrite no subject, and keep its keys' deletes denied.
func checkShape(bucket string, c jetstream.StreamConfig) error {
	switch {
	case len(c.Sources) > 0:
		return errors.New("it has sources")
	case c.Mirror != nil || c.MirrorDirect:
		return errors.New("it is a mirror")
	case c.RePublish != nil:
		return errors.New("it republishes its messages onto a subject")
	case c.SubjectTransform != nil:
		return errors.New("it transforms its subjects")
	case len(c.Subjects) != 1 || c.Subjects[0] != "$KV."+bucket+".>":
		return fmt.Errorf("its subjects are %v, not [$KV.%s.>]", c.Subjects, bucket)
	case !c.DenyDelete:
		return errors.New("deny_delete is off")
	}
	return nil
}
