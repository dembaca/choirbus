package persondm

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
	"github.com/nats-io/nats.go"
)

var quiet = slog.New(slog.NewTextHandler(io.Discard, nil))

// id is a Mattermost id of 26 characters from a short name.
func id(s string) string { return (s + strings.Repeat("0", 26))[:26] }

var (
	botMe   = id("botagent")
	alice   = id("alice")    // the owner
	carol   = id("carol")    // a member of the home
	eve     = id("eve")      // a stranger, bound to a person
	creator = id("creator")  // the admin account that made the bot
	other   = id("otherbot") // another agent's bot
	dmA     = id("dmalice")
	dmC     = id("dmcarol")
	dmE     = id("dmeve")
	dmMade  = id("dmcreator")
	t0      = time.Date(2026, 12, 27, 10, 0, 0, 0, time.UTC)
)

const agent = "agent-a"

// clock is the tests' fake clock; Sleep moves it.
type clock struct {
	mu  sync.Mutex
	now time.Time
}

func (c *clock) Now() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.now }
func (c *clock) add(d time.Duration) {
	c.mu.Lock()
	c.now = c.now.Add(d)
	c.mu.Unlock()
}
func (c *clock) Sleep(_ context.Context, d time.Duration) { c.add(d) }

type created struct {
	channel, text, root string
	props               map[string]any
	at                  time.Time
}

// fakeBot is one agent's bot in Mattermost.
type fakeBot struct {
	mu          sync.Mutex
	c           *clock
	me          string
	channels    []mm.Channel
	posts       map[string][]mm.Post // channel -> posts
	byID        map[string]mm.Post
	users       map[string]mm.User
	created     []created
	requests    []time.Time // MyChannels and PostsSince
	listErr     error
	onSince     func(ch string)  // run once at a PostsSince, then cleared
	skew        time.Duration    // Mattermost's clock less the bridge's
	sinceErr    map[string]error // PostsSince's answer per channel
	createErr   error            // CreateQuiet's answer once
	createFail  error            // CreateQuiet's answer every time
	createTries int              // CreateQuiet calls
	meAt        []time.Time      // Me calls
	timeErr     error            // ServerTime's answer once
	rootReads   int              // PostByID calls
}

func newBot(c *clock) *fakeBot {
	return &fakeBot{c: c, me: botMe, posts: map[string][]mm.Post{}, byID: map[string]mm.Post{},
		users: map[string]mm.User{
			alice: {ID: alice, Username: "alice"}, carol: {ID: carol, Username: "carol"},
			eve: {ID: eve, Username: "eve"}, creator: {ID: creator, Username: "bus-admin"},
			other: {ID: other, Username: "bb-other", IsBot: true}, botMe: {ID: botMe, Username: "bb-agent-a", IsBot: true}}}
}

func (b *fakeBot) Me(context.Context) (string, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.meAt = append(b.meAt, b.c.Now())
	return b.me, nil
}
func (b *fakeBot) ServerTime(context.Context) (int64, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if err := b.timeErr; err != nil {
		b.timeErr = nil
		return 0, err
	}
	return b.c.Now().Add(b.skew).UnixMilli(), nil
}
func (b *fakeBot) MyChannels(context.Context) ([]mm.Channel, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.requests = append(b.requests, b.c.Now())
	if b.listErr != nil {
		err := b.listErr
		b.listErr = nil
		return nil, err
	}
	return append([]mm.Channel(nil), b.channels...), nil
}
func (b *fakeBot) PostsSince(_ context.Context, ch string, since int64) ([]mm.Post, error) {
	b.mu.Lock()
	hook := b.onSince
	b.onSince = nil
	b.mu.Unlock()
	if hook != nil {
		hook(ch)
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.requests = append(b.requests, b.c.Now())
	if err := b.sinceErr[ch]; err != nil {
		return nil, err
	}
	var out []mm.Post
	for _, p := range b.posts[ch] {
		if p.CreateAt > since || p.UpdateAt > since {
			out = append(out, p)
		}
	}
	return out, nil
}
func (b *fakeBot) PostByID(_ context.Context, pid string) (mm.Post, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.rootReads++
	p, ok := b.byID[pid]
	if !ok {
		return mm.Post{}, &mm.StatusError{Status: http.StatusNotFound, Err: errors.New("404")}
	}
	return p, nil
}
func (b *fakeBot) GetUser(_ context.Context, uid string) (mm.User, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	u, ok := b.users[uid]
	if !ok {
		return mm.User{}, &mm.StatusError{Status: http.StatusNotFound, Err: errors.New("404")}
	}
	return u, nil
}
func (b *fakeBot) CreateQuiet(_ context.Context, ch, text, root string, props map[string]any) (string, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.createTries++
	if err := b.createErr; err != nil {
		b.createErr = nil
		return "", err
	}
	if err := b.createFail; err != nil {
		return "", err
	}
	b.created = append(b.created, created{ch, text, root, props, b.c.Now()})
	pid := id(fmt.Sprintf("notice%d", len(b.created)))
	b.byID[pid] = mm.Post{ID: pid, UserID: b.me, ChannelID: ch, Props: props, CreateAt: b.c.Now().UnixMilli()}
	return pid, nil
}

// write is a post in a DM, at the clock's now plus offset.
func (b *fakeBot) write(ch, user, text string, at time.Time) mm.Post {
	b.mu.Lock()
	defer b.mu.Unlock()
	n := 0
	for _, ps := range b.posts {
		n += len(ps)
	}
	p := mm.Post{ID: id(fmt.Sprintf("p%05d%s", n, ch[:8])), UserID: user, ChannelID: ch, Message: text,
		CreateAt: at.UnixMilli(), UpdateAt: at.UnixMilli()}
	b.posts[ch] = append(b.posts[ch], p)
	b.byID[p.ID] = p
	b.touch(ch, p.CreateAt)
	return p
}

func (b *fakeBot) add(p mm.Post) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.posts[p.ChannelID] = append(b.posts[p.ChannelID], p)
	b.byID[p.ID] = p
	b.touch(p.ChannelID, p.CreateAt)
}

func (b *fakeBot) touch(ch string, at int64) {
	for i := range b.channels {
		if b.channels[i].ID == ch {
			b.channels[i].LastPostAt = max(b.channels[i].LastPostAt, at)
			return
		}
	}
	b.channels = append(b.channels, mm.Channel{ID: ch, Type: "D", LastPostAt: at})
}

func (b *fakeBot) texts() []string {
	b.mu.Lock()
	defer b.mu.Unlock()
	var out []string
	for _, c := range b.created {
		out = append(out, c.text)
	}
	return out
}

type fakeBots struct {
	mu      sync.Mutex
	bots    map[string]Bot
	err     error
	asks    int
	forgot  []string
	given   map[string]Bot
	enabled []string        // what Enabled lists
	costly  map[string]bool // agents whose refusal costs a request
	before  func()          // run at each Reader's start
	after   func()          // run at each Reader's end
}

func (f *fakeBots) Enabled(ctx context.Context) ([]string, error) {
	mm.Throttle(ctx) // one list
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.enabled...), nil
}

func (f *fakeBots) Forget(a string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.forgot = append(f.forgot, a)
	delete(f.given, a)
}

// fakeReaderRequests is what the fake's Reader charges for a bot it finds or
// fails to: an agent it holds no bot for costs no request (as a refusal from the
// bridge's own records), a costly one a request.
const fakeReaderRequests = 4

func (f *fakeBots) Reader(ctx context.Context, a string) (Bot, error) {
	if f.before != nil {
		f.before()
	}
	b, k, err := f.reader(a)
	for range k {
		mm.Throttle(ctx)
	}
	if f.after != nil {
		f.after()
	}
	return b, err
}

func (f *fakeBots) reader(a string) (Bot, int, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.asks++
	if f.costly[a] {
		return nil, 1, ErrNoBot // a refusal Mattermost was asked for
	}
	if f.err != nil {
		return nil, fakeReaderRequests, f.err
	}
	b, ok := f.bots[a]
	if !ok {
		return nil, 0, ErrNoBot
	}
	if f.given == nil {
		f.given = map[string]Bot{}
	}
	if f.given[a] == b {
		return b, 0, nil // a client held: no request
	}
	f.given[a] = b
	return b, fakeReaderRequests, nil
}

type fakeProver struct {
	anchors map[string]string
	calls   int
	cached  []bool
	err     error                // answered once
	always  map[string]error     // answered for this account, every time
	onCall  func(account string) // run at each call
}

func (p *fakeProver) AnchorOf(_ context.Context, account string, cached bool) (string, error) {
	if p.onCall != nil {
		p.onCall(account)
	}
	if err := p.err; err != nil {
		p.err = nil
		return "", err
	}
	if err := p.always[account]; err != nil {
		return "", err
	}
	p.calls++
	p.cached = append(p.cached, cached)
	return p.anchors[account], nil
}

type fakeClaims map[string]bool

func (f fakeClaims) Claims(_ string, p mm.Post) bool { return f[p.ID] }

// Carried reads the key "carried <post>": a post a prompt's poll carried.
func (f fakeClaims) Carried(_ string, p mm.Post) bool { return f["carried "+p.ID] }

type fakePresence struct {
	mu     sync.Mutex
	c      *clock
	by     map[string]presence.Info
	unread bool
}

func (p *fakePresence) Get(n string) (presence.Info, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	i, ok := p.by[n]
	return i, ok
}
func (p *fakePresence) Names() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	var out []string
	for n := range p.by {
		out = append(out, n)
	}
	return out
}
func (p *fakePresence) ServerNow() time.Time { return p.c.Now() }
func (p *fakePresence) PresencesRead() bool  { return !p.unread }
func (p *fakePresence) set(n string, i presence.Info) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.by[n] = i
}

type fakeAttest struct {
	by     map[string]presence.Attestation
	unread bool
}

func (a *fakeAttest) Get(n string) (presence.Attestation, bool)  { v, ok := a.by[n]; return v, ok }
func (a *fakeAttest) Last(n string) (presence.Attestation, bool) { v, ok := a.by[n]; return v, ok }
func (a *fakeAttest) Read() bool                                 { return !a.unread }

type fakeMembers struct {
	in    map[string]bool
	err   error
	calls int
}

func (m *fakeMembers) Member(_ context.Context, ch, u string) (bool, error) {
	m.calls++
	return m.in[ch+"/"+u], m.err
}

type fakeHomes struct {
	err       error
	notCaught bool // the homes not read to their end yet
}

func (f *fakeHomes) CaughtUp() bool { return !f.notCaught }

func (f *fakeHomes) ChannelID(_ context.Context, name string) (string, error) {
	if f.err != nil {
		return "", f.err
	}
	return "chan-" + name, nil
}

type published struct {
	subject string
	body    map[string]any
	header  nats.Header
}

type fakePub struct {
	mu   sync.Mutex
	got  []published
	fail error // every Publish's answer
}

func (f *fakePub) Publish(subject string, data []byte) error {
	return f.PublishMsg(&nats.Msg{Subject: subject, Data: data})
}

func (f *fakePub) PublishMsg(msg *nats.Msg) error {
	subject, data := msg.Subject, msg.Data
	var m map[string]any
	if err := json.Unmarshal(data, &m); err != nil {
		return err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.fail != nil {
		return f.fail
	}
	f.got = append(f.got, published{subject, m, msg.Header})
	return nil
}
func (f *fakePub) n() int { f.mu.Lock(); defer f.mu.Unlock(); return len(f.got) }

type fakeKV struct {
	mu         sync.Mutex
	m          map[string][]byte
	refuse     bool // every write fails, as a full bucket
	files      map[string]store.DMFileMark
	failFiles  bool
	fullFiles  bool
	failPrefix string // writes of keys with this prefix fail
	sweeps     []time.Time
}

func (k *fakeKV) MarkDMFile(_ context.Context, post string, m store.DMFileMark) error {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.failFiles {
		return errors.New("maximum bytes exceeded")
	}
	if k.fullFiles {
		return store.ErrDMFilesFull
	}
	if k.files == nil {
		k.files = map[string]store.DMFileMark{}
	}
	k.files[post] = m
	return nil
}

func (k *fakeKV) SweepDMFiles(_ context.Context, before time.Time) (int, error) {
	k.mu.Lock()
	defer k.mu.Unlock()
	k.sweeps = append(k.sweeps, before)
	n := 0
	for p, m := range k.files {
		if m.At.Before(before) {
			delete(k.files, p)
			n++
		}
	}
	return n, nil
}

func (k *fakeKV) PDM(_ context.Context, key string) ([]byte, bool, error) {
	k.mu.Lock()
	defer k.mu.Unlock()
	v, ok := k.m[key]
	return v, ok, nil
}
func (k *fakeKV) SetPDM(_ context.Context, key string, v []byte) error {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.failPrefix != "" && strings.HasPrefix(key, k.failPrefix) {
		return errors.New("bucket refused the write")
	}
	if k.refuse && strings.HasPrefix(key, "pdm.n.") {
		return errors.New("maximum bytes exceeded")
	}
	k.m[key] = v
	return nil
}
func (k *fakeKV) DeletePDM(_ context.Context, key string) error {
	k.mu.Lock()
	defer k.mu.Unlock()
	delete(k.m, key)
	return nil
}

type fakeSeen struct {
	mu        sync.Mutex
	m         map[string]string
	fail      bool
	toldErr   error                // EditedTold's answer while set
	failTold  bool                 // MarkEditedTold refuses
	toldReads int                  // EditedTold calls
	c         *clock               // with ttl: the bucket's max age
	ttl       time.Duration        // 0: keys live for ever
	at        map[string]time.Time // when each key was written
}

func (s *fakeSeen) DMPost(_ context.Context, p string) (string, bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ttl > 0 && s.c.Now().Sub(s.at[p]) > s.ttl {
		return "", false, nil
	}
	v, ok := s.m[p]
	return v, ok, nil
}
func (s *fakeSeen) MarkDMPost(_ context.Context, p, v string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.fail {
		return errors.New("seen bucket down")
	}
	if s.c != nil {
		if s.at == nil {
			s.at = map[string]time.Time{}
		}
		s.at[p] = s.c.Now()
	}
	s.m[p] = v
	return nil
}

// editedKey is store.Seen's key of the line on a yes from an edited post.
func editedKey(post string, editAt int64) string { return fmt.Sprintf("e.%s.%d", post, editAt) }

func (s *fakeSeen) EditedTold(_ context.Context, post string, editAt int64) (bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.toldReads++
	if s.toldErr != nil {
		return false, s.toldErr
	}
	_, ok := s.m[editedKey(post, editAt)]
	return ok, nil
}
func (s *fakeSeen) MarkEditedTold(_ context.Context, post string, editAt int64) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.failTold {
		return errors.New("seen bucket down")
	}
	s.m[editedKey(post, editAt)] = "1"
	return nil
}

func (s *fakeSeen) has(key string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	_, ok := s.m[key]
	return ok
}

type logs struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *logs) Write(p []byte) (int, error) { l.mu.Lock(); defer l.mu.Unlock(); return l.b.Write(p) }
func (l *logs) count(s string) int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return strings.Count(l.b.String(), s)
}

// rig is one reader over one agent's bot: alice its owner, carol a home member,
// eve a stranger; the agent's presence fresh and with person_dm.
type rig struct {
	c       *clock
	bot     *fakeBot
	bots    *fakeBots
	prover  *fakeProver
	pres    *fakePresence
	att     *fakeAttest
	members *fakeMembers
	pub     *fakePub
	kv      *fakeKV
	seen    *fakeSeen
	claims  fakeClaims
	homes   *fakeHomes
	logs    *logs
	h       *Handler
}

func newRig(t *testing.T) *rig {
	t.Helper()
	c := &clock{now: t0}
	r := &rig{c: c, bot: newBot(c), prover: &fakeProver{anchors: map[string]string{alice: "alice", carol: "carol", eve: "eve"}},
		pres:    &fakePresence{c: c, by: map[string]presence.Info{}},
		att:     &fakeAttest{by: map[string]presence.Attestation{agent: {Owner: "alice", Home: "home", HasHome: true}}},
		members: &fakeMembers{in: map[string]bool{"chan-home/" + carol: true}},
		pub:     &fakePub{}, kv: &fakeKV{m: map[string][]byte{}}, seen: &fakeSeen{m: map[string]string{}},
		claims: fakeClaims{}, homes: &fakeHomes{}, logs: &logs{}}
	r.bots = &fakeBots{bots: map[string]Bot{agent: r.bot}}
	r.fresh(agent)
	r.h = r.handler()
	return r
}

// handler is a new reader over the rig's world: a restart keeps the buckets, and
// the line on an edited yes starts with a new Teller over the same seen bucket.
func (r *rig) handler() *Handler {
	return &Handler{Log: slog.New(slog.NewTextHandler(r.logs, nil)), Bots: r.bots, Prover: r.prover, Claims: r.claims,
		Edited:   &permission.Teller{Told: r.seen, Log: quiet},
		Presence: r.pres, Attest: r.att, Members: r.members, Homes: r.homes, Publisher: r.pub,
		State: r.kv, Seen: r.seen, BusPrefix: "bus", PropsPrefix: "cb_", Keep: 24 * time.Hour,
		Now: r.c.Now, Sleep: r.c.Sleep}
}

func (r *rig) fresh(a string) {
	r.pres.set(a, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now(), PersonDM: true})
}

// started is the rig after the first poll: the watermark at t0.
func (r *rig) started(t *testing.T) {
	t.Helper()
	r.run(FreshEvery)
	if _, ok := r.kv.m[watermarkKey(agent)]; !ok {
		t.Fatal("no watermark after the first poll")
	}
}

// run steps the reader for d of fake time.
func (r *rig) run(d time.Duration) {
	end := r.c.Now().Add(d)
	for r.c.Now().Before(end) {
		r.h.Step(context.Background())
	}
}

// RT-6.67 step 3: a first start (no watermark) carries no old DM and no old prompt
// answer; the watermark is now.
func TestRT667FirstStartCarriesNothingOld(t *testing.T) {
	r := newRig(t)
	r.bot.write(dmA, alice, "an hour ago", t0.Add(-time.Hour))
	r.bot.write(dmA, alice, "yes abcde", t0.Add(-time.Minute))
	r.run(2 * time.Minute)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 {
		t.Fatalf("a first start carried %d, noticed %v", r.pub.n(), r.bot.texts())
	}
	if got := string(r.kv.m[watermarkKey(agent)]); got != fmt.Sprint(t0.UnixMilli()) && got == "" {
		t.Fatalf("watermark %q", got)
	}
}

// RT-6.67 steps 2 and 9: the owner's new DM is carried once on
// <bus>.hu.dm.<agent>.<anchor> with its post id, its seen key written; a repeat
// poll carries it no second time.
func TestRT667TheOwnersDMIsCarriedOnce(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := r.bot.write(dmA, alice, "please look at the build", r.c.Now())
	r.run(3 * FreshEvery)
	if r.pub.n() != 1 {
		t.Fatalf("published %d", r.pub.n())
	}
	got := r.pub.got[0]
	if got.subject != "bus.hu.dm."+agent+".alice" || got.body["mm"] != p.ID || got.body["text"] != "please look at the build" ||
		got.body["kind"] != "post" || got.body["name"] != "alice" {
		t.Fatalf("published %+v", got)
	}
	if r.seen.m[p.ID] != "c "+agent+" "+dmA {
		t.Fatalf("seen %q", r.seen.m[p.ID])
	}
	// the watermark moved back: the post is read again, and its seen key keeps it once
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(p.CreateAt - 1))
	r.run(2 * FreshEvery)
	if r.pub.n() != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("carried again: %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 step 4: the DM with the bot's creator and its system post, the bot's own
// post, another bot's, a webhook's, an override_username one and a deleted one
// trigger nothing: no publish, no notice.
func TestRT667NotCarriedPostsTriggerNothing(t *testing.T) {
	r := newRig(t)
	r.started(t)
	now := r.c.Now().UnixMilli()
	r.bot.add(mm.Post{ID: id("sys"), UserID: creator, ChannelID: dmMade, Type: "system_join_channel",
		Message: "bus-admin joined the channel.", CreateAt: now + 1})
	r.bot.add(mm.Post{ID: id("own"), UserID: botMe, ChannelID: dmA, Message: "the agent's own", CreateAt: now + 2})
	r.bot.add(mm.Post{ID: id("otherbot"), UserID: other, ChannelID: dmA, Message: "relay", CreateAt: now + 3})
	r.bot.add(mm.Post{ID: id("hook"), UserID: alice, ChannelID: dmA, Message: "hook", CreateAt: now + 4,
		Props: map[string]any{"from_webhook": "true"}})
	r.bot.add(mm.Post{ID: id("override"), UserID: alice, ChannelID: dmA, Message: "o", CreateAt: now + 5,
		Props: map[string]any{"override_username": "x"}})
	r.bot.add(mm.Post{ID: id("deleted"), UserID: alice, ChannelID: dmA, Message: "d", CreateAt: now + 6, DeleteAt: now + 7})
	r.bot.add(mm.Post{ID: id("group"), UserID: alice, ChannelID: id("gchan"), Message: "g", CreateAt: now + 8})
	r.bot.channels[len(r.bot.channels)-1].Type = "G"
	r.run(3 * FreshEvery)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 {
		t.Fatalf("published %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 step 5: a stranger's DM is not published, and the notice is the same
// neutral text whether the agent runs or is gone; nothing about its state shows.
func TestRT667AStrangerGetsTheSameNoticeWhateverTheAgentsState(t *testing.T) {
	var seen []string
	for _, state := range []string{"fresh", "gone", "nohost"} {
		r := newRig(t)
		r.started(t)
		switch state {
		case "gone":
			r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Offline, At: r.c.Now().Add(-48 * time.Hour)})
		case "nohost":
			r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now()})
		}
		r.bot.write(dmE, eve, "hello agent", r.c.Now())
		r.run(2 * AwayEvery)
		if r.pub.n() != 0 {
			t.Fatalf("%s: a stranger's DM was published", state)
		}
		texts := r.bot.texts()
		if len(texts) != 1 {
			t.Fatalf("%s: notices %v", state, texts)
		}
		seen = append(seen, texts[0])
	}
	if seen[0] != TextOther || seen[1] != seen[0] || seen[2] != seen[0] {
		t.Fatalf("the stranger's notices differ: %q", seen)
	}
}

// RT-6.67 step 5: a member of the agent's home may write; a membership that cannot
// be read is tried again, no notice.
func TestRT667AHomeMemberMayWrite(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmC, carol, "from a member", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 1 || r.pub.got[0].subject != "bus.hu.dm."+agent+".carol" {
		t.Fatalf("the member's DM: %+v", r.pub.got)
	}
	r.c.add(CacheFor)
	r.members.err = errors.New("500")
	r.bot.write(dmC, carol, "again", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("an unread membership: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	r.members.err = nil
	for range 4 { // asked again after the pause, the agent kept fresh
		r.fresh(agent)
		r.run(RestFor / 3)
	}
	if r.carried()["again"] != 1 {
		t.Fatalf("not carried once the membership reads: %v", r.carried())
	}
}

// RT-6.67 step 6: without an admin token the proof binds nobody: nothing is
// published (never under "-"), and the sender gets the stranger's notice.
func TestRT667NoAdminTokenRefuses(t *testing.T) {
	for _, noProver := range []bool{false, true} {
		r := newRig(t)
		r.prover.anchors = map[string]string{} // AnchorOf answers "" without the admin token
		r.h = r.handler()
		if noProver {
			r.h.Prover = nil
		}
		r.started(t)
		r.bot.write(dmA, alice, "from the owner", r.c.Now())
		r.bot.write(dmC, carol, "from a member", r.c.Now())
		r.run(2 * FreshEvery)
		if r.pub.n() != 0 {
			t.Fatalf("published without a proof: %+v", r.pub.got)
		}
		if texts := r.bot.texts(); len(texts) != 2 || texts[0] != TextOther || texts[1] != TextOther {
			t.Fatalf("notices %v", texts)
		}
	}
}

// RT-6.67 step 6: the proof is the prompts' read uncached; its result holds 10 s, so
// a second DM within them uses it and a later one reads again.
func TestRT667TheProofIsReadUncachedAndHeldTenSeconds(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmA, alice, "one", r.c.Now())
	r.bot.write(dmA, alice, "two", r.c.Now().Add(time.Millisecond)) // judged in the same poll
	r.run(FreshEvery)
	calls := r.prover.calls
	if r.pub.n() != 2 {
		t.Fatalf("published %d", r.pub.n())
	}
	if calls != 1 {
		t.Fatalf("the proof was read %d times within 10 s", calls)
	}
	r.c.add(CacheFor + time.Second)
	r.bot.write(dmA, alice, "three", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 3 || r.prover.calls != 2 {
		t.Fatalf("published %d, proof read %d times", r.pub.n(), r.prover.calls)
	}
	for _, c := range r.prover.cached {
		if c {
			t.Fatal("the proof was read through the prompts' 60 s cache")
		}
	}
}

// RT-6.67 step 7: a reply under a post of the agent's bot that is no DM reply (a
// prompt, open or closed) is never carried, also after a restart, since the root
// is read from Mattermost; the person gets the no-prompt line in that thread. A
// reply under a notice or the agent's DM reply in this DM, or under the person's
// own post, is carried with its thread.
func TestRT667APromptRootsReplyIsNeverCarried(t *testing.T) {
	r := newRig(t)
	r.started(t)
	prompt := mm.Post{ID: id("prompt"), UserID: botMe, ChannelID: dmA, Message: "Bash: ls", CreateAt: r.c.Now().UnixMilli()}
	r.bot.add(prompt)
	r.h = r.handler() // a restart: nothing of the prompt is in memory
	ok := r.bot.write(dmA, alice, "ok, go", r.c.Now())
	ok.RootID = prompt.ID
	r.bot.posts[dmA][len(r.bot.posts[dmA])-1] = ok
	r.run(3 * FreshEvery)
	if r.pub.n() != 0 {
		t.Fatalf("a reply under a prompt was carried: %+v", r.pub.got)
	}
	if len(r.bot.created) != 1 || r.bot.created[0].text != TextNoPrompt || r.bot.created[0].root != prompt.ID {
		t.Fatalf("the line: %+v", r.bot.created)
	}
	notice := mm.Post{ID: id("notice"), UserID: botMe, ChannelID: dmA, CreateAt: r.c.Now().UnixMilli(),
		Props: map[string]any{"cb_dm_notice": true}}
	reply := mm.Post{ID: id("dmreply"), UserID: botMe, ChannelID: dmA, CreateAt: r.c.Now().UnixMilli(),
		Props: map[string]any{"cb_dm_reply": true}}
	mine := r.bot.write(dmA, alice, "my own root", r.c.Now())
	r.bot.add(notice)
	r.bot.add(reply)
	now := r.c.Now().UnixMilli() + 1
	r.bot.add(mm.Post{ID: id("undernotice"), UserID: alice, ChannelID: dmA, RootID: notice.ID, Message: "x", CreateAt: now})
	r.bot.add(mm.Post{ID: id("underreply"), UserID: alice, ChannelID: dmA, RootID: reply.ID, Message: "y", CreateAt: now + 1})
	r.bot.add(mm.Post{ID: id("undermine"), UserID: alice, ChannelID: dmA, RootID: mine.ID, Message: "z", CreateAt: now + 2})
	r.run(3 * FreshEvery)
	if r.pub.n() != 4 { // mine, under the notice, under the reply, under mine
		t.Fatalf("published %d: %+v", r.pub.n(), r.pub.got)
	}
	roots := map[any]any{}
	for _, p := range r.pub.got {
		roots[p.body["mm"]] = p.body["mm_root"]
	}
	if roots[id("undernotice")] != notice.ID || roots[id("underreply")] != reply.ID || roots[id("undermine")] != mine.ID {
		t.Fatalf("threads not kept: %v", roots)
	}
	if len(r.bot.created) != 1 {
		t.Fatalf("lines %+v", r.bot.created)
	}
}

// RT-6.67 step 7: the props carry a reply only on a root of this DM's own bot in
// this DM: a notice or a DM reply of the bot in another DM gets its line, a root
// with the props by the person is the person's own post (carried, as before).
func TestRT667TheRootsPropsCountOnlyForThisBotInThisDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	now := r.c.Now().UnixMilli()
	elsewhere := mm.Post{ID: id("elsenotice"), UserID: botMe, ChannelID: dmC, CreateAt: now,
		Props: map[string]any{"cb_dm_notice": true}}
	elsereply := mm.Post{ID: id("elsereply"), UserID: botMe, ChannelID: dmC, CreateAt: now,
		Props: map[string]any{"cb_dm_reply": true}}
	byPerson := mm.Post{ID: id("byperson"), UserID: alice, ChannelID: dmA, CreateAt: now, Message: "mine",
		Props: map[string]any{"cb_dm_notice": true, "cb_dm_reply": true}}
	r.bot.byID[elsewhere.ID], r.bot.byID[elsereply.ID] = elsewhere, elsereply
	r.bot.add(byPerson)
	r.bot.add(mm.Post{ID: id("u1"), UserID: alice, ChannelID: dmA, RootID: elsewhere.ID, Message: "a", CreateAt: now + 1})
	r.bot.add(mm.Post{ID: id("u2"), UserID: alice, ChannelID: dmA, RootID: elsereply.ID, Message: "b", CreateAt: now + 2})
	r.bot.add(mm.Post{ID: id("u3"), UserID: alice, ChannelID: dmA, RootID: byPerson.ID, Message: "c", CreateAt: now + 3})
	r.run(3 * FreshEvery)
	got := r.carried()
	if got["a"] != 0 || got["b"] != 0 || got["c"] != 1 || got["mine"] != 1 {
		t.Fatalf("carried %v", got)
	}
	lines := map[string]string{}
	for _, c := range r.bot.created {
		lines[c.root] = c.text
	}
	if lines[elsewhere.ID] != TextReplyToNotice || lines[elsereply.ID] != TextNoPrompt {
		t.Fatalf("lines %+v", r.bot.created)
	}
}

// RT-6.67 step 7: a post an open prompt claims is left to the permission handler,
// which carries it once: the reader publishes nothing and posts nothing, and notes
// it as judged, so a later read (the overlap, after the prompt's close passed its
// ClosedClaims) leaves it too.
func TestRT667AClaimedPostIsLeftToThePrompt(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := r.bot.write(dmA, alice, "yes abcde", r.c.Now())
	r.claims[p.ID] = true
	r.run(3 * FreshEvery)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 || r.seen.m[p.ID] != "n" {
		t.Fatalf("published %d, notices %v, seen %q", r.pub.n(), r.bot.texts(), r.seen.m[p.ID])
	}
	delete(r.claims, p.ID) // the prompt closed more than ClosedClaims ago
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(p.CreateAt - 1))
	r.h.bots[agent].wm = p.CreateAt - 1
	r.run(3 * FreshEvery)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 {
		t.Fatalf("a claimed answer read again: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 step 8: 12 a minute per agent and account, 60 a minute per agent; past
// them not carried and one notice `limit`.
func TestRT667Limits(t *testing.T) {
	r := newRig(t)
	r.started(t)
	for i := range 14 {
		r.bot.write(dmA, alice, fmt.Sprintf("m%d", i), r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.run(2 * FreshEvery)
	if r.pub.n() != PerAccount {
		t.Fatalf("published %d, want %d", r.pub.n(), PerAccount)
	}
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextLimit {
		t.Fatalf("notices %v", texts)
	}

	r = newRig(t)
	people := map[string]string{}
	for i := range 6 {
		u := id(fmt.Sprintf("member%d", i))
		people[u] = fmt.Sprintf("member%d", i)
		r.prover.anchors[u] = people[u]
		r.members.in["chan-home/"+u] = true
		r.bot.users[u] = mm.User{ID: u, Username: people[u]}
	}
	r.started(t)
	n := 0
	for u := range people {
		for range 11 {
			n++
			r.bot.write(id("dm"+people[u]), u, "x", r.c.Now().Add(time.Duration(n)*time.Millisecond))
		}
	}
	r.run(2 * FreshEvery)
	if r.pub.n() != PerAgent {
		t.Fatalf("published %d for the agent, want %d", r.pub.n(), PerAgent)
	}
}

// RT-6.67 step 12: one notice per agent, account and reason over a restart (the key
// in the bridge's bucket): a host without person_dm gets one `nohost` for two DMs;
// a bucket that refuses keeps the notice in memory; a carried DM clears the key.
func TestRT667ANoticeOnceAcrossARestart(t *testing.T) {
	r := newRig(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now()}) // no person_dm
	r.started(t)
	r.bot.write(dmA, alice, "one", r.c.Now())
	r.run(2 * FreshEvery)
	r.h = r.handler()
	r.bot.write(dmA, alice, "two", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 0 {
		t.Fatalf("carried to a host without person_dm: %d", r.pub.n())
	}
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextNoHost {
		t.Fatalf("notices %v", texts)
	}
	r.fresh(agent)
	r.bot.write(dmA, alice, "three", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 1 {
		t.Fatal("not carried once the host takes DMs")
	}
	if _, ok := r.kv.m[noticeKey(agent, alice)]; ok {
		t.Fatal("a carried DM left the notice's key")
	}

	r = newRig(t)
	r.kv.refuse = true
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now()})
	r.started(t)
	r.bot.write(dmA, alice, "one", r.c.Now())
	r.bot.write(dmA, alice, "two", r.c.Now().Add(time.Millisecond))
	r.run(3 * FreshEvery)
	if texts := r.bot.texts(); len(texts) != 1 {
		t.Fatalf("a full bucket: notices %v", texts)
	}
}

// RT-6.67 step 12: a notice is posted with set_online=false (CreateQuiet, the one
// way the reader posts), and it carries the notice prop a reply is told by.
func TestRT667NoticesLeaveTheBotsStatus(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmE, eve, "x", r.c.Now())
	r.run(2 * FreshEvery)
	if len(r.bot.created) != 1 || r.bot.created[0].props["cb_dm_notice"] != true {
		t.Fatalf("created %+v", r.bot.created)
	}
}

// RT-6.67 step 3: a post older than 24 h (an outage of three days) is not carried
// and gets one notice `aged`.
func TestRT667AgeLimit(t *testing.T) {
	r := newRig(t)
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(r.c.Now().Add(-72 * time.Hour).UnixMilli()))
	r.bot.write(dmA, alice, "three days ago", r.c.Now().Add(-71*time.Hour))
	r.bot.write(dmA, alice, "two days ago", r.c.Now().Add(-48*time.Hour))
	r.bot.write(dmA, alice, "now", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 1 || r.pub.got[0].body["text"] != "now" {
		t.Fatalf("published %+v", r.pub.got)
	}
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextAged {
		t.Fatalf("notices %v", texts)
	}
}

// RT-6.67 step 3: after a restart nothing is judged before the presences and the
// attestations are read: no notice `nohost`, the DM carried once they are.
func TestRT667WaitsForPresencesAndAttestations(t *testing.T) {
	r := newRig(t)
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(r.c.Now().Add(-time.Second).UnixMilli()))
	r.pres.unread, r.att.unread = true, true
	r.pres.set(agent, presence.Info{})
	r.bot.write(dmA, alice, "right after the start", r.c.Now())
	r.run(30 * time.Second)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 || len(r.bot.requests) != 0 {
		t.Fatalf("judged before the presences were read: %d %v %d", r.pub.n(), r.bot.texts(), len(r.bot.requests))
	}
	r.pres.unread = false
	r.fresh(agent)
	r.run(30 * time.Second)
	if len(r.bot.requests) != 0 {
		t.Fatal("polled before the attestations were read")
	}
	r.att.unread = false
	r.run(2 * FreshEvery)
	if r.pub.n() != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("published %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 step 12: an agent away (enabled bot, no fresh presence) gets the DM and
// the person the notice `away`; one gone (no presence within the keep time) does
// not, with the notice `gone`.
func TestRT667AwayIsCarriedGoneIsNot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now().Add(-time.Hour), PersonDM: true})
	r.bot.write(dmA, alice, "while away", r.c.Now())
	r.run(2 * AwayEvery)
	if r.pub.n() != 1 || len(r.bot.texts()) != 1 || r.bot.texts()[0] != TextAway {
		t.Fatalf("away: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	r = newRig(t)
	r.started(t)
	r.h.Keep = 2 * time.Hour
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Bye, At: r.c.Now().Add(-time.Hour - 59*time.Minute), PersonDM: true})
	r.c.add(2 * time.Minute)
	r.h.refreshAt = time.Time{}
	r.bot.write(dmA, alice, "after it left", r.c.Now())
	// the bot is no longer polled once the agent is gone: a poll right now judges the post
	b := r.h.bots[agent]
	r.h.poll(context.Background(), b)
	if r.pub.n() != 0 || len(r.bot.texts()) != 1 || r.bot.texts()[0] != TextGone {
		t.Fatalf("gone: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 step 1: a fresh agent's bot is polled every 10 s, an away one's every 60 s.
func TestRT667CadenceByPresence(t *testing.T) {
	r := newRig(t)
	away := newBot(r.c)
	r.bots.bots["agent-b"] = away
	r.pres.set("agent-b", presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now().Add(-time.Hour), PersonDM: true})
	r.started(t)
	// a presence renewed all along: stamped ahead of the run
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now().Add(time.Hour), PersonDM: true})
	r.bot.requests, away.requests = nil, nil
	r.run(10 * time.Minute)
	if n := len(r.bot.requests); n < 58 || n > 61 {
		t.Fatalf("the fresh bot was polled %d times in 10 min", n)
	}
	if n := len(away.requests); n < 9 || n > 11 {
		t.Fatalf("the away bot was polled %d times in 10 min", n)
	}
}

// RT-6.67 step 1: 100 fresh bots share 5 requests a second: no second holds more,
// every bot is still polled, the period stretches and that is logged once.
func TestRT667FiveRequestsASecondOverAllBots(t *testing.T) {
	r := newRig(t)
	var all []*fakeBot
	for i := range 100 {
		name := fmt.Sprintf("agent-%03d", i)
		b := newBot(r.c)
		all = append(all, b)
		r.bots.bots[name] = b
		r.kv.m[watermarkKey(name)] = []byte(fmt.Sprint(r.c.Now().UnixMilli()))
		r.pres.set(name, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now().Add(time.Hour), PersonDM: true})
	}
	start := r.c.Now()
	r.run(3 * time.Minute) // each first read costs ~6 requests of the bound
	perSecond := map[int64]int{}
	for _, b := range all {
		if len(b.requests) == 0 {
			t.Fatal("a bot was never polled")
		}
		for _, at := range b.requests {
			perSecond[at.Sub(start).Milliseconds()/1000]++
		}
	}
	for s, n := range perSecond {
		if n > PerSecond {
			t.Fatalf("second %d held %d requests", s, n)
		}
	}
	if n := r.logs.count("the polls stretch"); n != 1 {
		t.Fatalf("the stretch was logged %d times", n)
	}
}

// RT-6.67 step 1: a 429 pauses every poll for what Mattermost named.
func TestRT667A429PausesThePolls(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.listErr = &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 30 * time.Second, Err: errors.New("429")}
	r.bot.requests = nil
	r.run(time.Minute)
	if len(r.bot.requests) < 2 || r.bot.requests[1].Sub(r.bot.requests[0]) < 30*time.Second {
		t.Fatalf("requests after the 429: %v", r.bot.requests)
	}
	if n := r.logs.count("Mattermost limits the requests"); n != 1 {
		t.Fatalf("logged %d", n)
	}
}

// RT-6.67 step 1: a bot that is no longer enabled (the sweep) is no longer polled.
func TestRT667ADisabledBotIsNoLongerPolled(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bots.mu.Lock()
	delete(r.bots.bots, agent)
	r.bots.mu.Unlock()
	r.run(RefreshEvery + time.Second)
	r.bot.requests = nil
	r.run(5 * time.Minute)
	if len(r.bot.requests) != 0 {
		t.Fatalf("a disabled bot was polled %d times", len(r.bot.requests))
	}
}

// strangerUnder is a stranger's reply under one post of the agent's bot in its DM;
// it must get `other` and nothing else, and nothing is carried (RT-6.67 steps 5 and 7).
func strangerUnder(t *testing.T, root mm.Post, claimed bool) {
	t.Helper()
	r := newRig(t)
	r.started(t)
	root.UserID, root.ChannelID, root.CreateAt = botMe, dmE, r.c.Now().UnixMilli()
	r.bot.add(root)
	reply := mm.Post{ID: id("ereply"), UserID: eve, ChannelID: dmE, RootID: root.ID, Message: "ok", CreateAt: root.CreateAt + 1}
	r.bot.add(reply)
	r.claims[reply.ID] = claimed
	r.run(3 * FreshEvery)
	if r.pub.n() != 0 {
		t.Fatalf("a stranger's reply was carried: %+v", r.pub.got)
	}
	if len(r.bot.created) != 1 || r.bot.created[0].text != TextOther || r.bot.created[0].root != "" {
		t.Fatalf("the stranger got %+v", r.bot.created)
	}
	if r.seen.m[reply.ID] != "n" {
		t.Fatalf("seen %q", r.seen.m[reply.ID])
	}
}

// RT-6.67 steps 5 and 7: a stranger under an open prompt (which claims only its
// person's answers, so not this reply) gets `other`.
func TestRT667AStrangerUnderAnOpenPromptGetsOther(t *testing.T) {
	strangerUnder(t, mm.Post{ID: id("openprompt"), Message: "Bash: ls"}, false)
}

// RT-6.67 steps 5 and 7: a stranger under a closed prompt gets `other`, not the
// no-prompt line.
func TestRT667AStrangerUnderAClosedPromptGetsOther(t *testing.T) {
	strangerUnder(t, mm.Post{ID: id("closedprompt"), Message: "Bash: ls"}, false)
}

// RT-6.67 steps 5 and 7: a stranger under a notice gets `other`, not "write a new
// message".
func TestRT667AStrangerUnderANoticeGetsOther(t *testing.T) {
	strangerUnder(t, mm.Post{ID: id("anotice"), Props: map[string]any{"cb_dm_notice": true}}, false)
}

// RT-6.67 step 10: a carried DM with files gets its mark (agent, DM, time), one
// without files none; a mark that cannot be written leaves the text carried and
// says so in the log; an hourly sweep deletes the marks past store.DMFileKeep.
func TestRT667ACarriedDMWithFilesIsMarked(t *testing.T) {
	r := newRig(t)
	r.started(t)
	now := r.c.Now().UnixMilli()
	r.bot.add(mm.Post{ID: id("withfile"), UserID: alice, ChannelID: dmA, Message: "see the log", CreateAt: now + 1,
		FileIDs: []string{id("file1")}, FileCount: 1})
	r.bot.add(mm.Post{ID: id("nofile"), UserID: alice, ChannelID: dmA, Message: "plain", CreateAt: now + 2})
	r.run(2 * FreshEvery)
	if r.pub.n() != 2 {
		t.Fatalf("published %d", r.pub.n())
	}
	if m, ok := r.kv.files[id("withfile")]; !ok || m.Agent != agent || m.Channel != dmA {
		t.Fatalf("marks %+v", r.kv.files)
	}
	if _, ok := r.kv.files[id("nofile")]; ok || len(r.kv.files) != 1 {
		t.Fatalf("a post without files was marked: %+v", r.kv.files)
	}
	r.kv.failFiles = true
	r.bot.add(mm.Post{ID: id("unmarked"), UserID: alice, ChannelID: dmA, Message: "another file",
		CreateAt: r.c.Now().UnixMilli() + 1, FileIDs: []string{id("file2")}, FileCount: 1})
	r.run(2 * FreshEvery)
	if r.pub.n() != 3 || r.logs.count("its files will be refused") != 1 {
		t.Fatalf("published %d, logged %d", r.pub.n(), r.logs.count("its files will be refused"))
	}
	r.c.add(store.DMFileKeep + time.Hour)
	r.run(SweepEvery + time.Minute)
	if len(r.kv.files) != 0 {
		t.Fatalf("the old mark was not swept: %+v", r.kv.files)
	}
	if len(r.kv.sweeps) < 2 {
		t.Fatalf("sweeps %v", r.kv.sweeps)
	}
}

// RT-6.67 step 5: an agent away longer than its attestation's 15 minutes keeps its
// owner while its presence is within the keep time: the last attestation kept counts
// (the real presence.Attestations), also after a bridge restart, whose replay brings
// the expired record back.
func TestRT667TheLastAttestationCountsWhileAway(t *testing.T) {
	r := newRig(t)
	attest := func() *presence.Attestations {
		a := &presence.Attestations{Now: r.c.Now}
		a.Observed(agent, presence.Attestation{Owner: "alice", Home: "home", HasHome: true,
			Exp: t0.Add(15 * time.Minute)}, 1)
		a.CaughtUp()
		return a
	}
	r.h.Attest = attest()
	r.started(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now(), PersonDM: true})
	r.c.add(30 * time.Minute)
	if _, ok := r.h.Attest.Get(agent); ok {
		t.Fatal("the attestation should have expired")
	}
	r.bot.write(dmA, alice, "while you are away", r.c.Now())
	r.run(2 * AwayEvery)
	if r.pub.n() != 1 {
		t.Fatalf("the owner's DM to an agent away 30 min: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	r.h = r.handler()
	r.h.Attest = attest() // a restart: the replay delivers the expired record again
	r.bot.write(dmA, alice, "after a restart", r.c.Now())
	r.run(2 * AwayEvery)
	if r.pub.n() != 2 {
		t.Fatalf("after a restart: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	// beyond the keep time the last attestation no longer counts
	r.h.Keep = time.Hour
	r.c.add(2 * time.Hour)
	r.bot.write(dmC, carol, "much later", r.c.Now())
	b := r.h.bots[agent]
	r.h.poll(context.Background(), b)
	if r.pub.n() != 2 {
		t.Fatal("carried past the keep time")
	}
}

// RT-6.67 step 1: the watermark never passes the newest last post of the channel
// list read in that poll: a DM written in another channel after the list was read,
// before a newer post in a listed one, is carried at the next poll.
func TestRT667TheWatermarkStaysBelowWhatTheListNamed(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmA, alice, "first", r.c.Now())
	r.bot.onSince = func(string) {
		r.bot.write(dmC, carol, "written after the list", r.c.Now().Add(time.Millisecond))
		// stored at once, ten seconds newer: past the overlap from B's time
		r.bot.write(dmA, alice, "a newer one", r.c.Now().Add(10*time.Second))
	}
	r.run(3 * FreshEvery)
	got := map[string]bool{}
	for _, p := range r.pub.got {
		got[p.body["text"].(string)] = true
	}
	if !got["first"] || !got["written after the list"] || !got["a newer one"] || r.pub.n() != 3 {
		t.Fatalf("carried %v (%d)", got, r.pub.n())
	}
}

// RT-6.67 step 3: a bot made after the reader's first start loses none of its first
// DMs: without a watermark it starts at the bot's creation; and an agent with a
// fresh presence and no bot yet is asked again after a minute, not ten.
func TestRT667ANewBotsFirstDMsAreCarried(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.c.add(time.Hour)
	b2 := newBot(r.c)
	b2.me = id("botb")
	b2.users[b2.me] = mm.User{ID: b2.me, Username: "bb-agent-b", IsBot: true, CreateAt: r.c.Now().UnixMilli()}
	r.pres.set("agent-b", presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now().Add(time.Hour), PersonDM: true})
	r.att.by["agent-b"] = presence.Attestation{Owner: "alice", Home: "home", HasHome: true}
	r.run(RefreshEvery + time.Second) // asked, no bot yet
	r.c.add(time.Second)
	b2.write(id("dmab"), alice, "hello new agent", r.c.Now())
	r.bots.mu.Lock()
	r.bots.bots["agent-b"] = b2
	r.bots.mu.Unlock()
	r.run(2*RefreshEvery + FreshEvery)
	if r.pub.n() != 1 || r.pub.got[0].subject != "bus.hu.dm.agent-b.alice" {
		t.Fatalf("the new bot's first DM within two minutes: %+v", r.pub.got)
	}
	if first, _ := strconv.ParseInt(string(r.kv.m[startKey]), 10, 64); first < t0.UnixMilli() ||
		first > t0.Add(FreshEvery).UnixMilli() {
		t.Fatalf("the first start %q", r.kv.m[startKey])
	}
}

// RT-6.67 step 12: `away` goes once per absence, over any number of DMs; only a DM
// to the agent while it is fresh deletes the key, so the next absence tells again.
func TestRT667AwayOncePerAbsence(t *testing.T) {
	r := newRig(t)
	r.started(t)
	away := func() {
		r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now().Add(-time.Hour), PersonDM: true})
	}
	away()
	r.bot.write(dmA, alice, "one", r.c.Now())
	r.run(2 * AwayEvery)
	r.bot.write(dmA, alice, "two", r.c.Now())
	r.run(2 * AwayEvery)
	if r.pub.n() != 2 || len(r.bot.texts()) != 1 || r.bot.texts()[0] != TextAway {
		t.Fatalf("published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	r.fresh(agent)
	r.bot.write(dmA, alice, "back", r.c.Now())
	r.run(2 * FreshEvery)
	if _, ok := r.kv.m[noticeKey(agent, alice)]; ok || r.pub.n() != 3 {
		t.Fatal("a DM to the fresh agent did not clear the key")
	}
	away()
	r.bot.write(dmA, alice, "gone again", r.c.Now())
	r.run(2 * AwayEvery)
	if len(r.bot.texts()) != 2 {
		t.Fatalf("the next absence: notices %v", r.bot.texts())
	}
}

// RT-6.67 step 5: a membership read that fails for a while (here a 503) gives no
// notice and loses nothing: the next poll carries the member's DM.
func TestRT667ATransientMembershipErrorRetries(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.members.err = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	r.bot.write(dmC, carol, "from a member", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 {
		t.Fatalf("on a 503: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	r.members.err = nil
	r.run(RestFor + 2*FreshEvery)
	if r.pub.n() != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("after the 503: published %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 step 8: the limits hold for replies under the bot's posts too: 100 replies
// under a closed prompt get 12 lines, the rest none.
func TestRT667RepliesUnderABotPostAreLimited(t *testing.T) {
	r := newRig(t)
	r.started(t)
	prompt := mm.Post{ID: id("lprompt"), UserID: botMe, ChannelID: dmA, CreateAt: r.c.Now().UnixMilli()}
	r.bot.add(prompt)
	for i := range 100 {
		r.bot.add(mm.Post{ID: id(fmt.Sprintf("r%03d", i)), UserID: alice, ChannelID: dmA, RootID: prompt.ID,
			Message: "ok", CreateAt: prompt.CreateAt + int64(i) + 1})
	}
	r.run(3 * FreshEvery)
	if n := len(r.bot.created); n != PerAccount {
		t.Fatalf("%d lines for 100 replies", n)
	}
}

// RT-6.67 step 7: a seen key that cannot be written repeats no line: the post is
// kept as judged in memory.
func TestRT667ALineIsNotRepeatedWithoutTheSeenKey(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.seen.fail = true
	prompt := mm.Post{ID: id("sprompt"), UserID: botMe, ChannelID: dmA, CreateAt: r.c.Now().UnixMilli()}
	r.bot.add(prompt)
	r.bot.add(mm.Post{ID: id("sreply"), UserID: alice, ChannelID: dmA, RootID: prompt.ID, Message: "ok",
		CreateAt: prompt.CreateAt + 1})
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(prompt.CreateAt - 1))
	r.run(2 * FreshEvery)
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(prompt.CreateAt - 1)) // read again
	r.run(2 * FreshEvery)
	if len(r.bot.created) != 1 || r.bot.created[0].text != TextNoPrompt {
		t.Fatalf("lines %+v", r.bot.created)
	}
}

// RT-6.67 step 1: the first polls spread over the whole period, not its first 4 s.
func TestRT667FirstPollsSpreadOverThePeriod(t *testing.T) {
	late := 0
	for i := range 100 {
		d := spread(fmt.Sprintf("agent-%03d", i), AwayEvery)
		if d < 0 || d >= AwayEvery {
			t.Fatalf("spread %s out of the period", d)
		}
		if d > AwayEvery/2 {
			late++
		}
	}
	if late < 30 {
		t.Fatalf("only %d of 100 in the second half", late)
	}
}

// RT-6.67 step 1: finding a bot and minting its token count toward the 5 requests a
// second: ten new bots take at least eight seconds of the bound.
func TestRT667TheReadersAdminReadsCount(t *testing.T) {
	r := newRig(t)
	for i := range 9 {
		name := fmt.Sprintf("agent-x%d", i)
		r.bots.bots[name] = newBot(r.c)
		r.fresh(name)
	}
	start := r.c.Now()
	r.h.refresh(context.Background())
	if took := r.c.Now().Sub(start); took < 7*time.Second {
		t.Fatalf("ten new bots took %s of the bound", took)
	}
}

// RT-6.67 step 1: a 401 (a revoked token) drops the bot's client: Forget, and the
// next list asks for the bot anew.
func TestRT667A401ForgetsTheBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.listErr = &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}
	asks := r.bots.asks
	r.run(RefreshEvery + FreshEvery)
	if len(r.bots.forgot) != 1 || r.bots.forgot[0] != agent || r.bots.asks <= asks {
		t.Fatalf("forgot %v, asks %d -> %d", r.bots.forgot, asks, r.bots.asks)
	}
}

func (r *rig) carried() map[string]int {
	out := map[string]int{}
	for _, p := range r.pub.got {
		out[p.body["text"].(string)]++
	}
	return out
}

// RT-6.67 step 1: a first watermark that is never written stays in memory: three
// DMs over three rounds are each carried once, none taken for "before the start".
func TestRT667AnUnwrittenFirstMarkStaysInMemory(t *testing.T) {
	r := newRig(t)
	r.kv.failPrefix = "pdm.w."
	r.run(FreshEvery)
	for i := range 3 {
		r.bot.write(dmA, alice, fmt.Sprintf("dm %d", i), r.c.Now())
		r.run(2 * FreshEvery)
	}
	if got := r.carried(); len(got) != 3 || got["dm 0"] != 1 || got["dm 1"] != 1 || got["dm 2"] != 1 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 step 1: a later round whose mark write fails keeps the mark in memory and
// writes it again: once the seen keys are gone (their hour), nothing is carried a
// second time.
func TestRT667AFailedMarkWriteKeepsTheMark(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.kv.failPrefix = "pdm.w."
	once := r.bot.write(dmA, alice, "once", r.c.Now())
	r.run(2 * FreshEvery)
	r.seen.mu.Lock()
	r.seen.m = map[string]string{} // an hour on: the seen keys are gone
	r.seen.mu.Unlock()
	r.h.mu.Lock()
	r.h.done = nil
	r.h.mu.Unlock()
	r.c.add(time.Hour)
	r.run(3 * FreshEvery)
	if got := r.carried(); got["once"] != 1 {
		t.Fatalf("carried %v", got)
	}
	r.kv.failPrefix = ""
	r.run(2 * FreshEvery)
	if v, _ := r.markAt(); v != once.CreateAt {
		t.Fatalf("the mark was not written again: %q", r.kv.m[watermarkKey(agent)])
	}
}

// RT-6.67 step 1: a post in a second DM of the same millisecond as the watermark, or
// one older and stored after it, is still judged (the reads start Overlap before
// the mark; the seen keys catch repeats).
func TestRT667PostsAtTheMarkAreJudged(t *testing.T) {
	r := newRig(t)
	r.started(t)
	at := r.c.Now()
	r.bot.write(dmA, alice, "first", at)
	r.run(2 * FreshEvery)
	r.bot.write(dmC, carol, "same millisecond", at)
	r.bot.write(id("dmother"), alice, "a millisecond older", at.Add(-time.Millisecond))
	r.run(2 * FreshEvery)
	got := r.carried()
	if got["first"] != 1 || got["same millisecond"] != 1 || got["a millisecond older"] != 1 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 step 3: the first mark is Mattermost's time, not the bridge's: with the
// bridge's clock 30 s ahead, a DM written right after the start is carried.
func TestRT667TheFirstMarkIsMattermostsTime(t *testing.T) {
	r := newRig(t)
	r.bot.skew = -30 * time.Second
	r.bot.write(dmA, alice, "right after the start", r.c.Now().Add(-20*time.Second))
	r.run(3 * FreshEvery)
	if got := r.carried(); got["right after the start"] != 1 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 steps 5 and 12: an agent gone (no presence within the keep time) whose bot
// is still enabled is polled: its owner gets `gone`, a stranger `other`, never
// silence; nothing is carried.
func TestRT667AGoneAgentsEnabledBotAnswers(t *testing.T) {
	r := newRig(t)
	r.h.Keep = 2 * time.Hour
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Bye, At: r.c.Now().Add(-3 * time.Hour), PersonDM: true})
	r.run(AwayEvery + FreshEvery)
	if _, ok := r.kv.m[watermarkKey(agent)]; !ok {
		t.Fatal("a gone agent's enabled bot is not polled")
	}
	r.bot.write(dmE, eve, "hello?", r.c.Now())
	r.bot.write(dmA, alice, "are you there", r.c.Now().Add(time.Millisecond))
	r.run(3 * AwayEvery)
	if r.pub.n() != 0 {
		t.Fatalf("carried to a gone agent: %+v", r.pub.got)
	}
	byChannel := map[string]string{}
	for _, c := range r.bot.created {
		byChannel[c.channel] = c.text
	}
	if byChannel[dmE] != TextOther || byChannel[dmA] != TextGone || len(r.bot.created) != 2 {
		t.Fatalf("notices %+v", r.bot.created)
	}
}

// RT-6.67 step 1: a failure of the bot's access other than "no enabled bot" is asked
// again at the next list, a minute on, not ten.
func TestRT667AReaderFailureIsRetriedSoon(t *testing.T) {
	r := newRig(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now().Add(-time.Hour), PersonDM: true})
	r.bots.err = errors.New("mattermost: 502")
	r.run(time.Second)
	r.bots.err = nil
	r.bot.requests = nil
	r.run(2*RefreshEvery + FreshEvery)
	if len(r.bot.requests) == 0 {
		t.Fatal("not polled within two minutes after a failed access")
	}
}

// RT-6.67 step 6: a 429 from the account proof pauses every poll as any other.
func TestRT667A429FromTheProofPauses(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.err = &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 40 * time.Second, Err: errors.New("429")}
	r.bot.write(dmA, alice, "x", r.c.Now())
	r.bot.requests = nil
	r.run(RestFor + 2*FreshEvery) // the pause, then the DM's rest
	if len(r.bot.requests) < 3 || r.bot.requests[2].Sub(r.bot.requests[1]) < 40*time.Second {
		t.Fatalf("requests %v", r.bot.requests)
	}
	if r.pub.n() != 1 {
		t.Fatalf("published %d after the pause", r.pub.n())
	}
}

// RT-6.67 step 10: a full file index refuses the mark, logged once; the texts are
// carried.
func TestRT667AFullFileIndexIsLoggedOnce(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.kv.fullFiles = true
	for i := range 2 {
		r.bot.add(mm.Post{ID: id(fmt.Sprintf("full%d", i)), UserID: alice, ChannelID: dmA, Message: "f",
			CreateAt: r.c.Now().UnixMilli() + int64(i), FileIDs: []string{id("file")}, FileCount: 1})
	}
	r.run(2 * FreshEvery)
	if r.pub.n() != 2 || r.logs.count("the index of the DM file marks is full") != 1 {
		t.Fatalf("published %d, logged %d", r.pub.n(), r.logs.count("the index of the DM file marks is full"))
	}
}

// RT-6.67 step 12: the in-memory notices hold the newest MemoryNotes, the oldest
// going first.
func TestRT667TheMemoryNoticesAreBounded(t *testing.T) {
	h := &Handler{}
	for i := range MemoryNotes + 1 {
		h.remember(fmt.Sprintf("k%d", i), note{Reason: "x"})
	}
	if _, ok := h.notes["k0"]; ok || len(h.notes) != MemoryNotes {
		t.Fatalf("%d notes, the oldest kept %v", len(h.notes), ok)
	}
	if _, ok := h.notes[fmt.Sprintf("k%d", MemoryNotes)]; !ok {
		t.Fatal("the newest is not kept")
	}
}

// RT-6.67 step 1: a mark older than OverlapFor is read from the mark itself: a post
// at the mark, its seen key gone after the hour, is not carried twice.
func TestRT667NoOverlapForAnOldMark(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmA, alice, "once", r.c.Now())
	r.run(2 * FreshEvery)
	r.seen.mu.Lock()
	r.seen.m = map[string]string{}
	r.seen.mu.Unlock()
	r.h.mu.Lock()
	r.h.done = nil
	r.h.mu.Unlock()
	r.c.add(time.Hour)
	r.run(2 * FreshEvery)
	if got := r.carried(); got["once"] != 1 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 step 1: a 401 of the bot's token in the middle of a round ends the round
// (no call on the dropped client); the next list mints it anew and carries both DMs.
func TestRT667A401MidRoundEndsTheRound(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmA, alice, "one", r.c.Now())
	r.bot.write(dmC, carol, "two", r.c.Now().Add(time.Millisecond))
	r.bot.sinceErr = map[string]error{dmA: &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}}
	r.run(FreshEvery)
	if len(r.bots.forgot) != 1 {
		t.Fatalf("forgot %v", r.bots.forgot)
	}
	r.bot.sinceErr = nil
	r.run(RefreshEvery + 2*FreshEvery)
	if got := r.carried(); got["one"] != 1 || got["two"] != 1 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 step 6: a 401 of the admin token (the account proof) keeps the bot's
// client: nothing is forgotten, the post is judged again at the next round.
func TestRT667AnAdmin401KeepsTheBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.err = &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}
	r.bot.write(dmA, alice, "x", r.c.Now())
	r.run(RestFor + 3*FreshEvery)
	if len(r.bots.forgot) != 0 || r.pub.n() != 1 {
		t.Fatalf("forgot %v, published %d", r.bots.forgot, r.pub.n())
	}
}

// RT-6.67 step 3: a post whose judging keeps failing is given up once older than
// MaxAge: the watermark moves past it.
func TestRT667AFailingPostIsGivenUpAfterMaxAge(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: errors.New("the proof keeps failing")}
	p := r.bot.write(dmC, carol, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.run(2 * FreshEvery)
	if wm, _ := r.markAt(); wm < p.CreateAt {
		t.Fatalf("the mark %d stays before the stuck post %d", wm, p.CreateAt)
	}
	if r.logs.count("given up") != 1 {
		t.Fatal("not logged")
	}
}

// RT-6.67 step 1: agents without a bot cost the request bound only the requests
// made: 80 of them (refused from the bridge's records) leave a bot's 10 s cadence.
func TestRT667BotlessAgentsCostNoSlots(t *testing.T) {
	r := newRig(t)
	for i := range 80 {
		r.fresh(fmt.Sprintf("agent-n%02d", i))
	}
	r.bot.requests = nil
	for range 6 { // three minutes, the presences kept fresh
		r.fresh(agent)
		for i := range 80 {
			r.fresh(fmt.Sprintf("agent-n%02d", i))
		}
		r.run(30 * time.Second)
	}
	reqs := r.bot.requests
	for i := 1; i < len(reqs); i++ {
		if gap := reqs[i].Sub(reqs[i-1]); gap > 2*FreshEvery {
			t.Fatalf("a gap of %s between polls: %v", gap, reqs)
		}
	}
	if len(reqs) < 15 {
		t.Fatalf("%d polls in 3 minutes", len(reqs))
	}
}

// RT-6.67 step 5: a home channel that cannot be found for now is no "not a member":
// no notice, the next round carries the member's DM.
func TestRT667AnUnknownHomeChannelRetries(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.homes.err = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	r.bot.write(dmC, carol, "from a member", r.c.Now())
	r.run(2 * FreshEvery)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 {
		t.Fatalf("published %d, notices %v", r.pub.n(), r.bot.texts())
	}
	r.homes.err = nil
	r.run(RestFor + 2*FreshEvery)
	if r.pub.n() != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("published %d, notices %v", r.pub.n(), r.bot.texts())
	}
}

// RT-6.67 steps 1 and 12: after a restart an enabled bot whose agent sent no
// heartbeat since is polled from the list of enabled bots: its owner gets `gone`,
// a stranger `other`, never silence.
func TestRT667ARestartPollsTheEnabledBots(t *testing.T) {
	r := newRig(t)
	r.pres.mu.Lock()
	delete(r.pres.by, agent) // no heartbeat since the start
	r.pres.mu.Unlock()
	r.bots.enabled = []string{agent}
	r.run(AwayEvery + FreshEvery)
	r.bot.write(dmE, eve, "hello?", r.c.Now())
	r.bot.write(dmA, alice, "are you there", r.c.Now().Add(time.Millisecond))
	r.run(3 * AwayEvery)
	byChannel := map[string]string{}
	for _, c := range r.bot.created {
		byChannel[c.channel] = c.text
	}
	if r.pub.n() != 0 || byChannel[dmE] != TextOther || byChannel[dmA] != TextGone {
		t.Fatalf("published %d, notices %+v", r.pub.n(), r.bot.created)
	}
}

// RT-6.67 step 8: the limits count only what is carried or answered: 20 DMs to a
// gone agent (one notice `gone`) leave the owner's 12 a minute once it is back.
func TestRT667TheLimitsCountOnlyCarriedPosts(t *testing.T) {
	r := newRig(t)
	r.h.Keep = 2 * time.Hour
	r.started(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Bye, At: r.c.Now().Add(-3 * time.Hour), PersonDM: true})
	for i := range 20 {
		r.bot.write(dmA, alice, fmt.Sprintf("gone %d", i), r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.run(2 * AwayEvery)
	r.fresh(agent)
	for i := range PerAccount {
		r.bot.write(dmA, alice, fmt.Sprintf("back %d", i), r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.run(2 * FreshEvery)
	if r.pub.n() != PerAccount {
		t.Fatalf("published %d of %d after the agent came back", r.pub.n(), PerAccount)
	}
}

// RT-6.67 step 12: an absence ends when the agent is fresh again, a DM or not: the
// next absence tells `away` again, within the 24 h.
func TestRT667AwayAgainAfterTheAgentWasBack(t *testing.T) {
	r := newRig(t)
	r.started(t)
	away := func() {
		r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now().Add(-time.Hour), PersonDM: true})
	}
	away()
	r.bot.write(dmA, alice, "one", r.c.Now())
	r.run(2 * AwayEvery)
	r.fresh(agent) // back, no DM meanwhile
	r.run(RefreshEvery + time.Second)
	away()
	r.bot.write(dmA, alice, "two", r.c.Now())
	r.run(2 * AwayEvery)
	if texts := r.bot.texts(); len(texts) != 2 || texts[1] != TextAway {
		t.Fatalf("notices %v", texts)
	}
}

// RT-6.67 step 1: the overlap goes by Mattermost's clock: with Mattermost 20 min
// behind the bridge, a post of the mark's millisecond in another DM is still read.
func TestRT667TheOverlapGoesByMattermostsClock(t *testing.T) {
	r := newRig(t)
	r.bot.skew = -20 * time.Minute
	r.started(t)
	r.run(RefreshEvery) // a list of bots: the clock measured
	at := r.c.Now().Add(r.bot.skew)
	r.bot.write(dmA, alice, "first", at)
	r.run(2 * FreshEvery)
	r.bot.write(dmC, carol, "same millisecond", at)
	r.run(2 * FreshEvery)
	if got := r.carried(); got["first"] != 1 || got["same millisecond"] != 1 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 step 5: a home channel the bridge cannot have for good (Mattermost's
// 404, no channel known, a home it carries not, a channel more open than the home) is no membership: the member gets
// `other`, and the watermark moves on.
func TestRT667AGoneHomeChannelIsOther(t *testing.T) {
	for _, err := range []error{
		&mm.StatusError{Status: http.StatusNotFound, Err: errors.New("404")},
		fmt.Errorf("%w %q", homes.ErrNoChannel, "home"),
		fmt.Errorf("%w %q", homes.ErrNoHome, "home"),
		homes.ErrOpenChannel,
	} {
		r := newRig(t)
		r.started(t)
		r.homes.err = err
		p := r.bot.write(dmC, carol, "from a member", r.c.Now())
		r.run(2 * FreshEvery)
		if r.pub.n() != 0 || len(r.bot.texts()) != 1 || r.bot.texts()[0] != TextOther {
			t.Fatalf("%v: published %d, notices %v", err, r.pub.n(), r.bot.texts())
		}
		if wm, _ := r.markAt(); wm < p.CreateAt {
			t.Fatalf("%v: the mark %d stays before the post %d", err, wm, p.CreateAt)
		}
	}
}

// RT-6.67 step 1: a list of many bots never holds the polls back: with 300 away
// agents whose bot reads cost a request each (a minute of the bound), a fresh bot
// is still polled every 10 s or so.
func TestRT667AListOfBotsNeverHoldsThePollsBack(t *testing.T) {
	r := newRig(t)
	r.bots.costly = map[string]bool{}
	for i := range 300 {
		n := fmt.Sprintf("agent-m%03d", i)
		r.bots.costly[n] = true
		r.pres.set(n, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now(), PersonDM: true})
	}
	r.bot.requests = nil
	for range 6 { // three minutes, the presences kept fresh
		r.fresh(agent)
		r.run(30 * time.Second)
	}
	reqs := r.bot.requests
	for i := 1; i < len(reqs); i++ {
		// the list takes the whole bound here, so the polls stretch a little
		if gap := reqs[i].Sub(reqs[i-1]); gap > 20*time.Second {
			t.Fatalf("a gap of %s between polls: %v", gap, reqs)
		}
	}
	if len(reqs) < 12 {
		t.Fatalf("%d polls in 3 minutes", len(reqs))
	}
}

// RT-6.67 steps 3 and 9: a post that is `aged`, `gone` or `nohost` whatever its
// root is decided without reading the root.
func TestRT667NoRootReadWhenTheOutcomeIsKnown(t *testing.T) {
	r := newRig(t)
	r.h.Keep = 2 * time.Hour
	r.started(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Bye, At: r.c.Now().Add(-3 * time.Hour), PersonDM: true})
	mine := r.bot.write(dmA, alice, "root", r.c.Now())
	for i := range 20 {
		r.bot.add(mm.Post{ID: id(fmt.Sprintf("gr%02d", i)), UserID: alice, ChannelID: dmA, RootID: mine.ID,
			Message: "r", CreateAt: mine.CreateAt + int64(i) + 1})
	}
	r.run(2 * AwayEvery)
	if r.bot.rootReads != 0 {
		t.Fatalf("%d root reads for a gone agent", r.bot.rootReads)
	}
}

// RT-6.67 steps 7 and 8: the replies' root reads are bounded per account a minute
// by the limits, checked before the root is read.
func TestRT667RootReadsAreBounded(t *testing.T) {
	r := newRig(t)
	r.started(t)
	mine := r.bot.write(dmA, alice, "root", r.c.Now())
	for i := range 100 {
		r.bot.add(mm.Post{ID: id(fmt.Sprintf("rr%03d", i)), UserID: alice, ChannelID: dmA, RootID: mine.ID,
			Message: "r", CreateAt: mine.CreateAt + int64(i) + 1})
	}
	r.run(FreshEvery + time.Second)
	if r.bot.rootReads > PerAccount+1 {
		t.Fatalf("%d root reads in a minute", r.bot.rootReads)
	}
}

// RT-6.67 step 12: a notice that fails for a while (a 429) is not lost: the post
// is judged again and the notice goes out.
func TestRT667AFailedNoticeIsTriedAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.createErr = &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: time.Second, Err: errors.New("429")}
	r.bot.write(dmE, eve, "hello", r.c.Now())
	r.run(RestFor + 3*FreshEvery)
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextOther {
		t.Fatalf("notices %v", texts)
	}
}

// RT-6.67 step 1: a 429 on reading Mattermost's clock pauses the polls as any other.
func TestRT667A429OnTheClockPauses(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.mu.Lock()
	r.bot.timeErr = &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 40 * time.Second, Err: errors.New("429")}
	r.bot.mu.Unlock()
	r.run(RefreshEvery + time.Second) // the list measures the clock
	r.bot.requests = nil
	end := r.c.Now().Add(20 * time.Second)
	r.run(20 * time.Second)
	for _, at := range r.bot.requests {
		if at.Before(end) {
			t.Fatalf("polled during the pause: %v", r.bot.requests)
		}
	}
}

// RT-6.67 step 3: a post of one who may write, given up after 24 h, tells `aged` once.
func TestRT667AGivenUpPostTellsAged(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.bot.write(dmA, alice, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.run(3 * FreshEvery)
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextAged {
		t.Fatalf("notices %v", texts)
	}
}

// RT-6.67 steps 3 and 12: a notice that names a reason goes only to who may
// write: a post given up after 24 h before it was known who wrote it gets no
// notice, only the log line, and the watermark moves on.
func TestRT667ANoticeThatNamesAReasonGoesOnlyToWhoMayWrite(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{eve: &mm.StatusError{Status: http.StatusTooManyRequests, Err: errors.New("429")}}
	p := r.bot.write(dmE, eve, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.run(3 * AwayEvery)
	if texts := r.bot.texts(); len(texts) != 0 {
		t.Fatalf("notices %v", texts)
	}
	if wm, _ := r.markAt(); wm < p.CreateAt {
		t.Fatalf("the mark %d stays before the post %d", wm, p.CreateAt)
	}
}

// RT-6.67 steps 3 and 12: the give-up never waits on the notice: an owner's post
// that cannot be carried for 24 h, its `aged` notice failing too, is left and
// the mark moves on.
func TestRT667AGiveUpNeverWaitsOnTheNotice(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	p := r.bot.write(dmA, alice, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.bot.createFail = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	r.prover.always = map[string]error{alice: errors.New("the proof fails now")} // judged no further
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.run(3 * FreshEvery)
	if wm, _ := r.markAt(); wm < p.CreateAt {
		t.Fatalf("the mark %d stays before the post %d", wm, p.CreateAt)
	}
}

// RT-6.67 step 12: a post's notice is tried NoticeTries times, then the post is
// left (logged) and the mark moves on.
func TestRT667ANoticeIsTriedAFewTimes(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.createFail = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	p := r.bot.write(dmE, eve, "hello", r.c.Now())
	r.run(20 * FreshEvery)
	if r.bot.createTries != NoticeTries {
		t.Fatalf("tried %d times", r.bot.createTries)
	}
	if wm, _ := r.markAt(); wm < p.CreateAt {
		t.Fatalf("the mark %d stays before the post %d", wm, p.CreateAt)
	}
}

// RT-6.67 step 3: after a restart nothing is judged before the homes are read: a
// home member's DM waits and is carried then, never `other`.
func TestRT667NothingIsJudgedBeforeTheHomesAreRead(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.homes.notCaught = true
	r.homes.err = fmt.Errorf("%w %q", homes.ErrNoHome, "home")
	r.h = r.handler() // the restart
	r.bot.write(dmC, carol, "from a member", r.c.Now())
	r.bot.mu.Lock()
	r.bot.requests = nil
	r.bot.mu.Unlock()
	r.run(3 * FreshEvery)
	if r.pub.n() != 0 || len(r.bot.texts()) != 0 || len(r.bot.requests) != 0 {
		t.Fatalf("judged before the homes: published %d, notices %v, polls %d", r.pub.n(), r.bot.texts(), len(r.bot.requests))
	}
	if r.h.homeGone(fmt.Errorf("%w %q", homes.ErrNoHome, "home")) {
		t.Fatal("a home unknown before the homes are read counts as gone")
	}
	r.homes.notCaught, r.homes.err = false, nil
	r.run(3 * FreshEvery)
	if r.carried()["from a member"] != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("carried %v, notices %v", r.carried(), r.bot.texts())
	}
}

// RT-6.67 step 5: a home whose channel cannot be read now is no "not a member":
// a refused token, a timeout, a cancel are tried again, no notice; only a home
// the bridge carries no channel for, once the homes are read, is final.
func TestRT667OnlyAMissingHomeIsNoMembership(t *testing.T) {
	for _, tc := range []struct {
		name string
		err  error
	}{
		{"403", &mm.StatusError{Status: http.StatusForbidden, Err: errors.New("403")}},
		{"401", &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}},
		{"nats timeout", errors.New("nats: timeout")},
		{"canceled", fmt.Errorf("read: %w", context.Canceled)},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.started(t)
			r.homes.err = tc.err
			r.bot.write(dmC, carol, "from a member", r.c.Now())
			r.run(3 * FreshEvery)
			if r.pub.n() != 0 || len(r.bot.texts()) != 0 {
				t.Fatalf("published %d, notices %v", r.pub.n(), r.bot.texts())
			}
			r.homes.err = nil
			r.h.members = nil
			r.run(RestFor + 3*FreshEvery)
			if r.carried()["from a member"] != 1 || len(r.bot.texts()) != 0 {
				t.Fatalf("carried %v, notices %v", r.carried(), r.bot.texts())
			}
		})
	}
}

// RT-6.67 step 12: a 429 on the `away` notice pauses the polls as any other.
func TestRT667A429OnTheAwayNoticePauses(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Away, At: r.c.Now().Add(-time.Hour), PersonDM: true})
	r.bot.createErr = &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 3 * time.Minute, Err: errors.New("429")}
	r.bot.write(dmA, alice, "x", r.c.Now())
	for r.pub.n() == 0 {
		r.h.Step(context.Background())
	}
	r.bot.mu.Lock()
	r.bot.requests = nil
	r.bot.mu.Unlock()
	r.run(150 * time.Second)
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	if len(r.bot.requests) != 0 {
		t.Fatalf("polled during the pause: %v", r.bot.requests)
	}
}

// RT-6.67 step 1: the bot's access waits a pause out before it starts, so it holds
// its lock across no pause; a request costs a slot, a cached value does not: the
// client's own id (Me) takes none.
func TestRT667TheAccessWaitsThePauseOutAndACachedMeTakesNoSlot(t *testing.T) {
	r := newRig(t)
	var readEnd time.Time
	r.bots.after = func() { readEnd = r.c.Now() }
	r.started(t)
	if len(r.bot.meAt) != 1 || !r.bot.meAt[0].Equal(readEnd) {
		t.Fatalf("Me at %v, the access ended %v: a slot for no request", r.bot.meAt, readEnd)
	}
	pause := r.c.Now().Add(time.Minute)
	r.h.pausedTill = pause
	var starts []time.Time
	r.bots.before = func() { starts = append(starts, r.c.Now()) }
	r.h.refreshAt = time.Time{}
	r.run(2 * time.Minute)
	if len(starts) == 0 {
		t.Fatal("no access")
	}
	if starts[0].Before(pause) {
		t.Fatalf("the access started at %v, inside the pause till %v", starts[0], pause)
	}
}

// RT-6.67 step 12: the agents' last fresh times are kept no longer than the bots'
// keep time.
func TestRT667FreshTimesArePruned(t *testing.T) {
	r := newRig(t)
	r.h.Keep = time.Hour
	r.fresh("agent-old")
	r.run(RefreshEvery + time.Second)
	r.pres.mu.Lock()
	delete(r.pres.by, "agent-old")
	r.pres.mu.Unlock()
	r.c.add(2 * time.Hour)
	r.fresh(agent)
	r.run(RefreshEvery + time.Second)
	r.h.mu.Lock()
	_, kept := r.h.freshAt["agent-old"]
	r.h.mu.Unlock()
	if kept {
		t.Fatal("an absence older than the keep time is still kept")
	}
}

// RT-6.67 steps 2 and 5: a membership that cannot be read never makes the owner's
// DMs go out twice: the seen keys live an hour, the waiting post at most half of it.
func TestRT667AnUnreadMembershipNeverRepeatsTheOwnersDMs(t *testing.T) {
	r := newRig(t)
	r.seen.c, r.seen.ttl = r.c, time.Hour
	r.started(t)
	r.members.err = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	r.bot.write(dmC, carol, "from a member", r.c.Now())
	for i := range 13 {
		r.fresh(agent)
		r.run(time.Second)
		r.bot.write(dmA, alice, fmt.Sprintf("owner %d", i), r.c.Now())
		r.run(5*time.Minute - time.Second)
	}
	r.c.add(time.Minute)
	r.fresh(agent)
	r.h = r.handler() // a restart, the earliest seen keys gone
	r.run(3 * FreshEvery)
	for i := range 13 {
		if n := r.carried()[fmt.Sprintf("owner %d", i)]; n != 1 {
			t.Fatalf("owner %d carried %d times: %v", i, n, r.carried())
		}
	}
}

// RT-6.67 step 3: a 429 on an owner's post past 24 h is tried a few times before
// the post is given up, so after a restart `aged` still reaches who may write.
func TestRT667A429PastADayIsTriedAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.bot.write(dmA, alice, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.h = r.handler() // a restart: who may write is not known yet
	r.prover.err = &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 30 * time.Second, Err: errors.New("429")}
	for range 4 {
		r.fresh(agent)
		r.run(time.Minute)
	}
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextAged {
		t.Fatalf("notices %v", texts)
	}
}

// RT-6.67 step 3: the give-up after 24 h reaches who may write with `aged`, and a
// 429 that ends in a give-up pauses every round.
func TestRT667TheGiveUpTellsAgedAndPausesOnA429(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.bot.write(dmA, alice, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.prover.always = map[string]error{alice: &mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 3 * time.Minute, Err: errors.New("429")}}
	var last time.Time // the proof's last 429
	r.prover.onCall = func(string) { last = r.c.Now() }
	for r.logs.count("given up") == 0 {
		r.fresh(agent)
		r.h.Step(context.Background())
	}
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextAged {
		t.Fatalf("notices %v", texts)
	}
	// the notice after the give-up waited the give-up's 429 out
	if waited := r.bot.created[0].at.Sub(last); waited < 3*time.Minute {
		t.Fatalf("the give-up's 429 paused nothing: the notice %v after it", waited)
	}
}

// RT-6.67 step 3: a wait for the homes longer than a minute is logged, once.
func TestRT667ALongWaitForTheHomesIsLogged(t *testing.T) {
	r := newRig(t)
	r.homes.notCaught = true
	r.run(3 * time.Minute)
	if n := r.logs.count("the homes are not read yet"); n != 1 {
		t.Fatalf("logged %d times", n)
	}
}

// markAt is the watermark the record holds.
func (r *rig) markAt() (int64, error) {
	f := strings.Fields(string(r.kv.m[watermarkKey(agent)]))
	if len(f) == 0 {
		return 0, errors.New("no watermark")
	}
	return strconv.ParseInt(f[0], 10, 64)
}

// RT-6.67 steps 1 and 5: a failed post rests its DM a minute, the proof not asked
// meanwhile; the DM's order is kept, and another DM of the bot goes on.
func TestRT667AFailedPostRestsItsDMInOrder(t *testing.T) {
	r := newRig(t)
	r.started(t)
	asked := 0
	r.prover.onCall = func(a string) {
		if a == carol {
			asked++
		}
	}
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.bot.write(dmC, carol, "delete X", r.c.Now())
	r.bot.write(dmC, carol, "never mind", r.c.Now().Add(time.Second))
	r.run(time.Second)
	r.bot.write(dmA, alice, "meanwhile", r.c.Now())
	r.run(RestFor - 5*time.Second)
	if asked != 1 {
		t.Fatalf("the proof asked %d times during the rest", asked)
	}
	if got := r.carried(); got["meanwhile"] != 1 || got["delete X"] != 0 || got["never mind"] != 0 {
		t.Fatalf("carried %v", got)
	}
	delete(r.prover.always, carol)
	r.run(RestFor)
	var order []string
	for _, p := range r.pub.got {
		order = append(order, p.body["text"].(string))
	}
	if strings.Join(order, "|") != "meanwhile|delete X|never mind" {
		t.Fatalf("order %v", order)
	}
}

// RT-6.67 steps 1 and 5: five posts waiting in one DM, a proof that keeps failing,
// a restart every 25 minutes: each owner DM goes once, nothing is lost, and the
// waiting DM is carried in order once its proof reads.
func TestRT667WaitingPostsAndRestartsLoseOrRepeatNothing(t *testing.T) {
	r := newRig(t)
	r.seen.c, r.seen.ttl = r.c, time.Hour
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	for i := range 5 {
		r.bot.write(dmC, carol, fmt.Sprintf("carol %d", i), r.c.Now().Add(time.Duration(i)*time.Second))
	}
	owner := 0
	for step := range 30 { // 150 minutes
		r.fresh(agent)
		r.bot.write(dmA, alice, fmt.Sprintf("owner %d", owner), r.c.Now())
		owner++
		r.run(5 * time.Minute)
		if step%5 == 4 {
			r.h = r.handler() // a restart every 25 minutes
		}
	}
	delete(r.prover.always, carol)
	r.fresh(agent)
	r.run(RestFor + 3*FreshEvery)
	got := r.carried()
	for i := range owner {
		if n := got[fmt.Sprintf("owner %d", i)]; n != 1 {
			t.Fatalf("owner %d carried %d times", i, n)
		}
	}
	var carols []string
	for _, p := range r.pub.got {
		if text := p.body["text"].(string); strings.HasPrefix(text, "carol") {
			carols = append(carols, text)
		}
	}
	if strings.Join(carols, "|") != "carol 0|carol 1|carol 2|carol 3|carol 4" {
		t.Fatalf("carol's DMs %v", carols)
	}
	if f := strings.Fields(string(r.kv.m[watermarkKey(agent)])); len(f) != 1 {
		t.Fatalf("resting DMs left in the record: %v", f)
	}
}

// RT-6.67 step 1: at most MaxRests DMs rest: past them the oldest is given up
// (logged), and the bot's own mark is held back by none.
func TestRT667TheRestingDMsAreBounded(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	for i := range MaxRests + 1 {
		r.bot.write(id(fmt.Sprintf("dm%03dx", i)), carol, "waiting", r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.c.add(time.Second)
	p := r.bot.write(dmA, alice, "the owner", r.c.Now())
	r.run(2 * time.Minute) // 202 DMs at 5 requests a second
	if r.logs.count("too many DMs rest") != 1 {
		t.Fatalf("no give-up logged: %d rests, %q", len(r.h.bots[agent].rests), r.kv.m[watermarkKey(agent)][:40])
	}
	wm, _ := r.markAt()
	if f := strings.Fields(string(r.kv.m[watermarkKey(agent)])); wm < p.CreateAt || len(f)-1 != MaxRests || r.carried()["the owner"] != 1 {
		t.Fatalf("the mark %d, the owner's post %d, %d rests, carried %v", wm, p.CreateAt, len(f)-1, r.carried())
	}
}

// RT-6.67 step 1: 201 posts of a stranger push out no member's waiting DM.
func TestRT667StrangersPostsPushOutNoWaitingDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.bot.write(dmC, carol, "from a member", r.c.Now())
	r.run(time.Second)
	for i := range 201 {
		r.bot.write(dmE, eve, fmt.Sprintf("eve %d", i), r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.c.add(time.Second)
	for range 5 {
		r.fresh(agent)
		r.run(time.Minute)
	}
	delete(r.prover.always, carol)
	r.fresh(agent)
	r.run(RestFor + 2*FreshEvery)
	if r.carried()["from a member"] != 1 {
		t.Fatalf("the member's DM: %v", r.carried())
	}
}

// RT-6.67 step 1: a DM that cannot be read rests at its mark, which stays: the
// record grows by nothing, and no post is lost once it reads again.
func TestRT667AnUnreadableDMLosesNothing(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := r.bot.write(dmC, carol, "behind a broken read", r.c.Now())
	r.bot.sinceErr = map[string]error{dmC: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.run(FreshEvery)
	before := string(r.kv.m[watermarkKey(agent)])
	for range 20 {
		r.fresh(agent)
		r.bot.write(dmA, alice, "owner", r.c.Now())
		r.run(time.Minute)
	}
	f := strings.Fields(string(r.kv.m[watermarkKey(agent)]))
	if len(f) != 2 || !strings.HasSuffix(before, f[1]) {
		t.Fatalf("the record %v, before %q", f, before)
	}
	if ms, _ := strconv.ParseInt(strings.SplitN(f[1], "@", 2)[1], 10, 64); ms >= p.CreateAt {
		t.Fatalf("the DM's mark %d is past its post %d", ms, p.CreateAt)
	}
	r.bot.mu.Lock()
	r.bot.sinceErr = nil
	r.bot.mu.Unlock()
	r.fresh(agent)
	r.run(RestFor + 2*FreshEvery)
	if r.carried()["behind a broken read"] != 1 {
		t.Fatalf("lost: %v", r.carried())
	}
}

// RT-6.67 step 1: 60 resting DMs make no request while they rest, so the other
// bots keep their polls.
func TestRT667RestingDMsTakeNoPolls(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	for i := range 60 {
		r.bot.write(id(fmt.Sprintf("dm%03dx", i)), carol, "waiting", r.c.Now())
	}
	r.run(2 * FreshEvery) // each read once, then resting
	r.bot.mu.Lock()
	r.bot.requests = nil
	r.bot.mu.Unlock()
	r.fresh(agent)
	r.run(RestFor - 3*FreshEvery)
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	if n := len(r.bot.requests); n > 6 { // one list a round, no DM read
		t.Fatalf("%d requests while the DMs rest", n)
	}
}

// RT-6.67 step 1: a broken watermark record reads from the seen keys' hour back,
// logged once; the bot is not stopped.
func TestRT667ABrokenRecordReadsFromAnHourBack(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.kv.m[watermarkKey(agent)] = []byte("not a mark")
	r.h = r.handler()
	r.bot.write(dmA, alice, "after it", r.c.Now())
	r.run(3 * FreshEvery)
	if r.carried()["after it"] != 1 || r.logs.count("does not read") != 1 {
		t.Fatalf("carried %v, logged %d", r.carried(), r.logs.count("does not read"))
	}
	if wm, err := r.markAt(); err != nil || wm < r.c.Now().Add(-SeenKeep-time.Minute).UnixMilli() {
		t.Fatalf("the mark %d, %v", wm, err)
	}
}

// RT-6.67 step 7: a prompt answer waiting behind a resting post is noted judged at
// once, not carried later as a DM.
func TestRT667AnAnswerBehindARestingPostIsNoDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.bot.write(dmC, carol, "first", r.c.Now())
	ans := r.bot.write(dmC, carol, "yes", r.c.Now().Add(time.Second))
	r.claims[ans.ID] = true
	r.run(FreshEvery)
	delete(r.claims, ans.ID) // the prompt's claim lapsed meanwhile
	delete(r.prover.always, carol)
	r.fresh(agent)
	r.run(RestFor + 2*FreshEvery)
	if got := r.carried(); got["first"] != 1 || got["yes"] != 0 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 step 3: a 5xx on a post past 24 h is tried again as a 429 is.
func TestRT667A5xxPastADayIsTriedAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.bot.write(dmA, alice, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.h = r.handler()
	r.prover.err = &mm.StatusError{Status: http.StatusBadGateway, Err: errors.New("502")}
	for range 4 {
		r.fresh(agent)
		r.run(time.Minute)
	}
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextAged {
		t.Fatalf("notices %v", texts)
	}
}

// RT-6.67 step 1: a failed access to the bot is logged once per agent.
func TestRT667AFailedAccessIsLoggedOnce(t *testing.T) {
	r := newRig(t)
	r.bots.err = errors.New("admin: 500")
	r.run(5 * RefreshEvery)
	if n := r.logs.count("the agent's bot could not be read"); n != 1 {
		t.Fatalf("logged %d times", n)
	}
}

// RT-6.67 step 1: a post held by a failing membership read or a proof refused
// with a 401, restarts at 20 and 45 minutes, the seen keys gone after the hour:
// the owner's first DM goes out exactly once.
func TestRT667AHeldMarkOverTheHourRepeatsNoDM(t *testing.T) {
	for _, tc := range []struct {
		name string
		set  func(r *rig)
	}{
		{"membership", func(r *rig) {
			r.members.err = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
		}},
		{"proof 401", func(r *rig) {
			r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}}
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.seen.c, r.seen.ttl = r.c, time.Hour
			r.started(t)
			tc.set(r)
			r.bot.write(dmC, carol, "held", r.c.Now())
			r.run(time.Minute)
			r.bot.write(dmA, alice, "first", r.c.Now())
			for _, restartAt := range []time.Duration{20 * time.Minute, 45 * time.Minute, 70 * time.Minute} {
				for r.c.Now().Before(t0.Add(restartAt)) {
					r.fresh(agent)
					r.run(time.Minute)
				}
				r.h = r.handler()
			}
			r.fresh(agent)
			r.run(3 * FreshEvery)
			if n := r.carried()["first"]; n != 1 {
				t.Fatalf("the owner's first DM carried %d times", n)
			}
		})
	}
}

// RT-6.67 step 12: a memory past its bound drops its oldest entry, never all.
func TestRT667AFullMemoryDropsOnlyItsOldest(t *testing.T) {
	var b bounded[int]
	for i := range MemoryDone + 1 {
		b.set(fmt.Sprint(i), i)
	}
	if _, ok := b.get("0"); ok {
		t.Fatal("the oldest is kept")
	}
	if v, ok := b.get("1"); !ok || v != 1 {
		t.Fatal("more than the oldest went")
	}
}
