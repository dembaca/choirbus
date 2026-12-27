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

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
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
// access or not at all; the handler has no bridge bot to fall back to.
func TestRT667AReplyIsNeverPostedByTheBridgeBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bots.err = errors.New("no enabled bot")
	if _, err := r.ask(t, agent, replyTo("alice", "hello", "")); !errors.Is(err, errBot) {
		t.Fatalf("without the agent's bot: %v", err)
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
		t.Fatalf("posted %q, want %q", got, want)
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
	if len(got) != 1 || got[0].props["cb_dm_reply"] != true || got[0].root != "" {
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
// nor for a slot past ReplyWait: it answers `retry` at once.
func TestRT667AReplyNeverWaitsThroughAPause(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.h.pauseOn(&mm.StatusError{Status: http.StatusTooManyRequests, RetryAfter: 10 * time.Minute,
		Err: errors.New("429")})
	at := r.c.Now()
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "retry" {
		t.Fatalf("during a pause: %v", err)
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

// RT-6.67 step 11: a 401 or 403 when posting is the bot no longer enabled
// (`no_bot`, its client forgotten); a 429 pauses and asks again.
func TestRT667ARefusedTokenIsNoBot(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.carriedDM(t, dmA, alice, "please look")
	r.bots.bots[agent] = wrapBot{r.bot, &mm.StatusError{Status: http.StatusUnauthorized, Err: errors.New("401")}}
	if _, err := r.ask(t, agent, replyTo("alice", "hi", "")); codeOf(err) != "no_bot" {
		t.Fatalf("401: %v", err)
	}
	if len(r.bots.forgot) != 1 || r.bots.forgot[0] != agent {
		t.Fatalf("forgot %v", r.bots.forgot)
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

// RT-6.67 step 11: the reply key is written only for a carried DM: not for a post
// answered with a notice, not for one a prompt claims.
func TestRT667TheReplyKeyIsWrittenOnlyOnACarry(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.write(dmE, eve, "hello", r.c.Now()) // a stranger: the notice `other`
	claimed := r.bot.write(dmA, alice, "yes", r.c.Now())
	r.claims[claimed.ID] = true // a prompt's answer
	r.run(3 * FreshEvery)
	for _, a := range []string{"eve", "alice"} {
		if _, ok := r.kv.m[lastKey(agent, a)]; ok {
			t.Fatalf("a key for %s without a carried DM", a)
		}
	}
	r.carriedDM(t, dmA, alice, "please look")
	if _, ok := r.kv.m[lastKey(agent, "alice")]; !ok {
		t.Fatal("no key after a carried DM")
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
