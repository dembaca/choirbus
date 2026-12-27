package persondm

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"net/http"
	"sync"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

var nreq int

// ask sends the agent's reply request as the request scaffold hands it over: the
// agent is the subject's last token.
func (r *rig) ask(t *testing.T, from string, payload map[string]any) (string, error) {
	t.Helper()
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatal(err)
	}
	nreq++
	out, err := r.h.Reply(context.Background(), from, requests.Request{V: 1, Request: fmt.Sprintf("r%d", nreq),
		Kind: "persondm", Payload: raw})
	if err != nil {
		return "", err
	}
	var res struct {
		V    int    `json:"v"`
		Post string `json:"post"`
	}
	if len(out) != 1 || json.Unmarshal(out[0].Result, &res) != nil || res.V != 1 || res.Post == "" {
		t.Fatalf("the answer: %+v", out)
	}
	return res.Post, nil
}

func replyTo(to, text, root string) map[string]any {
	return map[string]any{"op": "reply", "to": to, "text": text, "root": root}
}

// carriedDM is the rig after alice's DM was carried to the agent: that post.
func (r *rig) carriedDM(t *testing.T, ch, who, text string) mm.Post {
	t.Helper()
	n := r.pub.n()
	p := r.bot.write(ch, who, text, r.c.Now())
	r.run(3 * FreshEvery)
	if r.pub.n() != n+1 {
		t.Fatalf("not carried: %d", r.pub.n())
	}
	return p
}

func (r *rig) replies() []created {
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	var out []created
	for _, c := range r.bot.created {
		if _, ok := c.props["cb_dm_reply"]; ok {
			out = append(out, c)
		}
	}
	return out
}

// RT-6.67 step 11: no reply to a person who has no DM to this agent carried; a DM
// carried to the agent opens it, in that DM, under the person's post.
func TestRT667AReplyNeedsACarriedDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); !errors.Is(err, errNoDM) {
		t.Fatalf("without a DM: %v", err)
	}
	p := r.carriedDM(t, dmA, alice, "please look")
	if _, err := r.ask(t, agent, replyTo("carol", "hello", "")); !errors.Is(err, errNoDM) {
		t.Fatalf("to a member who did not write: %v", err)
	}
	if _, err := r.ask(t, agent, replyTo("alice", "looking", p.ID)); err != nil {
		t.Fatal(err)
	}
	got := r.replies()
	if len(got) != 1 || got[0].channel != dmA || got[0].root != p.ID || got[0].text != "looking" {
		t.Fatalf("the reply: %+v", got)
	}
	if !strings.Contains(errNoDM.Error(), "ask_human") {
		t.Fatal("the refusal names no way to the person")
	}
}

// RT-6.67 step 11: 24 h after the person's last carried DM the reply is refused,
// and the refusal names ask_human; the stale key is gone.
func TestRT667AReplyAfter24hNamesAskHuman(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.c.add(23 * time.Hour)
	if _, err := r.ask(t, agent, replyTo("alice", "still here", "")); err != nil {
		t.Fatalf("within 24 h: %v", err)
	}
	r.c.add(time.Hour + time.Minute)
	_, err := r.ask(t, agent, replyTo("alice", "late", ""))
	if !errors.Is(err, errAged) || !strings.Contains(err.Error(), "ask_human") {
		t.Fatalf("after 24 h: %v", err)
	}
	if _, ok := r.kv.m[lastKey(agent, "alice")]; !ok {
		t.Fatal("the old key was deleted: a carry in between would lose its fresh one")
	}
	if len(r.replies()) != 1 {
		t.Fatalf("replies %+v", r.replies())
	}
	// a new DM opens the 24 h again
	r.fresh(agent)
	r.run(time.Minute) // the reader's rounds after the clock moved
	r.carriedDM(t, dmA, alice, "one more thing")
	if _, err := r.ask(t, agent, replyTo("alice", "on it", "")); err != nil {
		t.Fatal(err)
	}
}

// RT-6.67 step 11: the account must still bind the anchor, read uncached and held
// 10 s as for a carry.
func TestRT667AReplyNeedsTheBindingStill(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.prover.anchors[alice] = "mallory"
	r.c.add(CacheFor + time.Second)
	calls := r.prover.calls
	if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); !errors.Is(err, errBind) {
		t.Fatalf("a rebound account: %v", err)
	}
	if r.prover.calls != calls+1 || r.prover.cached[len(r.prover.cached)-1] {
		t.Fatalf("the proof was not read fresh: calls %d, cached %v", r.prover.calls-calls, r.prover.cached)
	}
	if len(r.replies()) != 0 {
		t.Fatalf("posted %+v", r.replies())
	}
}

// RT-6.67 step 11: `to` names the person the reply goes to; a root of another DM,
// another person's post, a notice or an unknown post is refused.
func TestRT667AReplyGoesOnlyToThatPerson(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	pc := r.carriedDM(t, dmC, carol, "me too")
	pe := r.bot.write(dmE, eve, "a stranger", r.c.Now())
	notice := mm.Post{ID: id("anotice"), UserID: botMe, ChannelID: dmA, Props: map[string]any{"cb_dm_notice": true}}
	r.bot.add(notice)
	under := mm.Post{ID: id("underc"), UserID: carol, ChannelID: dmC, RootID: pc.ID}
	r.bot.add(under)
	// alice's own post outside her DM, and the agent's reply in carol's DM
	inHome := mm.Post{ID: id("alicehome"), UserID: alice, ChannelID: "chan-home"}
	r.bot.add(inHome)
	toCarol := mm.Post{ID: id("tocarol"), UserID: botMe, ChannelID: dmC, Props: map[string]any{"cb_dm_reply": true}}
	r.bot.add(toCarol)
	noticeC := mm.Post{ID: id("cnotice"), UserID: botMe, ChannelID: dmC, Props: map[string]any{"cb_dm_notice": true}}
	r.bot.add(noticeC)
	prompt := mm.Post{ID: id("aprompt"), UserID: botMe, ChannelID: dmA, Message: "Bash: ls"}
	r.bot.add(prompt)
	for name, root := range map[string]string{"carol's post": pc.ID, "a reply in carol's DM": under.ID,
		"eve's post": pe.ID, "a notice in carol's DM": noticeC.ID, "a prompt": prompt.ID, "no post": id("nosuchpost"),
		"alice's post in the home": inHome.ID, "the agent's reply to carol": toCarol.ID} {
		r.c.add(time.Minute) // every request counts against the minute's six
		if _, err := r.ask(t, agent, replyTo("alice", "hi", root)); !errors.Is(err, errRoot) {
			t.Fatalf("root %s: %v", name, err)
		}
	}
	if _, err := r.ask(t, agent, replyTo("eve", "hi", "")); !errors.Is(err, errNoDM) {
		t.Fatalf("to a stranger: %v", err)
	}
	if _, err := r.ask(t, agent, replyTo("carol", "hi", under.ID)); err != nil {
		t.Fatalf("carol under her own thread: %v", err)
	}
	got := r.replies()
	if len(got) != 1 || got[0].channel != dmC || got[0].root != pc.ID {
		t.Fatalf("replies %+v", got)
	}
}

// RT-6.67 step 11: at most 6 replies a minute per agent.
func TestRT667AtMostSixRepliesAMinute(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	for i := range RepliesPerMinute {
		if _, err := r.ask(t, agent, replyTo("alice", fmt.Sprint("reply ", i), "")); err != nil {
			t.Fatalf("reply %d: %v", i, err)
		}
	}
	if _, err := r.ask(t, agent, replyTo("alice", "one more", "")); !errors.Is(err, errRate) {
		t.Fatalf("the seventh: %v", err)
	}
	r.c.add(time.Minute)
	if _, err := r.ask(t, agent, replyTo("alice", "a minute later", "")); err != nil {
		t.Fatal(err)
	}
	if len(r.replies()) != RepliesPerMinute+1 {
		t.Fatalf("replies %d", len(r.replies()))
	}
}

// RT-6.67 step 11: the reply is posted by the agent's own bot through the reader's
// access or not at all (the handler holds no other poster): without an enabled
// bot it is `no_bot`; a reader that fails at Mattermost (a 429, a 5xx) or refuses
// while a revoke is owed is no missing bot and asks again; nothing is posted
// either way.
func TestRT667AReplyIsNeverPostedByTheBridgeBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bots.err = ErrNoBot
	if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); codeOf(err) != "no_bot" {
		t.Fatalf("without the agent's bot: %v", err)
	}
	for _, status := range []int{http.StatusTooManyRequests, http.StatusServiceUnavailable} {
		r.bots.err = &mm.StatusError{Status: status, Err: errors.New("busy")}
		if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); codeOf(err) != "retry" {
			t.Fatalf("a reader failing with %d: %v", status, err)
		}
		r.unpause()
	}
	// the access refusing while a revoke of the reader's token is owed
	r.bots.err = errors.New("agentbots: a revoke of the DM reader's token is still owed")
	if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); codeOf(err) != "retry" {
		t.Fatalf("a reader whose revoke is owed: %v", err)
	}
	if len(r.replies()) != 0 {
		t.Fatalf("posted %+v", r.replies())
	}
	r.bots.err = nil
	if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); err != nil || len(r.replies()) != 1 {
		t.Fatalf("with it: %v %+v", err, r.replies())
	}
}

// RT-6.67 step 11: the text is protected as every text for people: links guarded,
// mentions defused (mm.Client's post adds linkguard.Finished); over 16,000
// characters it is refused.
func TestRT667AReplysLinksAreGuardedAndMentionsDefused(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	raw := "@channel see [https://good.example/log](https://evil.example/x) and @alice"
	want := mirror.DefuseMentions(linkguard.Guard(raw))
	if linkguard.Guard(raw) == raw || mirror.DefuseMentions(raw) == raw {
		t.Fatal("the protection changes nothing here")
	}
	if _, err := r.ask(t, agent, replyTo("alice", raw, "")); err != nil {
		t.Fatal(err)
	}
	if got := r.replies(); len(got) != 1 || got[0].text != want {
		t.Fatalf("posted %+v, want %q", got, want)
	}
	if _, err := r.ask(t, agent, replyTo("alice", strings.Repeat("x", MaxReplyText+1), "")); err == nil {
		t.Fatal("a text over 16,000 characters was taken")
	}
}

// RT-6.67 steps 7 and 11: the reply goes with set_online=false (the Bot's only post
// is CreateQuiet; mm's TestRT667CreateQuietPassesSetOnlineFalse pins its query) and its
// mark `<prefix>dm_reply`, so the person's reply under it is carried.
func TestRT667AReplyIsQuietAndMarkedAndAnswerable(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	post, err := r.ask(t, agent, replyTo("alice", "done, see the build", ""))
	if err != nil {
		t.Fatal(err)
	}
	got := r.replies()
	if len(got) != 1 || got[0].props["cb_dm_reply"] != fmt.Sprintf("r%d", nreq) || got[0].root != "" {
		t.Fatalf("the reply: %+v", got)
	}
	n := r.pub.n()
	r.bot.add(mm.Post{ID: id("underreplyp"), UserID: alice, ChannelID: dmA, RootID: post, Message: "thanks",
		CreateAt: r.c.Now().UnixMilli() + 1})
	r.run(3 * FreshEvery)
	if r.pub.n() != n+1 || r.pub.got[n].body["mm_root"] != post {
		t.Fatalf("the person's reply under it: %d %+v", r.pub.n()-n, r.pub.got[n:])
	}
	// and the agent may answer in that thread: the person's reply is its root's thread
	if _, err := r.ask(t, agent, replyTo("alice", "you're welcome", id("underreplyp"))); err != nil {
		t.Fatal(err)
	}
	if last := r.replies()[1]; last.root != post {
		t.Fatalf("under %q, want %q", last.root, post)
	}
}

// RT-6.67 step 11: the sender is the subject's agent, never a body field: another
// agent cannot reply to a DM carried to this one, and a body naming an agent is
// refused.
func TestRT667AReplysSenderIsTheSubject(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bots.bots["agent-b"] = r.bot
	if _, err := r.ask(t, "agent-b", replyTo("alice", "hi", "")); !errors.Is(err, errNoDM) {
		t.Fatalf("another agent: %v", err)
	}
	body := replyTo("alice", "hi", "")
	body["agent"] = agent
	if _, err := r.ask(t, "agent-b", body); err == nil || errors.Is(err, errNoDM) {
		t.Fatalf("a body naming the agent: %v", err)
	}
	if len(r.replies()) != 0 {
		t.Fatalf("posted %+v", r.replies())
	}
}

// RT-6.67 step 11: a resent request posts its reply once.
func TestRT667AResentReplyIsPostedOnce(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	raw, _ := json.Marshal(replyTo("alice", "once", ""))
	req := requests.Request{V: 1, Request: "same", Kind: "persondm", Payload: raw}
	a, err := r.h.Reply(context.Background(), agent, req)
	if err != nil {
		t.Fatal(err)
	}
	b, err := r.h.Reply(context.Background(), agent, req)
	if err != nil || string(a[0].Result) != string(b[0].Result) || len(r.replies()) != 1 {
		t.Fatalf("resent: %v %s %s %d", err, a[0].Result, b[0].Result, len(r.replies()))
	}
}

// codeOf is a refusal's code as the request scaffold answers it.
func codeOf(err error) string {
	var c requests.Coder
	if errors.As(err, &c) {
		return c.Code()
	}
	return ""
}

// wrapBot is the rig's bot whose post fails.
type wrapBot struct {
	*fakeBot
	createErr error
}

func (w wrapBot) CreateQuiet(ctx context.Context, ch, text, root string, props map[string]any) (string, error) {
	if w.createErr != nil {
		return "", w.createErr
	}
	return w.fakeBot.CreateQuiet(ctx, ch, text, root, props)
}

// RT-6.67 step 11: every refusal carries a stable code beside its text; the host
// matches the code.
func TestRT667ARefusalCarriesItsCode(t *testing.T) {
	r := newRig(t)
	r.started(t)
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "no_dm" {
		t.Fatalf("no DM: %v %q", err, codeOf(err))
	}
	if _, err := r.ask(t, agent, map[string]any{"op": "send"}); codeOf(err) != "payload" {
		t.Fatalf("payload: %v %q", err, codeOf(err))
	}
	if _, err := r.ask(t, agent, replyTo("alice", " ", "")); codeOf(err) != "text" {
		t.Fatalf("text: %v %q", err, codeOf(err))
	}
	if _, err := r.ask(t, agent, replyTo("alice", strings.Repeat("x", MaxReplyText+1), "")); codeOf(err) != "too_long" {
		t.Fatalf("too long: %v %q", err, codeOf(err))
	}
	for want, err := range map[string]error{"no_dm": errNoDM, "expired": errAged, "unbound": errBind, "root": errRoot,
		"limit": errRate, "no_bot": errBot, "retry": errRetry, "payload": errPayload} {
		if codeOf(err) != want {
			t.Fatalf("%v: code %q, want %q", err, codeOf(err), want)
		}
	}
}

// RT-6.67 step 11: a reply never waits in a request worker through a 429's pause
// nor for a slot past ReplyWait, and makes no request in a pause (the reader's
// access included): it answers `retry` at once.
func TestRT667AReplyNeverWaitsThroughAPause(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.pauseOn(&mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 10 * time.Minute,
		Err: errors.New("429")})
	at, asks := r.c.Now(), r.bots.asks
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("during a pause: %v", err)
	}
	if r.bots.asks != asks {
		t.Fatal("the reader's access was asked during a pause: its requests would fall into it")
	}
	r.h.slot.Lock()
	r.h.pausedTill, r.h.nextSlot = time.Time{}, r.c.Now().Add(10*time.Second)
	r.h.slot.Unlock()
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("no slot within the bound: %v", err)
	}
	if waited := r.c.Now().Sub(at); waited > ReplyWait {
		t.Fatalf("the worker waited %s", waited)
	}
	if len(r.replies()) != 0 {
		t.Fatalf("posted %+v", r.replies())
	}
}

// RT-6.67 step 11: a 401 of the bot's token when posting is `no_bot`, and only the
// client that failed is dropped (ForgetIf with that client, never Forget); a 403
// when posting is `no_bot` with the client kept; a 400 is the text (`text`); a 429
// pauses and asks again.
func TestRT667ARefusedTokenIsNoBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	failing := wrapBot{r.bot, &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}}
	r.bots.bots[agent] = failing
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "no_bot" {
		t.Fatalf("401: %v", err)
	}
	if got := forgotIf(r.bots); len(got) != 1 || got[0] != Bot(failing) || len(r.bots.forgot) != 0 {
		t.Fatalf("forgot %v, forgot if %v", r.bots.forgot, got)
	}
	r.bots.bots[agent] = wrapBot{r.bot, &mm.StatusError{Status: http.StatusForbidden, Err: errors.New("403")}}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "no_bot" || len(forgotIf(r.bots)) != 1 {
		t.Fatalf("403: %v, forgot if %v", err, forgotIf(r.bots))
	}
	r.bots.bots[agent] = wrapBot{r.bot, &mm.StatusError{Status: http.StatusBadRequest, Err: errors.New("400")}}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "text" {
		t.Fatalf("400: %v", err)
	}
	r.bots.bots[agent] = wrapBot{r.bot, &mm.StatusError{Status: http.StatusTooManyRequests, Err: errors.New("429")}}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" || !r.h.pausedTill.After(r.c.Now()) {
		t.Fatalf("429: %v, paused till %v", err, r.h.pausedTill)
	}
}

// RT-6.67 step 11: the 24 h are on Mattermost's clock, the post's time against
// Mattermost's now as the reader measures it (the carry's one clock); the bridge's
// clock plays no part.
func TestRT667TheReplysWindowIsOnMattermostsClock(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bot.skew = 25 * time.Hour      // Mattermost is a day ahead of the bridge
	r.run(RefreshEvery + FreshEvery) // the reader measures Mattermost's clock at its list
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "expired" {
		t.Fatalf("a day later on Mattermost's clock: %v", err)
	}
	r.bot.skew = -2 * time.Hour
	r.c.add(25 * time.Hour) // the bridge's clock a day on, Mattermost's an hour less
	r.fresh(agent)
	r.run(RefreshEvery + FreshEvery)
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); err != nil {
		t.Fatalf("23 h on Mattermost's clock: %v", err)
	}
}

// RT-6.67 step 11: the person must still be allowed to write to the agent: a home
// member's membership is read again (held 10 s as for a carry).
func TestRT667AReplyRereadsTheMembership(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmC, carol, "me too")
	r.members.in["chan-home/"+carol] = false
	r.c.add(CacheFor + time.Second)
	if _, err := r.ask(t, agent, replyTo("carol", "hi", "")); codeOf(err) != "unbound" {
		t.Fatalf("a member who left: %v", err)
	}
}

// RT-6.67 step 11: a key that names another anchor than `to` is none.
func TestRT667AKeyOfAnotherAnchorIsNone(t *testing.T) {
	r := newRig(t)
	r.started(t)
	raw, _ := json.Marshal(lastDM{Anchor: "carol", Account: carol, Channel: dmC, At: r.c.Now().UnixMilli()})
	r.kv.m[lastKey(agent, "alice")] = raw
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "no_dm" {
		t.Fatalf("another anchor's key: %v", err)
	}
}

// RT-6.67 step 11: the root's thread must be a live root post: a deleted one, or
// one whose own root is not empty, is refused.
func TestRT667AReplysRootMustBeALiveThreadRoot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	deleted := mm.Post{ID: id("deletedp"), UserID: alice, ChannelID: dmA, DeleteAt: r.c.Now().UnixMilli()}
	r.bot.add(deleted)
	odd := mm.Post{ID: id("oddroot"), UserID: alice, ChannelID: dmA, RootID: id("elsewhere")}
	r.bot.add(odd)
	under := mm.Post{ID: id("underodd"), UserID: alice, ChannelID: dmA, RootID: odd.ID}
	r.bot.add(under)
	for name, root := range map[string]string{"deleted": deleted.ID, "a root that is a reply": under.ID} {
		if _, err := r.ask(t, agent, replyTo("alice", "hi", root)); codeOf(err) != "root" {
			t.Fatalf("%s: %v", name, err)
		}
	}
}

// RT-6.67 step 11: a reply's text cannot carry the bridge's sender line
// (mirror.SenderMark), as no mirrored text can.
func TestRT667AReplysTextCannotCarryTheSenderLine(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	if _, err := r.ask(t, agent, replyTo("alice", mirror.SenderMark+"**someone**\n\nhello", "")); err != nil {
		t.Fatal(err)
	}
	if got := r.replies(); len(got) != 1 || strings.Contains(got[0].text, mirror.SenderMark) {
		t.Fatalf("posted %+v", got)
	}
}

// RT-6.67 step 11: a reply may go under one of the bridge's notices in that DM,
// posted by this DM's agent bot; a post of another author with the notice's or the
// reply's prop counts for nothing.
func TestRT667AReplyMayGoUnderTheBotsNoticeInThatDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	notice := mm.Post{ID: id("anotice"), UserID: botMe, ChannelID: dmA, Props: map[string]any{"cb_dm_notice": true}}
	r.bot.add(notice)
	for name, props := range map[string]map[string]any{"notice": {"cb_dm_notice": true}, "reply": {"cb_dm_reply": true}} {
		p := mm.Post{ID: id("byother" + name), UserID: other, ChannelID: dmA, Props: props}
		r.bot.add(p)
		if _, err := r.ask(t, agent, replyTo("alice", "hi", p.ID)); codeOf(err) != "root" {
			t.Fatalf("another author's post with the %s prop: %v", name, err)
		}
	}
	if _, err := r.ask(t, agent, replyTo("alice", "under the notice", notice.ID)); err != nil {
		t.Fatal(err)
	}
	if got := r.replies(); len(got) != 1 || got[0].root != notice.ID || got[0].channel != dmA {
		t.Fatalf("replies %+v", got)
	}
}

// failingProver is an account proof the admin token's 401 refuses.
type failingProver struct{}

func (failingProver) AnchorOf(context.Context, string, bool) (string, error) {
	return "", &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}
}

// RT-6.67 step 11: a 401 of the admin token (the account proof) is no refusal of
// the bot's token: the reader's client stays, and the agent asks again.
func TestRT667AnAdminTokens401KeepsTheBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.c.add(CacheFor + time.Second)
	r.h.Prover = failingProver{}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("an admin 401: %v", err)
	}
	if len(r.bots.forgot) != 0 {
		t.Fatalf("forgot %v", r.bots.forgot)
	}
}

var (
	forgetMu sync.Mutex
	forgets  = map[*fakeBots][]Bot{}
)

// ForgetIf records the client the reply asks to drop (BotForgetter).
func (f *fakeBots) ForgetIf(_ string, bot Bot) {
	forgetMu.Lock()
	defer forgetMu.Unlock()
	forgets[f] = append(forgets[f], bot)
}

func forgotIf(f *fakeBots) []Bot {
	forgetMu.Lock()
	defer forgetMu.Unlock()
	return append([]Bot(nil), forgets[f]...)
}

func (r *rig) unpause() {
	r.h.slot.Lock()
	r.h.pausedTill, r.h.nextSlot = time.Time{}, time.Time{}
	r.h.slot.Unlock()
}

// askID is ask with the request id given.
func (r *rig) askID(t *testing.T, request string, payload map[string]any) (string, error) {
	t.Helper()
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatal(err)
	}
	out, err := r.h.Reply(context.Background(), agent, requests.Request{V: 1, Request: request, Kind: "persondm",
		Payload: raw})
	if err != nil {
		return "", err
	}
	var res struct {
		Post string `json:"post"`
	}
	if len(out) != 1 || json.Unmarshal(out[0].Result, &res) != nil || res.Post == "" {
		t.Fatalf("the answer: %+v", out)
	}
	return res.Post, nil
}

// listingBot is the rig's bot whose posts show in the DM's posts (PostsSince), as
// Mattermost's do; lose makes the next post's answer fail after it was stored;
// hold, when set, keeps each post from being stored until it is closed, and a post
// whose context ends first returns at once while Mattermost stores it later.
type listingBot struct {
	*fakeBot
	lose *bool
	hold chan struct{}
}

func (l listingBot) CreateQuiet(ctx context.Context, ch, text, root string, props map[string]any) (string, error) {
	if l.hold != nil {
		select {
		case <-l.hold:
		case <-ctx.Done():
			go func() {
				<-l.hold
				_, _ = l.store(ctx, ch, text, root, props)
			}()
			return "", ctx.Err()
		}
	}
	return l.store(ctx, ch, text, root, props)
}

func (l listingBot) store(ctx context.Context, ch, text, root string, props map[string]any) (string, error) {
	pid, err := l.fakeBot.CreateQuiet(ctx, ch, text, root, props)
	l.fakeBot.mu.Lock()
	l.fakeBot.posts[ch] = append(l.fakeBot.posts[ch], l.fakeBot.byID[pid])
	lose := l.lose != nil && *l.lose
	if lose {
		*l.lose = false
	}
	l.fakeBot.mu.Unlock()
	if lose {
		return "", &mm.StatusError{Status: http.StatusBadGateway, Err: errors.New("502")}
	}
	return pid, err
}

// RT-6.67 step 11: a request id posts once, also when Mattermost stored the post
// but its answer was lost, and after a restart: the post carries the id in its
// `<prefix>dm_reply`, and a resend finds it there.
func TestRT667ARequestIDPostsOnceWhateverHappened(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	lose := true
	r.bots.bots[agent] = listingBot{fakeBot: r.bot, lose: &lose}
	if _, err := r.askID(t, "req-lost", replyTo("alice", "once", "")); codeOf(err) != "retry" {
		t.Fatalf("the lost answer: %v", err)
	}
	post, err := r.askID(t, "req-lost", replyTo("alice", "once", ""))
	if err != nil || len(r.replies()) != 1 || r.replies()[0].props["cb_dm_reply"] != "req-lost" {
		t.Fatalf("the resend: %v %+v", err, r.replies())
	}
	r.h = r.handler() // a restart: nothing of the request is in memory
	r.run(RefreshEvery + FreshEvery)
	again, err := r.askID(t, "req-lost", replyTo("alice", "once", ""))
	if err != nil || again != post || len(r.replies()) != 1 {
		t.Fatalf("after a restart: %v %q (first %q), %d posts", err, again, post, len(r.replies()))
	}
}

// postOf is the id of the agent's post in alice's DM made for request, "" if none.
func (r *rig) postOf(request string) string {
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	for _, p := range r.bot.posts[dmA] {
		if p.Props["cb_dm_reply"] == request {
			return p.ID
		}
	}
	return ""
}

// RT-6.67 step 11: a request id whose post is in the DM gets that post's id before
// any check: a resend after a lost answer is never answered `limit` or `unbound`,
// which say nothing was sent.
func TestRT667APostedReplyIsFoundBeforeEveryCheck(t *testing.T) {
	for name, cut := range map[string]func(r *rig){
		"the limit full": func(r *rig) {
			r.c.add(time.Minute + time.Second) // the lost request's count has passed
			for i := range RepliesPerMinute {
				if _, err := r.askID(t, fmt.Sprint("req-other-", i), replyTo("alice", "more", "")); err != nil {
					t.Fatal(err)
				}
			}
		},
		"the binding gone": func(r *rig) {
			r.c.add(CacheFor + time.Second)
			r.h.Prover = goneProver{}
		},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			r.started(t)
			r.carriedDM(t, dmA, alice, "please look")
			lose := true
			r.bots.bots[agent] = listingBot{fakeBot: r.bot, lose: &lose}
			if _, err := r.askID(t, "req-lost", replyTo("alice", "once", "")); codeOf(err) != "retry" {
				t.Fatalf("the lost answer: %v", err)
			}
			stored := r.postOf("req-lost")
			cut(r)
			n := len(r.replies())
			got, err := r.askID(t, "req-lost", replyTo("alice", "once", ""))
			if err != nil || got != stored || len(r.replies()) != n {
				t.Fatalf("the resend: %v %q (stored %q), %d posts (before %d)", err, got, stored, len(r.replies()), n)
			}
		})
	}
}

// RT-6.67 step 11: the post is never cut by the request's deadline: Mattermost
// stores it after the deadline passed, the request id is "being posted" until
// then (a resend asks again), and once stored a resend gets its id; one post.
func TestRT667APostOutlivesTheRequestsDeadline(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.Deadline = 20 * time.Millisecond
	hold := make(chan struct{})
	r.bots.bots[agent] = listingBot{fakeBot: r.bot, hold: hold}
	if _, err := r.askID(t, "req-slow", replyTo("alice", "slow", "")); codeOf(err) != "retry" {
		t.Fatalf("past the deadline: %v", err)
	}
	if _, err := r.askID(t, "req-slow", replyTo("alice", "slow", "")); codeOf(err) != "retry" {
		t.Fatalf("a resend while the post runs: %v", err)
	}
	close(hold)
	var post string
	waitFor(t, func() bool {
		p, err := r.askID(t, "req-slow", replyTo("alice", "slow", ""))
		post = p
		return err == nil
	})
	time.Sleep(20 * time.Millisecond) // a post Mattermost stores late would show now
	if got := r.replies(); len(got) != 1 || got[0].props["cb_dm_reply"] != "req-slow" || post == "" {
		t.Fatalf("posts %+v, answer %q", got, post)
	}
}

func waitFor(t *testing.T, ok func() bool) {
	t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		if ok() {
			return
		}
	}
	t.Fatal("timed out")
}

// RT-6.67 step 11: a request id counts once against the minute's six, however
// often it is resent after a `retry`.
func TestRT667AResentRequestCountsOnce(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.pauseOn(&mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 30 * time.Second, Err: errors.New("429")})
	for i := range 4 {
		if _, err := r.askID(t, "req-a", replyTo("alice", "hi", "")); codeOf(err) != "retry" {
			t.Fatalf("resend %d during the pause: %v", i, err)
		}
	}
	for i := range RepliesPerMinute - 1 {
		if _, err := r.askID(t, fmt.Sprint("req-", i), replyTo("alice", "hi", "")); codeOf(err) != "retry" {
			t.Fatalf("request %d: %v", i, err)
		}
	}
	r.c.add(31 * time.Second)
	if _, err := r.askID(t, "req-a", replyTo("alice", "hi", "")); err != nil {
		t.Fatalf("the resent request after the pause: %v", err)
	}
	if _, err := r.askID(t, "req-new", replyTo("alice", "hi", "")); codeOf(err) != "limit" {
		t.Fatalf("a seventh request id: %v", err)
	}
}

// RT-6.67 step 11: a request id still being posted asks again.
func TestRT667ARequestBeingPostedAsksAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	if _, err := r.h.reserveReply(agent + "\x00req-x"); err != nil {
		t.Fatal(err)
	}
	if _, err := r.askID(t, "req-x", replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("a request being posted: %v", err)
	}
	if len(r.replies()) != 0 {
		t.Fatalf("posted %+v", r.replies())
	}
}

// RT-6.67 step 11: until the reader has read the presences, the attestations and
// Mattermost's clock after a start a reply asks again (never `unbound`); an
// anchor read empty is never held, so the next request reads it again.
func TestRT667AReplyBeforeTheFirstReadAsksAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.att.unread = true
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("before the attestations are read: %v", err)
	}
	r.att.unread = false
	r.c.add(CacheFor + time.Second)
	r.prover.anchors[alice] = ""
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "unbound" {
		t.Fatalf("an account bound to nobody: %v", err)
	}
	r.prover.anchors[alice] = "alice"
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); err != nil {
		t.Fatalf("the empty anchor was held: %v", err)
	}
}

// RT-6.67 step 11: the 24 h wait for Mattermost's clock: after a restart, before
// the reader measured it, a reply asks again; once measured, a DM 25 h old on
// Mattermost's clock is `expired` though the bridge's says 23 h.
func TestRT667TheWindowWaitsForMattermostsClock(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bot.skew = 2 * time.Hour
	r.c.add(23 * time.Hour)
	r.fresh(agent)
	r.h = r.handler() // a restart: no list yet
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("before the clock is measured: %v", err)
	}
	r.run(RefreshEvery + FreshEvery)
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "expired" {
		t.Fatalf("once measured: %v", err)
	}
}

// RT-6.67 step 11: the admin token's 401 at the membership read is no answer on
// membership: the reply asks again, never `unbound`.
func TestRT667AnAdminTokens401AtTheMembershipAsksAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmC, carol, "me too")
	r.c.add(CacheFor + time.Second)
	r.members.err = &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}
	if _, err := r.ask(t, agent, replyTo("carol", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("an admin 401 at the membership: %v", err)
	}
}

// RT-6.67 step 11: the membership re-read follows the carry's rule (step 5): final
// (`unbound`) only for a home the bridge does not carry or knows no channel of, a
// channel more open than the home, or a 404, once the homes are read to their end;
// before that, and any other failure, asks again.
func TestRT667AReplysHomeIsFinalOnlyByTheCarrysRule(t *testing.T) {
	for _, tc := range []struct {
		name   string
		err    error
		caught bool
		code   string
	}{
		{"no home, read to the end", fmt.Errorf("%w %q", homes.ErrNoHome, "home"), true, "unbound"},
		{"no channel, read to the end", fmt.Errorf("%w %q", homes.ErrNoChannel, "home"), true, "unbound"},
		{"a 404, read to the end", &mm.StatusError{Status: http.StatusNotFound, Err: errors.New("404")}, true, "unbound"},
		{"no home, not read to the end", fmt.Errorf("%w %q", homes.ErrNoHome, "home"), false, "retry"},
		{"a 403, read to the end", &mm.StatusError{Status: http.StatusForbidden, Err: errors.New("403")}, true, "retry"},
		{"the open-channel refusal", fmt.Errorf("%w: home", homes.ErrOpenChannel), true, "unbound"},
		{"the open-channel refusal, not read to the end", fmt.Errorf("%w: home", homes.ErrOpenChannel), false, "retry"},
		{"another error", errors.New("refused"), true, "retry"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.started(t)
			r.carriedDM(t, dmC, carol, "me too")
			r.c.add(CacheFor + time.Second)
			r.homes.err, r.homes.notCaught = tc.err, !tc.caught
			if _, err := r.ask(t, agent, replyTo("carol", "hi", "")); codeOf(err) != tc.code {
				t.Fatalf("want %s: %v", tc.code, err)
			}
		})
	}
}

// RT-6.67 step 11: a membership read that failed within the last minute for that
// home and account is not asked again: the reply answers `retry` at once, and
// asks Mattermost again only after UnreadPause.
func TestRT667AHeldMembershipFailureAsksAgainAtOnce(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmC, carol, "me too")
	r.c.add(CacheFor + time.Second)
	r.members.err = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	if _, err := r.ask(t, agent, replyTo("carol", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("a failed membership read: %v", err)
	}
	r.members.err = nil
	calls := r.members.calls
	if _, err := r.ask(t, agent, replyTo("carol", "hi", "")); codeOf(err) != "retry" || r.members.calls != calls {
		t.Fatalf("the held failure: %v, %d reads", err, r.members.calls-calls)
	}
	r.c.add(UnreadPause)
	if _, err := r.ask(t, agent, replyTo("carol", "hi", "")); err != nil {
		t.Fatalf("after the pause: %v", err)
	}
}

// goneProver answers that the person's account is gone (404).
type goneProver struct{}

func (goneProver) AnchorOf(context.Context, string, bool) (string, error) {
	return "", fmt.Errorf("mattermost: user: %w", &mm.StatusError{Status: http.StatusNotFound, Err: errors.New("404")})
}

// RT-6.67 step 11: a person's account that is gone is `unbound`, never `retry`.
func TestRT667AGoneAccountIsUnbound(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.c.add(CacheFor + time.Second)
	r.h.Prover = goneProver{}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "unbound" {
		t.Fatalf("a gone account: %v", err)
	}
}

// failingRoots is the rig's bot whose post reads answer a 403 (a channel the bot
// is not in).
type failingRoots struct{ *fakeBot }

func (failingRoots) PostByID(context.Context, string) (mm.Post, error) {
	return mm.Post{}, &mm.StatusError{Status: http.StatusForbidden, Err: errors.New("403")}
}

// RT-6.67 step 11: a root the bot cannot read is refused as root, and the bot's
// client stays.
func TestRT667ARootTheBotCannotReadIsRefusedAsRoot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bots.bots[agent] = failingRoots{r.bot}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", id("elsewhere"))); codeOf(err) != "root" {
		t.Fatalf("a 403 on the root: %v", err)
	}
	if len(forgotIf(r.bots)) != 0 || len(r.bots.forgot) != 0 {
		t.Fatal("a root's 403 dropped the bot's client")
	}
}

type openPrompts []string

func (o openPrompts) OpenIDs(a string) []string {
	if a != agent {
		return nil
	}
	return o
}

// RT-6.67 step 11: a reply does not name an open prompt's id (`text`); an id no
// prompt of the agent has open is posted.
func TestRT667AReplyDoesNotNameAnOpenPromptsID(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.Prompts = openPrompts{"abcde"}
	for _, text := range []string{"yes abcde", "no ABCDE", "the prompt abcde."} {
		if _, err := r.ask(t, agent, replyTo("alice", text, "")); codeOf(err) != "text" {
			t.Fatalf("%q: %v", text, err)
		}
	}
	r.c.add(time.Minute)
	if _, err := r.ask(t, agent, replyTo("alice", "yes fghij, and abcdef", "")); err != nil {
		t.Fatalf("no open prompt's id: %v", err)
	}
}

// countingBots is the rig's bots whose reader makes n Mattermost requests more,
// each throttled before it goes; sent counts those the throttle let go.
type countingBots struct {
	*fakeBots
	n    int
	sent *int
}

func (c countingBots) Reader(ctx context.Context, a string) (Bot, error) {
	for range c.n {
		mm.Throttle(ctx)
		if ctx.Err() == nil {
			*c.sent++
		}
	}
	return c.fakeBots.Reader(ctx, a)
}

// RT-6.67 step 11: the requests the reader's access made count toward the bound:
// more than its 2 s hold asks again.
func TestRT667TheReadersRequestsAreCharged(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	sent := 0
	r.h.Bots = countingBots{r.bots, 30, &sent} // 6 s of slots
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("30 requests of the reader: %v", err)
	}
	if sent == 0 || sent >= 30 {
		t.Fatalf("%d of 30 requests went: those past the 2 s hold are not sent", sent)
	}
	r.unpause()
	r.h.Bots = countingBots{r.bots, 1, &sent}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); err != nil {
		t.Fatal(err)
	}
}

// RT-6.67 step 11: the reply key is written only for a carried DM, after every
// check of the carry: not for a post answered with a notice (a stranger, `aged`,
// `nohost`, `gone`, `limit`), not for a line under a prompt, not for one a prompt
// claims; and its time is the post's, on Mattermost's clock.
func TestRT667TheReplyKeyIsWrittenOnlyOnACarry(t *testing.T) {
	cases := map[string]func(r *rig){
		"a stranger": func(r *rig) { r.bot.write(dmE, eve, "hello", r.c.Now()) },
		"aged": func(r *rig) {
			r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprint(r.c.Now().Add(-72 * time.Hour).UnixMilli()))
			r.h = r.handler() // a restart reads the old watermark
			r.bot.write(dmA, alice, "old", r.c.Now().Add(-MaxAge-time.Hour))
		},
		"nohost": func(r *rig) {
			r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now()})
			r.bot.write(dmA, alice, "hello", r.c.Now())
		},
		"gone": func(r *rig) {
			r.pres.set(agent, presence.Info{Owner: "alice", Status: presence.Online, At: r.c.Now().Add(-25 * time.Hour),
				PersonDM: true})
			r.bot.write(dmA, alice, "hello", r.c.Now())
		},
		"a line under a prompt": func(r *rig) {
			pr := mm.Post{ID: id("aprompt"), UserID: botMe, ChannelID: dmA, CreateAt: r.c.Now().UnixMilli()}
			r.bot.add(pr)
			r.bot.add(mm.Post{ID: id("underprompt"), UserID: alice, ChannelID: dmA, RootID: pr.ID, Message: "ok",
				CreateAt: r.c.Now().UnixMilli() + 1})
		},
		"claimed": func(r *rig) {
			p := r.bot.write(dmA, alice, "yes abcde", r.c.Now())
			r.claims[p.ID] = true
		},
		"over the limit": func(r *rig) {
			r.h.mu.Lock()
			r.h.rates = map[string][]time.Time{"p " + agent + " " + alice: make([]time.Time, 0)}
			for range PerAccount {
				r.h.rates["p "+agent+" "+alice] = append(r.h.rates["p "+agent+" "+alice], r.c.Now())
			}
			r.h.mu.Unlock()
			r.bot.write(dmA, alice, "hello", r.c.Now())
		},
	}
	for name, setup := range cases {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			r.started(t)
			setup(r)
			r.run(3 * FreshEvery)
			if !r.judgedAll() {
				t.Fatal("the post was not judged: the case proves nothing")
			}
			for _, a := range []string{"eve", "alice"} {
				if _, ok := r.kv.m[lastKey(agent, a)]; ok {
					t.Fatalf("a key for %s without a carried DM", a)
				}
			}
		})
	}
	r := newRig(t)
	r.started(t)
	r.c.add(time.Minute)
	p := r.bot.write(dmA, alice, "a while ago", r.c.Now().Add(-20*time.Second)) // after the watermark
	r.run(3 * FreshEvery)
	var l lastDM
	if raw, ok := r.kv.m[lastKey(agent, "alice")]; !ok || json.Unmarshal(raw, &l) != nil || l.At != p.CreateAt {
		t.Fatalf("the key after a carried DM: %+v (post at %d)", l, p.CreateAt)
	}
}

// judgedAll says whether every person's post in the rig's DMs has its seen key.
func (r *rig) judgedAll() bool {
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	for _, ps := range r.bot.posts {
		for _, p := range ps {
			if p.UserID == alice || p.UserID == eve {
				if _, ok := r.seen.m[p.ID]; !ok {
					return false
				}
			}
		}
	}
	return true
}
