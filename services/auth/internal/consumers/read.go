package consumers

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
)

// The console's read of a home's posts (#796, ADR-015's amendment of 2026-12-11, points 2 to 5):
// a person's credential holds no JetStream right at all, so the login service makes, per read,
// one short-lived consumer on BUS that delivers the home's posts onto a subject of that login
// alone. Only a member of the home may read — the admin route checks that at every read, on the
// directory, before this is called; this side checks that the login is a live login of the same
// person and bounds what the consumer does, so a captured console reads one home it already
// belongs to, for the length of one read, and never a direct message: no filter names them.

// The read's deliver subject is the person deliver subject with a token of its own:
// deliver.person.<login>.thread.<read>, the read's token fresh per read, so two reads of one
// login never mix ("Deliver", the what, is "thread": the ADR's word for the read).
const ReadDeliverWhat = "thread"

// ReadLife is how long the service lets a read's consumer live before it deletes it: a page
// reads by the count it is answered, a bound or this long, so the consumer ends with it.
const ReadLife = 10 * time.Second

// ReadInactiveThreshold is the backstop: JetStream removes the consumer when nobody listens
// on its deliver subject for this long, also when the service's own deletion went missing.
const ReadInactiveThreshold = 30 * time.Second

// ReadRateBits is the consumer's delivery rate: 1 MiB/s, so a read cannot pass the server's
// slow-consumer limit and drop the person's whole connection (ADR-015 point 4).
const ReadRateBits uint64 = 8 << 20

// ReadLatestGap is where a read of an agent's latest posts starts by default: this many
// sequence numbers before the stream's end. The console extends backwards read by read, from
// the answer's own numbers, until it has the ten it shows or the stream's first message.
const ReadLatestGap = 2000

// ReadMaxIds is how many single posts one read may name (an ask names few).
const ReadMaxIds = 16

// The three reads a page asks for (#796): one thread from its root, an agent's latest posts
// in its home, and single posts behind the ids an ask names.
const (
	ReadThread = "thread"
	ReadLatest = "latest"
	ReadIds    = "ids"
)

// ErrNoLogin: the login is not a live login of that person (no record, one that ran out, or
// another person's), so no read is made for it.
var ErrNoLogin = errors.New("consumers: no such login")

// ErrBadRead: what the read asks for is not valid.
var ErrBadRead = errors.New("consumers: the read is not valid")

// ReadWant names the posts of one home a read asks for. The home's form and the person's
// membership are the route's to check; the sequences are the console's, parsed from the post
// ids it holds (`n1:<home>:<seq>`), the home of every one of them the one it names in `Home`.
type ReadWant struct {
	Kind  string   // ReadThread, ReadLatest or ReadIds
	Home  string   // the home the posts stand in, and whose membership the route checked
	Agent string   // ReadLatest: the agent's name, its own subject `ch.<home>.<agent>`
	Root  uint64   // ReadThread: the root's sequence, where the read starts
	Start uint64   // ReadLatest: where to start; 0: ReadLatestGap before the stream's end
	Ids   []uint64 // ReadIds: the posts' sequences, one home, at most ReadMaxIds
}

// ReadMade answers a read: the token and deliver subject to listen on, how many messages
// wait on the consumer, and the stream's own first and last sequence, from which the console
// extends a read of an agent's latest posts backwards.
type ReadMade struct {
	Read    string
	Deliver string
	Pending uint64
	First   uint64
	Last    uint64
}

// PersonReadName is the login's one read consumer, on BUS. Service-side only: the console
// needs no name, it holds the token of the answer.
func PersonReadName(person, login string) string {
	return person + "_" + login + "_thread"
}

// readRecord is the login's own record as the read checks it (callout.PersonRecord, the two
// fields of it that decide: whose login it is and when it runs out).
type readRecord struct {
	V    int    `json:"v"`
	Name string `json:"name"`
	Exp  int64  `json:"exp"`
}

// EnsureRead makes the login's one read consumer on BUS and answers what to listen for: the
// consumer's deliver subject with a token fresh per read, the messages pending from where the
// read starts, and the stream's first and last sequence. It checks that the login is a live
// login of this person (its own record on PRESENCE, written at each issue), deletes the
// login's previous read consumer first — one read a login, whatever came of the last — and
// schedules this one's deletion after ReadLife; JetStream's inactivity threshold is the
// backstop. The emergency brake's sweep (#336) and a halt's or retirement's sweep
// (SweepChannel) find it by its metadata like any consumer of the person's.
func (m *Manager) EnsureRead(ctx context.Context, person, login string, id Identity, want ReadWant) (ReadMade, error) {
	start, filters, err := m.readWant(person, login, want)
	if err != nil {
		return ReadMade{}, err
	}
	if err := m.readLogin(ctx, person, login); err != nil {
		return ReadMade{}, err
	}
	defer m.lock("person\x00" + person)()
	name := PersonReadName(person, login)
	if err := m.dropPersonConsumer(ctx, BusStream, name, person); err != nil {
		return ReadMade{}, err
	}
	state, err := m.busState(ctx)
	if err != nil {
		return ReadMade{}, err
	}
	if want.Kind == ReadLatest && (want.Start == 0 || want.Start < state.First) {
		// where the latest read starts by default: the gap before the stream's end, never
		// before its first message (an unsigned step would run around the whole range)
		start = state.First
		if gap := uint64(ReadLatestGap); state.Last > gap {
			start = max(state.Last-gap+1, state.First)
		}
	}
	read, err := readToken()
	if err != nil {
		return ReadMade{}, err
	}
	cfg := &nats.ConsumerConfig{
		Durable: name, DeliverSubject: PersonDeliver(login, ReadDeliverWhat+"."+read),
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverByStartSequencePolicy, OptStartSeq: start,
		FilterSubjects: filters, InactiveThreshold: ReadInactiveThreshold, RateLimit: ReadRateBits,
		Metadata:      id.into(map[string]string{metaPerson: person, metaPersonLogin: login, metaChannels: want.Home}),
		MemoryStorage: true,
	}
	ci, err := m.js.AddConsumer(BusStream, cfg, nats.Context(ctx))
	if err != nil {
		return ReadMade{}, fmt.Errorf("consumer %s: %w", name, err)
	}
	m.after(ReadLife, func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := m.dropPersonConsumer(ctx, BusStream, name, person); err != nil {
			m.log.Warn("consumers", "event", "read consumer not deleted", "person", person, "consumer", name, "err", err)
		}
	})
	return ReadMade{Read: read, Deliver: cfg.DeliverSubject, Pending: ci.NumPending,
		First: state.First, Last: state.Last}, nil
}

// readWant checks what the read asks for and answers where it starts and what it filters: a
// thread and single posts read the home's own two subjects (`ch` and `hu`, never `dm`), the
// agent's latest posts its own one; the start is the root's, the smallest id's or the named
// sequence. The home and the agent are the store's forms; the ids' sequences are numbers.
func (m *Manager) readWant(person, login string, want ReadWant) (uint64, []string, error) {
	bad := func() (uint64, []string, error) { return 0, nil, ErrBadRead }
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) || !channelRE.MatchString(want.Home) {
		return bad()
	}
	switch want.Kind {
	case ReadThread:
		if want.Root == 0 {
			return bad()
		}
		return want.Root, []string{m.cfg.Bus + ".ch." + want.Home + ".*", m.cfg.Bus + ".hu." + want.Home + ".*"}, nil
	case ReadLatest:
		if !agentRE.MatchString(want.Agent) {
			return bad()
		}
		return want.Start, []string{m.cfg.Bus + ".ch." + want.Home + "." + want.Agent}, nil
	case ReadIds:
		if len(want.Ids) == 0 || len(want.Ids) > ReadMaxIds {
			return bad()
		}
		first := want.Ids[0]
		for _, s := range want.Ids {
			if s == 0 {
				return bad()
			}
			if s < first {
				first = s
			}
		}
		return first, []string{m.cfg.Bus + ".ch." + want.Home + ".*", m.cfg.Bus + ".hu." + want.Home + ".*"}, nil
	}
	return bad()
}

// readLogin checks that the login is a live login of this person: its own record on PRESENCE
// (PersonRecordSubject, written by the callout at each issue) names this person and has not
// run out. Nothing else says whose login it is: the name alone would read with another's
// consumer, and the record is the login's own word, never a request's.
func (m *Manager) readLogin(ctx context.Context, person, login string) error {
	var got struct {
		Message *struct {
			Data string `json:"data"` // base64, as the direct get answers it
		} `json:"message"`
	}
	err := m.api(ctx, "$JS.API.STREAM.MSG.GET."+PresenceStream,
		map[string]any{"last_by_subj": PersonRecordSubject(m.cfg.Presence, login)}, &got)
	switch {
	case isAPI(err, errMessageNotFound):
		return ErrNoLogin
	case err != nil:
		return err
	}
	if got.Message == nil {
		return ErrNoLogin
	}
	raw, err := base64.StdEncoding.DecodeString(got.Message.Data)
	if err != nil {
		return err
	}
	var r readRecord
	if err := json.Unmarshal(raw, &r); err != nil {
		return ErrNoLogin // a record that is not the callout's word is no login of anyone's
	}
	if r.V != 1 || r.Name != person || r.Exp <= m.cfg.Now().Unix() {
		return ErrNoLogin
	}
	return nil
}

// busState is the BUS stream's first and last sequence, the numbers a read of an agent's
// latest posts extends backwards from.
type busState struct {
	First uint64 `json:"first_seq"`
	Last  uint64 `json:"last_seq"`
}

func (m *Manager) busState(ctx context.Context) (busState, error) {
	var out struct {
		State busState `json:"state"`
	}
	if err := m.api(ctx, "$JS.API.STREAM.INFO."+BusStream, nil, &out); err != nil {
		return busState{}, fmt.Errorf("stream %s: %w", BusStream, err)
	}
	return out.State, nil
}

// after runs f later; tests shorten it (Config.AfterFunc).
func (m *Manager) after(d time.Duration, f func()) {
	if m.cfg.AfterFunc != nil {
		m.cfg.AfterFunc(d, f)
		return
	}
	time.AfterFunc(d, f)
}

// readToken is the read's own token on the deliver subject: sixteen of [a-z0-9], fresh per
// read, so the deliveries of no two reads mix on one login's subscription.
func readToken() (string, error) {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(b[:]), nil
}

// ParsePostId is a post id of the bus (`n1:<home>:<seq>`, never a Mattermost id) as the
// console's server hands it to the read: the home it stands in and its sequence in the BUS
// stream. ok is false for any other form; the id is never trusted beyond its form.
func ParsePostId(id string) (home string, seq uint64, ok bool) {
	id, n, found := strings.Cut(strings.TrimPrefix(id, "n1:"), ":")
	if !found || !channelRE.MatchString(id) || n == "" || len(n) > 18 {
		return "", 0, false
	}
	s, err := strconv.ParseUint(n, 10, 64)
	if err != nil || s == 0 {
		return "", 0, false
	}
	return id, s, true
}
