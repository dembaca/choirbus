package persondm

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// clientPostBot is the rig's bot whose post goes through a real mm.Client.
type clientPostBot struct {
	*fakeBot
	c *mm.Client
}

func (b clientPostBot) CreateQuiet(ctx context.Context, ch, text, root string, props map[string]any) (string, error) {
	return b.c.CreateQuiet(ctx, ch, text, root, props)
}

// RT-6.67 step 11: Mattermost refusing the post (400) is `text`, as mm.Client
// gives it.
func TestRT667MattermostsRefusalOfThePostIsText(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusBadRequest)
		_, _ = io.WriteString(w, `{"id":"api.post.create_post.bad","message":"bad","status_code":400}`)
	}))
	defer srv.Close()
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bots.bots[agent] = clientPostBot{r.bot, mm.New(srv.URL, "tok")}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "text" {
		t.Fatalf("a 400 on the post: %v %q", err, codeOf(err))
	}
}

// RT-6.67 step 11: the pause is read under its lock while replies set it.
func TestRT667ThePauseIsReadUnderItsLock(t *testing.T) {
	r := newRig(t)
	r.started(t)
	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			select {
			case <-stop:
				return
			default:
				r.h.pauseOn(&mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: time.Millisecond,
					Err: errors.New("429")})
			}
		}
	}()
	r.run(3 * RefreshEvery)
	close(stop)
	wg.Wait()
}

// RT-6.67 step 11: the lookup for a request id's post reads the DM's last 15
// minutes on Mattermost's clock.
func TestRT667TheLookupReadsFifteenMinutesOnMattermostsClock(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bot.mu.Lock()
	r.bot.skew = time.Hour
	r.bot.mu.Unlock()
	r.run(RefreshEvery + FreshEvery) // Mattermost's clock measured again
	if r.h.mmNow().Sub(r.c.Now()) < 50*time.Minute {
		t.Fatal("the skew is not measured")
	}
	var since []int64
	r.bots.bots[agent] = sinceBot{r.bot, &since}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); err != nil {
		t.Fatal(err)
	}
	want := r.h.mmNow().Add(-ReplyLookback).UnixMilli()
	if len(since) != 1 || since[0] > want || want-since[0] > 10_000 {
		t.Fatalf("read since %v, want about %d", since, want)
	}
}

// sinceBot records each PostsSince's mark.
type sinceBot struct {
	*fakeBot
	since *[]int64
}

func (b sinceBot) PostsSince(ctx context.Context, ch string, since int64) ([]mm.Post, error) {
	*b.since = append(*b.since, since)
	return b.fakeBot.PostsSince(ctx, ch, since)
}

// RT-6.67 step 11: the lookups are bounded per agent and minute: past them a reply
// asks again and Mattermost is not asked.
func TestRT667TheLookupsAreBoundedPerAgent(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	var since []int64
	r.bots.bots[agent] = sinceBot{r.bot, &since}
	codes := map[string]int{}
	for i := range 60 {
		_, err := r.askID(t, fmt.Sprint("req-many-", i), replyTo("alice", "hi", ""))
		codes[codeOf(err)]++
	}
	if len(since) > LookupsPerMinute || len(r.replies()) != RepliesPerMinute {
		t.Fatalf("%d lookups, %d posts, %v", len(since), len(r.replies()), codes)
	}
}

// RT-6.67 step 11: a request id whose post may be stored gets no final refusal
// while the lookup cannot run: the lookup refused (also after a restart), or the
// bot no longer given.
func TestRT667ABegunPostGetsNoFinalRefusal(t *testing.T) {
	for name, cut := range map[string]func(r *rig){
		"the lookup refused": func(r *rig) {
			r.bot.mu.Lock()
			r.bot.sinceErr = map[string]error{dmA: &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}}
			r.bot.mu.Unlock()
		},
		"the bot not given": func(r *rig) { r.bots.err = ErrNoBot },
		"the lookup refused after a restart": func(r *rig) {
			r.h = r.handler() // nothing of the request id in memory
			r.run(RefreshEvery + FreshEvery)
			r.bot.mu.Lock()
			r.bot.sinceErr = map[string]error{dmA: &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}}
			r.bot.mu.Unlock()
		},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			r.started(t)
			r.carriedDM(t, dmA, alice, "please look")
			lose := true
			r.bots.bots[agent] = listingBot{fakeBot: r.bot, lose: &lose}
			if _, err := r.askID(t, "req-begun", replyTo("alice", "once", "")); codeOf(err) != "retry" {
				t.Fatalf("the lost answer: %v", err)
			}
			cut(r)
			r.unpause()
			if _, err := r.askID(t, "req-begun", replyTo("alice", "once", "")); codeOf(err) != "retry" {
				t.Fatalf("the resend: %v %q", err, codeOf(err))
			}
		})
	}
}

// RT-6.67 step 11: only the bot's own post with the request id is the request's
// post: a person's post with that mark is not.
func TestRT667TheFoundPostIsTheBotsOwn(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	planted := mm.Post{ID: id("planted"), UserID: alice, ChannelID: dmA, CreateAt: r.c.Now().UnixMilli(),
		UpdateAt: r.c.Now().UnixMilli(), Props: map[string]any{"cb_dm_reply": "req-mark"}}
	r.bot.add(planted)
	got, err := r.askID(t, "req-mark", replyTo("alice", "mine", ""))
	if err != nil || got == planted.ID || len(r.replies()) != 1 {
		t.Fatalf("%v %q, %d posts", err, got, len(r.replies()))
	}
}

// RT-6.67 step 11: an open prompt's id is compared without markdown's emphasis,
// zero-width characters and soft hyphens.
func TestRT667AnOpenPromptsIDIsComparedPlain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.Prompts = openPrompts{"abcde"}
	for _, text := range []string{"yes ab**c**de", "yes ab\u200bcde", "yes ab\u00adcde", "yes _abcde_", "yes ab`c`de"} {
		r.c.add(time.Minute)
		if _, err := r.ask(t, agent, replyTo("alice", text, "")); codeOf(err) != "text" {
			t.Fatalf("%q: %v", text, err)
		}
	}
}

// RT-6.67 step 11: a request id stays with the DM and account of its first try:
// the anchor bound to another account since, a later try posts nothing.
func TestRT667ARequestIDStaysWithItsFirstDM(t *testing.T) {
	for name, first := range map[string]func(r *rig){
		"before its post": func(r *rig) {
			r.bots.err = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
		},
		"its post refused": func(r *rig) { r.bot.createErr = &mm.StatusError{Status: http.StatusBadGateway, Err: errors.New("502")} },
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			r.started(t)
			r.carriedDM(t, dmA, alice, "please look")
			first(r)
			if _, err := r.askID(t, "req-first", replyTo("alice", "hi", "")); codeOf(err) != "retry" {
				t.Fatalf("the first try: %v", err)
			}
			r.bots.err = nil
			r.unpause()
			raw, _ := json.Marshal(lastDM{Anchor: "alice", Account: carol, Channel: dmC, At: r.c.Now().UnixMilli()})
			r.kv.m[lastKey(agent, "alice")] = raw
			r.prover.anchors[carol] = "alice"
			if _, err := r.askID(t, "req-first", replyTo("alice", "hi", "")); codeOf(err) != "unbound" || len(r.replies()) != 0 {
				t.Fatalf("after the new binding: %v, %+v", err, r.replies())
			}
		})
	}
}

// RT-6.67 step 11: a resend of a request id gets its first try's post, whatever it
// names; nothing more is posted.
func TestRT667AResendGetsTheFirstTrysPost(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.carriedDM(t, dmC, carol, "me too")
	first, err := r.askID(t, "req-same", replyTo("alice", "to alice", ""))
	if err != nil {
		t.Fatal(err)
	}
	again, err := r.askID(t, "req-same", replyTo("carol", "to carol", ""))
	if err != nil || again != first || len(r.replies()) != 1 {
		t.Fatalf("%v %q (first %q), %+v", err, again, first, r.replies())
	}
}

// RT-6.67 step 11: the length is checked again once links and mentions are made
// safe.
func TestRT667TheLengthIsCheckedOnceMadeSafe(t *testing.T) {
	raw := strings.Repeat("@all ", MaxReplyText/5)
	if utf8.RuneCountInString(raw) > MaxReplyText ||
		utf8.RuneCountInString(mirror.DefuseMentions(linkguard.Guard(raw))) <= maxPostText {
		t.Fatal("the text does not grow past Mattermost's limit")
	}
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	if _, err := r.ask(t, agent, replyTo("alice", raw, "")); codeOf(err) != "too_long" {
		t.Fatalf("%v", err)
	}
}

// slotProver is the rig's prover that fills the request bound after its answer.
type slotProver struct {
	*fakeProver
	after func()
}

func (p slotProver) AnchorOf(ctx context.Context, account string, cached bool) (string, error) {
	a, err := p.fakeProver.AnchorOf(ctx, account, cached)
	p.after()
	return a, err
}

// RT-6.67 step 11: the post takes a slot of the request bound: one past the
// reply's hold asks again and posts nothing.
func TestRT667ThePostTakesASlot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.c.add(CacheFor + time.Second)
	r.h.Prover = slotProver{r.prover, func() {
		r.h.slot.Lock()
		r.h.nextSlot = r.c.Now().Add(10 * time.Second)
		r.h.slot.Unlock()
	}}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" || len(r.replies()) != 0 {
		t.Fatalf("%v, %+v", err, r.replies())
	}
}

// RT-6.67 step 11: a reply never waits through a pause, a short one either.
func TestRT667AReplyNeverWaitsThroughAShortPause(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.slot.Lock()
	r.h.pausedTill = r.c.Now().Add(300 * time.Millisecond)
	r.h.slot.Unlock()
	asks := r.bots.asks
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" || r.bots.asks != asks {
		t.Fatalf("%v, %d asks", err, r.bots.asks-asks)
	}
}

// panicBot is the rig's bot whose post panics.
type panicBot struct{ *fakeBot }

func (panicBot) CreateQuiet(context.Context, string, string, string, map[string]any) (string, error) {
	panic("post")
}

// RT-6.67 step 11: the posts are waited for at the bridge's end (WaitPosts); a post
// that panics is logged and asks again; at most MaxPostsInFlight run at once.
func TestRT667ThePostsAreWaitedForAndBounded(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.Deadline = 20 * time.Millisecond
	hold := make(chan struct{})
	r.bots.bots[agent] = listingBot{fakeBot: r.bot, hold: hold}
	if _, err := r.askID(t, "req-held", replyTo("alice", "held", "")); codeOf(err) != "retry" {
		t.Fatalf("a held post: %v", err)
	}
	waited := make(chan struct{})
	go func() { r.h.WaitPosts(); close(waited) }()
	select {
	case <-waited:
		t.Fatal("WaitPosts did not wait for the running post")
	case <-time.After(50 * time.Millisecond):
	}
	close(hold)
	select {
	case <-waited:
	case <-time.After(5 * time.Second):
		t.Fatal("WaitPosts did not end with the post")
	}
	r.h.Deadline = 0
	r.bots.bots[agent] = panicBot{r.bot}
	if _, err := r.askID(t, "req-panic", replyTo("alice", "panic", "")); codeOf(err) != "retry" {
		t.Fatalf("a post that panics: %v", err)
	}
	r.h.WaitPosts()
	if r.logs.count("failed while it was posted") != 1 {
		t.Fatal("the panic is not logged")
	}
	r.bots.bots[agent] = r.bot
	before := len(r.replies())
	r.h.mu.Lock()
	r.h.inflight = MaxPostsInFlight
	r.h.mu.Unlock()
	if _, err := r.askID(t, "req-full", replyTo("alice", "full", "")); codeOf(err) != "retry" || len(r.replies()) != before {
		t.Fatalf("past the posts in flight: %v, %+v", err, r.replies())
	}
}

// RT-6.67 step 11: through the request table over NATS, a reply is posted and its
// answer carries the post's id.
func TestRT667AReplyThroughTheRequestTableCarriesThePostID(t *testing.T) {
	srv, err := natsserver.NewServer(&natsserver.Options{Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	rq := &requests.Handler{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Prefix: "req",
		Handlers: map[string]requests.Piece{"persondm": r.h.Reply}}
	go func() { _ = rq.Run(ctx, nc) }()
	sub, err := nc.SubscribeSync("deliver." + agent + ".req.>")
	if err != nil {
		t.Fatal(err)
	}
	payload, _ := json.Marshal(replyTo("alice", "hello", ""))
	body, _ := json.Marshal(requests.Request{V: 1, Request: "0123456789abcdef", Kind: "persondm", Payload: payload})
	var a requests.Answer
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if err := nc.Publish("req.persondm."+agent, body); err != nil {
			t.Fatal(err)
		}
		if m, err := sub.NextMsg(300 * time.Millisecond); err == nil && json.Unmarshal(m.Data, &a) == nil {
			break
		}
	}
	var res struct {
		Post string `json:"post"`
	}
	if a.Error != "" || json.Unmarshal(a.Result, &res) != nil || res.Post == "" || len(r.replies()) != 1 {
		t.Fatalf("the answer %+v, %+v", a, r.replies())
	}
	if p := r.bot.byID[res.Post]; p.Props["cb_dm_reply"] != "0123456789abcdef" {
		t.Fatalf("the answer's post %+v", p)
	}
}
