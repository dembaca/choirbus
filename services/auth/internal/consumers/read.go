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

// readSweepGrace is what the sweep adds to ReadLife before it takes a read's consumer: the
// timer's own term and its margin, so the sweep never ends a read whose deletion is still
// to come — it is the lost timer's backstop, not a second end beside it.
const readSweepGrace = 5 * time.Second

// ReadRateBits is the consumer's delivery rate: 1 MiB/s, so a read cannot pass the server's
// slow-consumer limit and drop the person's whole connection (ADR-015 point 4).
const ReadRateBits uint64 = 8 << 20

// ReadLatestGap is where the search for an agent's latest posts starts: this many sequence
// numbers before the stream's end. The service widens and narrows it from there (the search
// below), so a silent agent costs one read, not the console dozens that the rate limit
// refuses.
const ReadLatestGap = 2000

// ReadLatestWant is how many messages the search waits for: the console shows ten posts,
// but reactions run over the agent's own subject too and are dropped only after the read —
// so the window asks for clearly more than ten, or a pile of reactions would end it with
// less than one screen of posts.
const ReadLatestWant = 60

// ReadLatestMost is the most the search fetches back before it narrows its gap again, so
// a busy agent's read delivers a bounded window that fits the console's wait: a post is
// about 16 KiB on the wire at most, and at the consumer's rate of 1 MiB/s (ReadRateBits)
// four hundred of them arrive in about six seconds — inside the ten the console waits for
// a read (READ_WAIT_SEC there); twelve hundred would need about nineteen, and a "try
// again" would run into the same wall.
const ReadLatestMost = 400

// ReadLatestTries bounds the search: at most this many consumers, one at a time (a
// last remake of the best window may follow).
const ReadLatestTries = 24

// ReadLatestWiden is how the gap grows while too few posts wait: fourfold, so a silent
// agent's posts are reached in few attempts.
const ReadLatestWiden = 4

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
	Root  uint64   // ReadThread: the root's sequence
	Start uint64   // ReadThread: the cursor the last page ended with, the sequence this one delivers from; 0: the root; never before the root
	Ids   []uint64 // ReadIds: the posts' sequences, one home, at most ReadMaxIds
}

// ReadMade answers a read: the token and deliver subject to listen on and how many messages
// wait on the consumer. A thread's and single posts' answers name the stream's own first and
// last sequence too, for the page's cursor; an agent's latest does not — the service made the
// search itself, and the console reads what the one consumer delivers. That answer's
// Beginning says the window began at the stream's own first message, so nothing older
// exists: a list short of ten posts without it may be missing older ones, and the page
// says so.
type ReadMade struct {
	Read      string
	Deliver   string
	Pending   uint64
	First     uint64
	Last      uint64
	Beginning bool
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
// consumer's deliver subject with a token fresh per read, and the messages pending from
// where the read starts. It checks that the login is a live login of this person (its own
// record on PRESENCE, written at each issue), deletes the login's previous read consumer
// first — one read a login, whatever came of the last — and schedules this one's deletion
// after ReadLife, under the person's lock and only while the consumer is still this read's
// own; JetStream's inactivity threshold is the backstop, and the manager sweeps what
// outlives its timer, also past a restart (SweepReads). The emergency brake's sweep (#336)
// and a halt's or retirement's sweep (SweepChannel) find it by its metadata like any
// consumer of the person's.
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
	state, err := m.busState(ctx)
	if err != nil {
		return ReadMade{}, err
	}
	if want.Kind == ReadLatest {
		// the search for the agent's ten latest posts is the service's own: one read, not
		// the console's dozens that the rate limit would refuse
		return m.searchLatest(ctx, person, login, id, want, state)
	}
	if err := m.dropPersonConsumer(ctx, BusStream, name, person); err != nil {
		return ReadMade{}, err
	}
	ci, deliver, read, err := m.addRead(ctx, person, login, id, want, start, filters, name)
	if err != nil {
		return ReadMade{}, err
	}
	m.dropReadLater(person, name, deliver)
	return ReadMade{Read: read, Deliver: deliver, Pending: ci.NumPending,
		First: state.First, Last: state.Last}, nil
}

// addRead makes the login's read consumer on BUS as the read names it and answers its info,
// deliver subject and token.
func (m *Manager) addRead(ctx context.Context, person, login string, id Identity, want ReadWant,
	start uint64, filters []string, name string) (*nats.ConsumerInfo, string, string, error) {
	read, err := readToken()
	if err != nil {
		return nil, "", "", err
	}
	deliver := PersonDeliver(login, ReadDeliverWhat+"."+read)
	cfg := &nats.ConsumerConfig{
		Durable: name, DeliverSubject: deliver,
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverByStartSequencePolicy, OptStartSeq: start,
		FilterSubjects: filters, InactiveThreshold: ReadInactiveThreshold, RateLimit: ReadRateBits,
		Metadata:      id.into(map[string]string{metaPerson: person, metaPersonLogin: login, metaChannels: want.Home}),
		MemoryStorage: true,
	}
	ci, err := m.js.AddConsumer(BusStream, cfg, nats.Context(ctx))
	if err != nil {
		return nil, "", "", fmt.Errorf("consumer %s: %w", name, err)
	}
	return ci, deliver, read, nil
}

// searchLatest finds where a read of an agent's latest posts starts: it makes the login's
// read consumer again and again — a fresh token each time, one consumer at a time — and
// moves the start until the agent's own posts that wait on it are the ReadLatestWant the
// console shows, at most ReadLatestMost. The gap ReadLatestGap widens fourfold while too
// few wait; once a window held too many, the search halves between the widest gap that
// was too small and the narrowest that was too large, ReadLatestTries attempts at most,
// and at the end the smallest gap that held at least ReadLatestWant wins — an agent that
// posted much and has been silent for days is the search's normal case, not a corner. It
// is still one read: one consumer at a time, one answer, one of the rate's thirty. A
// search that ends halfway deletes the consumer of its last try like one that ends well.
func (m *Manager) searchLatest(ctx context.Context, person, login string, id Identity, want ReadWant,
	state busState) (ReadMade, error) {
	name := PersonReadName(person, login)
	filters := []string{m.cfg.Bus + ".ch." + want.Home + "." + want.Agent}
	gap := uint64(ReadLatestGap)
	var tooFew, tooMany uint64 // the widest gap with too few waiting, the narrowest with too many
	var best bestWindow
	var made ReadMade
	for try := 0; ; try++ {
		start := startOf(state, gap)
		if err := m.dropPersonConsumer(ctx, BusStream, name, person); err != nil {
			return m.halfwayRead(person, name, made, err)
		}
		ci, deliver, read, err := m.addRead(ctx, person, login, id, want, start, filters, name)
		if err != nil {
			return m.halfwayRead(person, name, made, err)
		}
		made = ReadMade{Read: read, Deliver: deliver, Pending: ci.NumPending, Beginning: start <= state.First}
		best.take(gap, start, ci.NumPending)
		switch {
		case windowHolds(ci.NumPending):
			m.dropReadLater(person, name, deliver)
			return made, nil // the window holds them
		case ci.NumPending > ReadLatestMost:
			tooMany = gap
			gap = narrowsTo(gap, tooFew)
		case start <= state.First:
			m.dropReadLater(person, name, deliver)
			return made, nil // the beginning is reached
		default:
			tooFew = gap
			gap = widensTo(gap, tooFew, tooMany)
		}
		if try+1 >= ReadLatestTries {
			break
		}
	}
	// the attempts ran out: the smallest gap that held at least ReadLatestWant wins, and the
	// last attempt may be a narrow one without them
	if best.gap != 0 {
		remade, err := m.remakeBest(ctx, person, login, id, want, filters, name, best.start)
		if err != nil {
			return m.halfwayRead(person, name, made, err)
		}
		made = remade
		made.Beginning = best.start <= state.First
	}
	m.dropReadLater(person, name, made.Deliver)
	return made, nil
}

// bestWindow is the search's smallest gap that held at least ReadLatestWant and
// where it started: the window the attempts fall back to when none held them.
type bestWindow struct {
	gap, start uint64
}

// take keeps the window a try read when it held at least ReadLatestWant and is the
// smallest such gap so far.
func (b *bestWindow) take(gap, start, pending uint64) {
	if pending >= ReadLatestWant && (b.gap == 0 || gap < b.gap) {
		b.gap, b.start = gap, start // the smallest gap with at least ten
	}
}

// windowHolds says the window holds the posts to show: at least ReadLatestWant wait
// on it, no more than ReadLatestMost.
func windowHolds(pending uint64) bool {
	return pending >= ReadLatestWant && pending <= ReadLatestMost
}

// startOf is where a window of the gap starts: this many sequences before the
// stream's end, never before its first.
func startOf(state busState, gap uint64) uint64 {
	if state.Last > gap {
		return max(state.Last-gap+1, state.First)
	}
	return state.First
}

// narrowsTo is the search's next gap once a window held too many: half between the
// widest gap that held too few and this one's, or half of this one's while none held
// too few yet — never below one.
func narrowsTo(gap, tooFew uint64) uint64 {
	if tooFew == 0 {
		return max(gap/2, 1)
	}
	return max((tooFew+gap)/2, 1)
}

// widensTo is the search's next gap once a window held too few: this one fourfold
// while no window held too many yet, else half between this one's and the narrowest
// that held too many — never below one.
func widensTo(gap, tooFew, tooMany uint64) uint64 {
	if tooMany == 0 {
		return gap * ReadLatestWiden
	}
	return max((tooFew+tooMany)/2, 1)
}

// remakeBest makes the read's consumer again at the smallest gap that held at least
// ReadLatestWant, the best window the attempts found.
func (m *Manager) remakeBest(ctx context.Context, person, login string, id Identity, want ReadWant,
	filters []string, name string, bestStart uint64) (ReadMade, error) {
	if err := m.dropPersonConsumer(ctx, BusStream, name, person); err != nil {
		return ReadMade{}, err
	}
	ci, deliver, read, err := m.addRead(ctx, person, login, id, want, bestStart, filters, name)
	if err != nil {
		return ReadMade{}, err
	}
	return ReadMade{Read: read, Deliver: deliver, Pending: ci.NumPending}, nil
}

// halfwayRead is the search's way out on an error of its own tries: the consumer of
// the try it last made is scheduled like one that ends well, never left to the
// inactivity alone.
func (m *Manager) halfwayRead(person, name string, made ReadMade, err error) (ReadMade, error) {
	if made.Deliver != "" {
		m.dropReadLater(person, name, made.Deliver)
	}
	return ReadMade{}, err
}

// dropReadLater deletes the login's read consumer after ReadLife — under the person's lock,
// and only while the consumer is still this read's own: the login's next read reuses the name
// with a deliver subject of its own, and the old timer must not end the next one's read.
func (m *Manager) dropReadLater(person, name, deliver string) {
	m.after(ReadLife, func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		unlock := m.lock("person\x00" + person)
		defer unlock()
		ci, err := m.info(ctx, BusStream, name)
		if err != nil || ci == nil || ci.Config.DeliverSubject != deliver {
			return // gone, or the login's next read's own
		}
		if err := m.dropPersonConsumer(ctx, BusStream, name, person); err != nil {
			m.log.Warn("consumers", "event", "read consumer not deleted", "person", person, "consumer", name, "err", err)
		}
	})
}

// SweepReads deletes every read consumer on BUS that has stood beyond its read: the
// deletion after ReadLife runs by a timer in this process alone, so a restart within it
// loses the timer, and a failed delete is only logged. The manager runs this sweep at
// its start and with every look at the brake (WatchBrake), so a read always ends — but
// as the lost timer's backstop, not a second end beside it: each candidate is taken
// under its person's lock, only when it is still the consumer the sweep saw and older
// than ReadLife and five more seconds after it was made (dropReadSwept), so a read
// still running keeps its consumer, and the login's next read of the same name is
// never the old one's to end. A read's consumer is a person's with the read's own name
// (PersonReadName's `_thread` end), never an agent's.
func (m *Manager) SweepReads(ctx context.Context) error {
	cis, err := m.list(ctx, BusStream)
	if isAPI(err, errStreamNotFound) { // a stream not made (yet) holds no consumer
		return nil
	}
	if err != nil {
		return fmt.Errorf("stream %s: %w", BusStream, err)
	}
	var errs []error
	for _, ci := range cis {
		md := ci.Config.Metadata
		if md[metaPerson] == "" || md[metaAgent] != "" || !strings.HasSuffix(ci.Name, "_thread") {
			continue
		}
		gone, err := m.dropReadSwept(ctx, ci, true, "")
		if err != nil {
			errs = append(errs, err)
			continue
		}
		if gone {
			m.log.Info("consumers", "event", "removed", "person", md[metaPerson], "consumer", ci.Name,
				"reason", "the read ended", "by", "read")
		}
	}
	return errors.Join(errs...)
}

// dropReadSwept deletes a read consumer a sweep has chosen, under its person's lock:
// it reads the consumer again — the login's next read may have re-made the name — and
// deletes it only when it is still the one the sweep saw (stillTheRead) and, when
// past is true, only when it has stood past its read's life (pastItsRead), so a read
// still running keeps its consumer, whatever this process's clock says. It answers
// whether the consumer was deleted; the sweep goes on to the next one when it was
// not.
func (m *Manager) dropReadSwept(ctx context.Context, ci *nats.ConsumerInfo, past bool, channel string) (bool, error) {
	person := ci.Config.Metadata[metaPerson]
	unlock, err := m.lockCtx(ctx, "person\x00"+person)
	if err != nil {
		return false, fmt.Errorf("%w: %w", errLockBusy, err)
	}
	defer unlock()
	again, err := m.info(ctx, BusStream, ci.Name)
	if err != nil || again == nil {
		return false, err // gone
	}
	if !stillTheRead(again, ci, channel) {
		return false, nil // the login's next read's own, or another home's
	}
	if past && !pastItsRead(again) {
		return false, nil // its read may still run; the timer after ReadLife ends it
	}
	if err := m.dropPersonConsumer(ctx, BusStream, ci.Name, person); err != nil {
		return false, err
	}
	return true, nil
}

// stillTheRead says the consumer read again is still the one the sweep chose: a
// closed home's sweep knows it by the home in its metadata — the next read of the
// name may be another home's, and what the sweep saw must not end it — the reads'
// own by its deliver subject.
func stillTheRead(again *consumerInfo, ci *nats.ConsumerInfo, channel string) bool {
	if channel != "" {
		return again.Config.Metadata[metaChannels] == channel
	}
	return again.Config.DeliverSubject == ci.Config.DeliverSubject
}

// pastItsRead says the consumer has stood past its read's life: older than ReadLife
// and readSweepGrace after it was made, both ends of the age from the same answer,
// the server's clock alone.
func pastItsRead(again *consumerInfo) bool {
	return again.Ts.Sub(again.Created) >= ReadLife+readSweepGrace
}

// readWant checks what the read asks for and answers where it starts and what it filters: a
// thread and single posts read the home's own two subjects (`ch` and `hu`, never `dm`), the
// agent's latest posts its own one; a thread starts at its cursor — never before the root —
// the single posts at their smallest id's sequence. The home and the agent are the store's
// forms; the ids' sequences are numbers.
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
		return max(want.Start, want.Root), []string{m.cfg.Bus + ".ch." + want.Home + ".*", m.cfg.Bus + ".hu." + want.Home + ".*"}, nil
	case ReadLatest:
		if !agentRE.MatchString(want.Agent) || want.Start != 0 { // start is a thread's cursor
			return bad()
		}
		return 0, []string{m.cfg.Bus + ".ch." + want.Home + "." + want.Agent}, nil
	case ReadIds:
		return m.wantIds(want)
	}
	return bad()
}

// wantIds is the single-posts read's start and filters: the smallest id's sequence —
// the read delivers from it, whatever order the console named them in — never a zero
// id, never more than ReadMaxIds of them.
func (m *Manager) wantIds(want ReadWant) (uint64, []string, error) {
	if want.Start != 0 || len(want.Ids) == 0 || len(want.Ids) > ReadMaxIds {
		return 0, nil, ErrBadRead
	}
	first := want.Ids[0]
	for _, s := range want.Ids {
		if s == 0 {
			return 0, nil, ErrBadRead
		}
		if s < first {
			first = s
		}
	}
	return first, []string{m.cfg.Bus + ".ch." + want.Home + ".*", m.cfg.Bus + ".hu." + want.Home + ".*"}, nil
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

// ParsePostId is a post id of the bus (`n1:<home>:<seq>`, never a Mattermost id, never a form
// without the `n1:`) as the console's server hands it to the read: the home it stands in and
// its sequence in the BUS stream. ok is false for any other form; the id is never trusted
// beyond its form.
func ParsePostId(id string) (home string, seq uint64, ok bool) {
	rest, has := strings.CutPrefix(id, "n1:")
	if !has {
		return "", 0, false
	}
	rest, n, found := strings.Cut(rest, ":")
	if !found || !channelRE.MatchString(rest) || n == "" || len(n) > 18 {
		return "", 0, false
	}
	s, err := strconv.ParseUint(n, 10, 64)
	if err != nil || s == 0 {
		return "", 0, false
	}
	return rest, s, true
}
