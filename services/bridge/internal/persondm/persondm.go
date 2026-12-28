// Package persondm carries a person's DM to an agent's own bot onto NATS (RT-6.67,
// steps 1 to 9 and 12) and posts the agent's reply there (step 11, reply.go;
// ADR-014 piece 10's amendment of 2026-12-27): the bridge polls
// the DMs of every enabled agent bot with that bot's own token, judges each new post
// once, and publishes what a person who may write to the agent wrote on
// <bus>.hu.dm.<agent>.<anchor> with inbound.EncodePost's body. Whatever it does not
// carry it tells the person in the DM with a fixed notice, once.
//
// Noticing (step 1) is a poll of the bot's channel list (GET /api/v4/users/me/channels,
// the D channels) and of the posts since the bot's watermark (`pdm.w.<agent>`) of each
// DM whose last post is newer: every 10 s while the agent's presence is fresh, every
// 60 s while it is away and its bot still enabled. The polls of all bots are spread
// over their period and share one bound of 5 Mattermost requests a second; with more
// bots than that bound holds the period stretches, logged once. A 429 pauses every
// poll for what Mattermost names. The bridge opens no WebSocket per bot: an open one
// changes the bot's Mattermost status.
//
// One goroutine runs every poll and judges every post (step 2): seen check, publish,
// seen key (`pdm.<post>` in the seen bucket), so no post is handled twice at once; a
// bridge that dies between publish and seen key carries it twice and the host drops
// the repeat by its key.
package persondm

import (
	"context"
	"errors"
	"hash/fnv"
	"log/slog"
	"math"
	"sort"
	"sync"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
	"github.com/nats-io/nats.go"
)

// The cadence and the bounds (RT-6.67 steps 1, 3, 5, 6 and 8).
const (
	FreshEvery   = 10 * time.Second // the poll of a bot whose agent's presence is fresh
	AwayEvery    = 60 * time.Second // the poll of a bot whose agent is away
	PerSecond    = 5                // Mattermost requests a second, over all bots
	RefreshEvery = time.Minute      // how often the list of bots is read again
	SweepEvery   = time.Hour        // how often the file marks past store.DMFileKeep are deleted
	// NotEnabledRetry is how long an agent without an enabled bot is not asked again.
	NotEnabledRetry = 10 * time.Minute
	// DefaultPause is a 429's wait when Mattermost names none.
	DefaultPause = 10 * time.Second
	MaxAge       = 24 * time.Hour   // older posts are not carried (as asks and prompts, RT-6.11)
	CacheFor     = 10 * time.Second // a proof, a membership, an account read
	PerAccount   = 12               // carried a minute per agent and account
	PerAgent     = 60               // carried a minute per agent
	NoticeAgain  = 24 * time.Hour   // the same notice again after this
	MemoryNotes  = 1024             // notices kept in memory when the bucket refuses
	MemoryDone   = 4096             // judged posts kept in memory beside their seen keys
	// RetryFresh is how soon an agent with a fresh presence and no enabled bot is asked again.
	RetryFresh = time.Minute
	// NoticeTries is how often a post's notice is tried before the post is left.
	NoticeTries = 3
	// RestFor is how long a DM rests from a post whose judging failed: no request
	// for it, its later posts wait, so their order is kept (step 1).
	RestFor = time.Minute
	// MaxRests bounds the resting DMs a bot's record lists.
	MaxRests = 200
	// SeenKeep is how long the seen keys hold (KV_BUS_BRIDGE_SEEN's max age): a
	// broken watermark record is read from that far back.
	SeenKeep = time.Hour
	// BusyTries is how often a 429 on a post past MaxAge is tried before giving up.
	BusyTries = 3
	// HomesWaitLog is how long Step waits for the homes before it logs that.
	HomesWaitLog = time.Minute
	// ListEvery is how often the enabled bots are listed (step 1).
	ListEvery = 10 * time.Minute
	// RefreshBatch is how many agents' bots a turn of Step reads before a poll.
	RefreshBatch = 5

	// FreshWindow is how young a presence must be for the agent to count as there.
	FreshWindow = presence.CrownWindow
)

// Bot is one agent's own bot as the reader uses it (mm.Client).
type Bot interface {
	Me(ctx context.Context) (string, error)
	MyChannels(ctx context.Context) ([]mm.Channel, error)
	PostsSince(ctx context.Context, channelID string, since int64) ([]mm.Post, error)
	PostByID(ctx context.Context, postID string) (mm.Post, error)
	GetUser(ctx context.Context, userID string) (mm.User, error)
	CreateQuiet(ctx context.Context, channelID, text, rootID string, props map[string]any) (string, error)
	ServerTime(ctx context.Context) (int64, error)
}

// ErrNoBot says an agent has no enabled bot (agentbots.ErrNotEnabled): asked again
// after NotEnabledRetry, or RetryFresh while its presence is fresh. Any other error
// of Bots.Reader is asked again at the next list.
var ErrNoBot = errors.New("persondm: the agent has no enabled bot")

// Bots gives an agent's enabled bot for reading, without keeping it alive
// (agentbots.Bots.Reader, RT-6.67 step 1); an error while it has none.
type Bots interface {
	// Reader charges each Mattermost request it makes, before it goes, to the
	// throttle ctx carries (mm.WithThrottle): the request bound.
	Reader(ctx context.Context, agent string) (Bot, error)
	// Enabled names the agents whose bot the bridge made and Mattermost holds
	// enabled, its requests charged as Reader's: polled whether or not a presence
	// came since the start (step 1).
	Enabled(ctx context.Context) ([]string, error)
	// Forget drops the bot's client after Mattermost refused its token (401).
	Forget(agent string)
}

// OpenPrompts names an agent's open permission prompts (permission.Handler.OpenIDs,
// RT-6.67 step 11).
type OpenPrompts interface {
	OpenIDs(agent string) []string
}

// Prover is the account proof the prompts use (permission.Handler.AnchorOf,
// RT-6.67 step 6): "" when the account binds nobody or no admin token checks it.
type Prover interface {
	AnchorOf(ctx context.Context, account string, cached bool) (string, error)
}

// Claimer says whether an open permission prompt in the DM takes the post as its
// answer (permission.Handler.Claims, RT-6.67 step 7); a yes from an edited post it
// takes with or without one.
type Claimer interface {
	Claims(dm string, post mm.Post) bool
	// Carried says whether a prompt's poll carried the post (permission.Handler.Carried):
	// it counted as it was then, and an edit after it gets no line.
	Carried(dm string, post mm.Post) bool
}

// Presence is the agents' presences (presence.Snapshot).
type Presence interface {
	Get(name string) (presence.Info, bool)
	Names() []string
	ServerNow() time.Time
	PresencesRead() bool
}

// Attest is the login service's attestations of the agents (presence.Attestations).
type Attest interface {
	Get(agent string) (presence.Attestation, bool)
	Last(agent string) (presence.Attestation, bool)
	Read() bool
}

// Members reads a channel membership with the admin token (mm.Client.Member).
type Members interface {
	Member(ctx context.Context, channelID, userID string) (bool, error)
}

// HomeIDs is a home's Mattermost channel id (homes.Set).
type HomeIDs interface {
	ChannelID(ctx context.Context, name string) (string, error)
	// CaughtUp says the homes were read to their end once: before it, every home
	// is unknown, so nothing is judged (step 3).
	CaughtUp() bool
}

// Publisher publishes and returns once the server took the message (inbound.Confirmed).
type Publisher interface {
	Publish(subject string, data []byte) error
	PublishMsg(m *nats.Msg) error // with headers (inbound.DMHeader)
}

// State is the reader's keys in the bridge's bucket (store.KV's PDM methods).
type State interface {
	PDM(ctx context.Context, key string) ([]byte, bool, error)
	SetPDM(ctx context.Context, key string, value []byte) error
	DeletePDM(ctx context.Context, key string) error
	// the marks of carried DMs with files (`pdm.c.<post>`, RT-6.67 step 10)
	MarkDMFile(ctx context.Context, post string, m store.DMFileMark) error
	SweepDMFiles(ctx context.Context, before time.Time) (int, error)
}

// Seen is the posts the reader noted (store.Seen's DM methods).
type Seen interface {
	DMPost(ctx context.Context, post string) (string, bool, error)
	MarkDMPost(ctx context.Context, post, value string) error
}

// Handler is the person-DM reader. Every field is set once before Run.
type Handler struct {
	Log    *slog.Logger
	Bots   Bots
	Prover Prover  // nil: nobody is proven, nothing is carried
	Claims Claimer // nil: no prompt claims a post (a yes from an edited post is never carried)
	// Edited sends the line on a yes from an edited post, the Teller the prompts'
	// poll shares (step 7); nil: the reader posts no such line.
	Edited      *permission.Teller
	Prompts     OpenPrompts // nil: no reply names an open prompt (RT-6.67 step 11)
	Presence    Presence    // required
	Attest      Attest      // required
	Members     Members     // nil: only the owner may write
	Homes       HomeIDs     // nil: only the owner may write
	Publisher   Publisher
	State       State
	Seen        Seen
	BusPrefix   string        // "bus"
	PropsPrefix string        // the bus's props prefix: `<prefix>dm_reply`, `<prefix>dm_notice`
	Keep        time.Duration // CB_BRIDGE_MM_BOT_KEEP: no presence within it is `gone`
	Now         func() time.Time
	// Deadline bounds a reply in its request worker (0: ReplyDeadline, RT-6.67 step 11).
	Deadline time.Duration
	// Sleep waits d or until ctx ends; the tests give a fake clock's.
	Sleep func(ctx context.Context, d time.Duration)

	bots       map[string]*botState
	refreshAt  time.Time
	sweepAt    time.Time
	nextSlot   time.Time // the request bound's next free slot
	pausedTill time.Time // a 429's pause
	stretched  bool      // the stretched period was logged
	lagged     bool      // a poll this refresh round started a period late
	filesFull  bool      // a full file index was logged

	mu          sync.Mutex
	anchors     map[string]cached[string]
	users       map[string]cached[mm.User]
	members     map[string]cached[bool]
	rates       map[string][]time.Time
	done        map[string]bool // the posts judged, beside their seen keys
	doneList    []string
	queue       []string      // the agents of a list of bots still to read
	writers     bounded[bool] // posts writer said yes for
	tries       bounded[int]  // failed notices per post
	busyTries   bounded[int]  // a 429 on a post past MaxAge, per post
	homesWait   time.Time     // since when Step waits for the homes
	homesLogged bool
	listed      []string               // the agents with an enabled bot, by the last list
	listAt      time.Time              // the next list
	freshAt     map[string]time.Time   // when each agent was last fresh at a list
	skew        time.Duration          // Mattermost's clock less the bridge's
	skewSet     bool                   // skew was measured once (a reply waits for it)
	skewAt      time.Time              // the next measure
	clockWarned bool                   // logged that Mattermost's clock was not read
	start       int64                  // ms, the reader's first start (`pdm.s`), 0 until read
	startDirty  bool                   // the first start is not written yet
	notes       map[string]note        // the in-memory fallback of the notice keys
	noteList    []string               // their order, oldest first
	replies     map[string][]stamp     // the agents' replies of the last minute (RT-6.67 step 11)
	replied     map[string]*replyDone  // the replies' request ids by agent and id
	attempts    map[string][]time.Time // the agents' reply attempts of the last minute
	inflight    int                    // the replies' posts running
	restWarned  map[string]bool        // agents whose record had a resting DM's mark that does not read
	posts       sync.WaitGroup         // those posts, for WaitPosts

	// slot guards nextSlot, pausedTill and skew: the replies (RT-6.67 step 11) take the
	// request bound from the request workers, the polls from Run.
	slot sync.Mutex
}

type cached[T any] struct {
	v  T
	at time.Time
}

// botState is one bot the reader polls.
type botState struct {
	agent   string
	bot     Bot
	me      string
	next    time.Time
	retryAt time.Time          // not enabled: asked again then
	logged  time.Time          // the last failure logged
	wm      int64              // the watermark this process holds, 0 before the first
	wmDirty bool               // its last write failed: written again at the next round
	rests   map[string]*dmRest // the DMs that rest, by channel
	floors  bounded[int64]     // DMs given up: read again only after this
	warned  bool               // a failed access was logged
}

func (h *Handler) now() time.Time {
	if h.Now != nil {
		return h.Now()
	}
	return time.Now()
}

func (h *Handler) sleep(ctx context.Context, d time.Duration) {
	if d <= 0 {
		return
	}
	if h.Sleep != nil {
		h.Sleep(ctx, d)
		return
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
	case <-t.C:
	}
}

func (h *Handler) keep() time.Duration {
	if h.Keep > 0 {
		return h.Keep
	}
	return 24 * time.Hour
}

// Run polls until ctx ends, then waits for the replies' posts still running
// (each bounded by PostFor, RT-6.67 step 11).
func (h *Handler) Run(ctx context.Context) {
	for ctx.Err() == nil {
		h.Step(ctx)
	}
	h.WaitPosts()
}

// Step is one turn of Run: the list of bots when it is due, then the poll of the
// bot most due, or a wait until one is. Nothing is judged before the presences
// and the attestations are read (RT-6.67 step 3): the posts wait in Mattermost.
func (h *Handler) Step(ctx context.Context) {
	if !h.Presence.PresencesRead() || !h.Attest.Read() || !h.homesRead() {
		h.sleep(ctx, time.Second)
		return
	}
	now := h.now()
	if !now.Before(h.refreshAt) && len(h.queue) == 0 {
		h.startRefresh(ctx, now)
		h.refreshAt = now.Add(RefreshEvery)
	}
	h.refreshBatch(ctx)
	if !now.Before(h.sweepAt) {
		h.sweepFiles(ctx, now)
		h.sweepAt = now.Add(SweepEvery)
	}
	b := h.due()
	wait := time.Duration(math.MaxInt64)
	if len(h.queue) == 0 {
		wait = h.refreshAt.Sub(now)
	}
	if b != nil {
		wait = min(wait, b.next.Sub(now))
	}
	if b == nil || wait > 0 {
		if len(h.queue) == 0 { // a refresh under way goes on at once
			h.sleep(ctx, wait)
		}
		return
	}
	due := b.next
	h.poll(ctx, b)
	h.schedule(b, due)
}

// sweepFiles deletes the file marks older than store.DMFileKeep (RT-6.67 step 10).
func (h *Handler) sweepFiles(ctx context.Context, now time.Time) {
	n, err := h.State.SweepDMFiles(ctx, now.Add(-store.DMFileKeep))
	if err != nil {
		h.Log.Warn("persondm: the old file marks were not swept; tried again in an hour", "error", err)
	}
	if n > 0 {
		h.Log.Info("persondm: old file marks swept", "marks", n)
	}
}

// due is the polled bot whose next poll is earliest; nil without one.
func (h *Handler) due() *botState {
	var out *botState
	for _, b := range h.bots {
		if b.bot == nil {
			continue
		}
		if out == nil || b.next.Before(out.next) || (b.next.Equal(out.next) && b.agent < out.agent) {
			out = b
		}
	}
	return out
}

// period is a bot's poll period by its agent's presence.
func (h *Handler) period(agent string) time.Duration {
	if info, ok := h.Presence.Get(agent); ok && presence.Fresh(info, h.Presence.ServerNow(), FreshWindow) {
		return FreshEvery
	}
	return AwayEvery
}

// schedule sets a bot's next poll one period after the one that was due; a poll
// that started a period late is the request bound stretching the period, and the
// next goes from now, logged once.
func (h *Handler) schedule(b *botState, due time.Time) {
	period, now := h.period(b.agent), h.now()
	b.next = due.Add(period)
	if now.Sub(due) > period {
		h.lagged = true
		if !h.stretched {
			h.stretched = true
			h.Log.Warn("persondm: more bots than 5 requests a second poll in their period; the polls stretch",
				"bots", len(h.bots), "period", period.String())
		}
	}
	if b.next.Before(now) {
		b.next = now
	}
}

// spread is where in its period a bot's first poll falls: by its name, so the
// polls of many bots spread over the period.
func spread(agent string, period time.Duration) time.Duration {
	f := fnv.New32a()
	_, _ = f.Write([]byte(agent))
	return time.Duration(float64(f.Sum32()) / (1 << 32) * float64(period)) // [0, period)
}

// refresh reads which agents have an enabled bot (RT-6.67 step 1): every agent with
// a presence within the keep time, asked through the reader's access, which neither
// sets a bot up nor keeps it alive; a bot the sweep disabled drops out here.
// refresh is one whole list of bots at once (startRefresh, then every batch).
func (h *Handler) refresh(ctx context.Context) {
	h.startRefresh(ctx, h.now())
	for len(h.queue) > 0 && ctx.Err() == nil {
		h.refreshBatch(ctx)
	}
}

// startRefresh begins a list of bots: every enabled bot, its agent there, away or
// gone, until the sweep disables it. The agents go into a queue that Step works
// off RefreshBatch at a time between polls, so a long list never holds the polls
// back; a bot no longer named is dropped now.
func (h *Handler) startRefresh(ctx context.Context, now time.Time) {
	if h.bots == nil {
		h.bots = map[string]*botState{}
	}
	if !h.lagged {
		h.stretched = false
	}
	h.lagged = false
	names := h.names(ctx, now)
	seen := map[string]bool{}
	for _, name := range names {
		seen[name] = true
	}
	for name := range h.bots {
		if !seen[name] {
			delete(h.bots, name)
		}
	}
	h.queue = names
}

// refreshBatch reads the bots of the next RefreshBatch agents of the queue.
func (h *Handler) refreshBatch(ctx context.Context) {
	n := min(RefreshBatch, len(h.queue))
	for _, name := range h.queue[:n] {
		h.refreshOne(ctx, name, h.now())
	}
	h.queue = h.queue[n:]
}

// names is every agent to poll: those with a presence and those whose bot
// Mattermost holds enabled (read every ListEvery, so a gone agent's bot is polled
// after a restart too), sorted. It also notes the agents fresh now (an absence's
// end for the `away` notice) and Mattermost's clock.
func (h *Handler) names(ctx context.Context, now time.Time) []string {
	if !now.Before(h.listAt) {
		listed, err := h.Bots.Enabled(mm.WithThrottle(ctx, h.take))
		if err != nil {
			h.Log.Warn("persondm: the enabled bots were not listed; polled by presence until the next list", "error", err)
		} else {
			h.listed, h.listAt = listed, now.Add(ListEvery)
		}
	}
	set := map[string]bool{}
	for _, n := range h.Presence.Names() {
		set[n] = true
	}
	for _, n := range h.listed {
		set[n] = true
	}
	out := make([]string, 0, len(set))
	h.mu.Lock()
	if h.freshAt == nil {
		h.freshAt = map[string]time.Time{}
	}
	for n := range set {
		out = append(out, n)
		if h.period(n) == FreshEvery {
			h.freshAt[n] = now
		}
	}
	for n, at := range h.freshAt {
		if now.Sub(at) > h.keep() {
			delete(h.freshAt, n) // the absence is older than the bots' keep time
		}
	}
	h.mu.Unlock()
	sort.Strings(out)
	return out
}

// mmNow is Mattermost's clock as the bridge last measured it (ServerTime at a
// list of bots): posts' times are compared with it, never with the bridge's.
func (h *Handler) mmNow() time.Time {
	h.slot.Lock() // the replies read it from the request workers (RT-6.67 step 11)
	defer h.slot.Unlock()
	return h.now().Add(h.skew)
}

// clockMeasured says whether Mattermost's clock was measured since the start: a
// reply before that asks again (RT-6.67 step 11).
func (h *Handler) clockMeasured() bool {
	h.slot.Lock()
	defer h.slot.Unlock()
	return h.skewSet
}

// measure reads Mattermost's clock through bot, once a list of bots.
func (h *Handler) measure(ctx context.Context, bot Bot, now time.Time) {
	if !now.Before(h.skewAt) {
		h.take(ctx)
		ms, err := bot.ServerTime(ctx)
		if err != nil {
			h.pauseOn(err)
			if !h.clockWarned {
				h.clockWarned = true
				h.Log.Warn("persondm: Mattermost's clock was not read; the bridge's own counts until it is", "error", err)
			}
			return
		}
		h.clockWarned = false
		h.slot.Lock()
		h.skew, h.skewSet = timeOf(ms).Sub(h.now()), true
		h.slot.Unlock()
		h.skewAt = now.Add(RefreshEvery)
	}
}

func (h *Handler) refreshOne(ctx context.Context, name string, now time.Time) {
	b := h.bots[name]
	if b == nil {
		b = &botState{agent: name}
		h.bots[name] = b
	}
	if b.bot == nil && now.Before(b.retryAt) {
		return
	}
	// finding a bot and minting its token are admin reads: each one made counts
	// toward the bound before it goes, a client held or a refusal from the
	// bridge's records none
	// a pause is waited out before the access, so its lock is never held across it
	h.sleep(ctx, h.pauseLeft())
	bot, err := h.Bots.Reader(mm.WithThrottle(ctx, h.take), name)
	if err != nil || bot == nil {
		h.noAccess(b, name, now, err)
		return
	}
	if b.bot == bot {
		h.measure(ctx, bot, now)
		return
	}
	b.warned = false
	me, err := bot.Me(ctx) // the client's cached id: no request, no slot
	if err != nil {
		b.retryAt = now.Add(RefreshEvery)
		return
	}
	first := b.bot == nil
	b.bot, b.me = bot, me
	h.measure(ctx, bot, now)
	if first {
		period := h.period(name)
		b.next = now.Add(spread(name, period))
	}
}

// take waits for the request bound's next slot (5 a second over all bots) and for a
// 429's pause.
func (h *Handler) take(ctx context.Context) { _ = h.wait(ctx) }

// boundKey marks a context of a request worker (an agent's reply, RT-6.67 step 11)
// with the latest time its Mattermost requests may wait for.
type boundKey struct{}

// wait is take that may refuse: under a request worker's bound (withBound) it never
// waits through a 429's pause nor for a slot past the bound, and answers errRetry;
// the reader's own rounds wait for every slot and always get nil.
func (h *Handler) wait(ctx context.Context) error {
	h.slot.Lock()
	now := h.now()
	at := latest(now, h.nextSlot, h.pausedTill)
	if bound, ok := ctx.Value(boundKey{}).(time.Time); ok && (h.pausedTill.After(now) || at.After(bound)) {
		h.slot.Unlock()
		return errRetry
	}
	h.nextSlot = at.Add(time.Second / PerSecond)
	h.slot.Unlock()
	h.sleep(ctx, at.Sub(now))
	return nil
}

// pauseLeft is what is left of a 429's pause, read under slot.
func (h *Handler) pauseLeft() time.Duration {
	h.slot.Lock()
	defer h.slot.Unlock()
	return h.pausedTill.Sub(h.now())
}

// paused says whether a 429's pause holds now: a reply makes no request then
// (RT-6.67 step 11).
func (h *Handler) paused() bool {
	h.slot.Lock()
	defer h.slot.Unlock()
	return h.pausedTill.After(h.now())
}

// withBound marks ctx as a request worker's, its waits bounded by d from now.
func (h *Handler) withBound(ctx context.Context, d time.Duration) context.Context {
	return context.WithValue(ctx, boundKey{}, h.now().Add(d))
}

// pauseOn pauses every poll after a 429 for what Mattermost named.
func (h *Handler) pauseOn(err error) {
	var st *mm.StatusError
	if !asStatus(err, &st) || st.Status != 429 {
		return
	}
	wait := st.RetryAfter
	if wait <= 0 {
		wait = DefaultPause
	}
	until := h.now().Add(wait)
	h.slot.Lock()
	defer h.slot.Unlock()
	if until.After(h.pausedTill) {
		h.pausedTill = until
		h.Log.Warn("persondm: Mattermost limits the requests; every poll waits", "wait", wait.String())
	}
}

// warn logs a bot's failure at most once a minute.
func (h *Handler) warn(b *botState, msg string, err error) {
	if now := h.now(); now.Sub(b.logged) >= time.Minute {
		b.logged = now
		h.Log.Warn(msg, "agent", b.agent, "error", err)
	}
}

func latest(ts ...time.Time) time.Time {
	var out time.Time
	for _, t := range ts {
		if t.After(out) {
			out = t
		}
	}
	return out
}

// noAccess is a bot without an access: not enabled (asked again later), or a
// failure (at the next list, logged once per agent until an access goes).
func (h *Handler) noAccess(b *botState, name string, now time.Time, err error) {
	if err != nil && !errors.Is(err, ErrNoBot) && !b.warned {
		b.warned = true
		h.Log.Warn("persondm: the agent's bot could not be read; tried again", "agent", name, "error", err)
	}
	if b.bot != nil {
		h.Log.Info("persondm: the agent's bot is not enabled; its DMs are not read", "agent", name)
	}
	b.bot, b.retryAt = nil, now // any other failure: at the next list
	if errors.Is(err, ErrNoBot) || err == nil {
		b.retryAt = now.Add(NotEnabledRetry)
		if h.period(name) == FreshEvery {
			b.retryAt = now.Add(RetryFresh) // a new agent's bot may come any moment
		}
	}
}

// homesRead says the homes were read to their end; a wait longer than
// HomesWaitLog is logged once.
func (h *Handler) homesRead() bool {
	if h.Homes == nil || h.Homes.CaughtUp() {
		h.homesWait, h.homesLogged = time.Time{}, false
		return true
	}
	now := h.now()
	if h.homesWait.IsZero() {
		h.homesWait = now
	}
	if !h.homesLogged && now.Sub(h.homesWait) > HomesWaitLog {
		h.homesLogged = true
		h.Log.Warn("persondm: the homes are not read yet; no DM is judged", "waited", now.Sub(h.homesWait).String())
	}
	return false
}
