package persondm

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// RT-6.67 step 8: the limits count by the posts' own times: a backlog of one DM a
// minute from two people, read after 40 minutes, is carried whole.
func TestRT667TheLimitsCountByThePostsTimes(t *testing.T) {
	r := newRig(t)
	r.started(t)
	start := r.c.Now()
	for i := range 40 {
		at := start.Add(time.Duration(i+1) * time.Minute)
		r.bot.write(dmA, alice, fmt.Sprint("alice ", i), at)
		r.bot.write(dmC, carol, fmt.Sprint("carol ", i), at.Add(time.Second))
	}
	r.c.add(41 * time.Minute) // the posts came while nothing was read
	r.fresh(agent)
	r.run(3 * time.Minute)
	if got := len(r.carried()); got != 80 || strings.Contains(strings.Join(r.bot.texts(), "|"), "minute") {
		t.Fatalf("%d of 80 carried, notices %v", got, r.bot.texts())
	}
}

// RT-6.67 step 1: a DM that cannot be read rests at the bot's mark, not before it.
func TestRT667AnUnreadableDMRestsAtTheBotsMark(t *testing.T) {
	r := newRig(t)
	r.started(t)
	wm, err := r.markAt()
	if err != nil {
		t.Fatal(err)
	}
	r.bot.mu.Lock()
	r.bot.sinceErr = map[string]error{dmC: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.bot.mu.Unlock()
	r.bot.write(dmC, carol, "unread", r.c.Now())
	r.run(FreshEvery + time.Second)
	rest := r.h.bots[agent].rests[dmC]
	if rest == nil || rest.mark != wm {
		t.Fatalf("the rest %+v, the bot's mark %d", rest, wm)
	}
}

// RT-6.67 step 1: past MaxRests the oldest resting DM is given up, the newer stay.
func TestRT667TheOldestRestingDMIsGivenUp(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	for i := range MaxRests + 1 {
		r.bot.write(id(fmt.Sprintf("dm%03dx", i)), carol, "waiting", r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.c.add(time.Second)
	r.run(2 * time.Minute)
	rests := r.h.bots[agent].rests
	if _, ok := rests[id("dm000x")]; ok || len(rests) != MaxRests {
		t.Fatalf("the oldest stays: %d rests", len(rests))
	}
	if _, ok := rests[id(fmt.Sprintf("dm%03dx", MaxRests))]; !ok {
		t.Fatal("the newest was given up")
	}
}

// RT-6.67 step 1: a resting DM the bot's channel list no longer names drops out of
// the record.
func TestRT667AnUnlistedDMDropsOutOfTheRecord(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.bot.write(dmC, carol, "waiting", r.c.Now())
	r.run(FreshEvery + time.Second)
	if !strings.Contains(string(r.kv.m[watermarkKey(agent)]), dmC+"@") {
		t.Fatalf("not resting: %q", r.kv.m[watermarkKey(agent)])
	}
	r.bot.mu.Lock()
	var kept []mm.Channel
	for _, ch := range r.bot.channels {
		if ch.ID != dmC {
			kept = append(kept, ch)
		}
	}
	r.bot.channels = kept
	r.bot.mu.Unlock()
	r.run(RestFor + FreshEvery)
	if strings.Contains(string(r.kv.m[watermarkKey(agent)]), dmC) {
		t.Fatalf("the unlisted DM stays in the record: %q", r.kv.m[watermarkKey(agent)])
	}
}

// RT-6.67 step 1: a resting DM's mark that does not read is left out of the record,
// logged once; the rest of the record holds.
func TestRT667ABrokenRestingMarkIsLeftOutAndLogged(t *testing.T) {
	r := newRig(t)
	r.started(t)
	wm, err := r.markAt()
	if err != nil {
		t.Fatal(err)
	}
	r.kv.m[watermarkKey(agent)] = []byte(fmt.Sprintf("%d %s@x", wm, dmC))
	r.h = r.handler()
	r.run(3 * FreshEvery)
	if n := r.logs.count("does not read; left out"); n != 1 {
		t.Fatalf("logged %d times", n)
	}
	if got, _ := r.markAt(); got < wm {
		t.Fatalf("the bot's mark %d, was %d", got, wm)
	}
}

// RT-6.67 step 3: a post given up is noted judged (its seen key), so no later
// read takes it up again.
func TestRT667AGivenUpPostIsNotedJudged(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.prover.always = map[string]error{carol: errors.New("the proof keeps failing")}
	p := r.bot.write(dmC, carol, "stuck", r.c.Now())
	r.run(2 * FreshEvery)
	r.c.add(MaxAge + time.Minute)
	r.fresh(agent)
	r.run(2 * FreshEvery)
	r.seen.mu.Lock()
	v, ok := r.seen.m[p.ID]
	r.seen.mu.Unlock()
	if !ok || v != "n" {
		t.Fatalf("the given-up post's seen key %q %v", v, ok)
	}
}

// fullOfRests is a rig with MaxRests resting DMs, the oldest `oldest`'s, whose
// posts are the ones given, then one more from another person: past the bound.
func fullOfRests(t *testing.T, r *rig, dm, oldest string, texts ...string) {
	t.Helper()
	for i, text := range texts {
		r.bot.write(dm, oldest, text, r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	r.c.add(time.Second)
	fill := func(i int) {
		r.bot.write(id(fmt.Sprintf("dm%03dx", i)), carol, "waiting", r.c.Now().Add(time.Duration(i)*time.Millisecond))
	}
	for i := range MaxRests - 1 {
		fill(i)
	}
	r.run(time.Minute)
	if n := len(r.h.bots[agent].rests); n != MaxRests || r.logs.count("too many DMs rest") != 0 {
		t.Fatalf("%d DMs rest", n)
	}
	r.c.add(time.Second)
	fill(MaxRests)
	r.untilGivenUp(t, 1)
}

// untilGivenUp steps the reader until n DMs were given up past the bound.
func (r *rig) untilGivenUp(t *testing.T, n int) {
	t.Helper()
	for range 2000 {
		if r.logs.count("too many DMs rest") >= n {
			return
		}
		r.fresh(agent)
		r.h.Step(context.Background())
	}
	t.Fatalf("%d DMs given up, not %d", r.logs.count("too many DMs rest"), n)
}

// noticesIn are the texts the bot posted in one DM.
func (r *rig) noticesIn(dm string) []string {
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	var out []string
	for _, c := range r.bot.created {
		if c.channel == dm {
			out = append(out, c.text)
		}
	}
	return out
}

// RT-6.67 steps 1 and 12: a person whose DM is given up past MaxRests hears it
// once, also when a later post of theirs is given up after a restart; the log line
// counts the posts left behind, a prompt's answer among them not.
func TestRT667ADMGivenUpPastTheBoundTellsFull(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	ans := r.bot.write(dmA, alice, "yes", r.c.Now().Add(3*time.Millisecond))
	r.claims[ans.ID] = true
	fullOfRests(t, r, dmA, alice, "first", "second", "third")
	if got := r.noticesIn(dmA); len(got) != 1 || got[0] != TextFull {
		t.Fatalf("notices %v", got)
	}
	if r.logs.count("channel="+dmA+" posts=3") != 1 {
		t.Fatal("the log does not count the 3 posts left behind")
	}
	r.h = r.handler() // a restart
	r.untilGivenUp(t, 2)
	if r.logs.count("channel="+dmA+" posts=2") != 1 {
		t.Fatal("the second give-up is not of the 2 posts after the first")
	}
	if got := r.noticesIn(dmA); len(got) != 1 {
		t.Fatalf("notices %v", got)
	}
}

// RT-6.67 step 1: the post a person was told of as not delivered is not carried
// after a restart either.
func TestRT667APostGivenUpPastTheBoundIsNotCarriedLater(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	fullOfRests(t, r, dmA, alice, "first")
	r.h, r.pub.fail = r.handler(), nil // a restart, and the publish works again
	r.fresh(agent)
	r.run(2 * time.Minute)
	if got := r.carried(); got["first"] != 0 || got["waiting"] == 0 {
		t.Fatalf("carried %v", got)
	}
}

// RT-6.67 steps 1 and 5: a person step 5 never said may write hears nothing when
// their DM is given up past MaxRests; the log line stays.
func TestRT667ADMGivenUpPastTheBoundTellsNobodyElse(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.prover.always = map[string]error{eve: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	fullOfRests(t, r, dmE, eve, "stuck")
	if r.logs.count("channel="+dmE+" posts=1") != 1 {
		t.Fatal("not logged")
	}
	if got := r.bot.texts(); len(got) != 0 {
		t.Fatalf("notices %v", got)
	}
}

// RT-6.67 step 1: checked DMs are given up last: past MaxRests the oldest DM
// without a yes of step 5 goes, an older one with a yes stays, also over a restart,
// and is carried once the publish works.
func TestRT667CheckedDMsAreGivenUpLast(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.prover.always = map[string]error{carol: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	fullOfRests(t, r, dmA, alice, "checked")
	if r.logs.count("channel="+id("dm000x")+" posts=1") != 1 {
		t.Fatalf("the oldest unchecked DM was not given up; the checked one: %d", r.logs.count("channel="+dmA))
	}
	r.h = r.handler() // a restart: the yes is read again before one is given up
	r.bot.write(id("dm999x"), carol, "waiting", r.c.Now())
	r.untilGivenUp(t, 2)
	if r.logs.count("channel="+id("dm001x")+" posts=1") != 1 {
		t.Fatalf("after a restart the checked DM was given up: %d", r.logs.count("channel="+dmA))
	}
	r.pub.fail = nil
	r.fresh(agent)
	r.run(2 * time.Minute)
	if got := r.carried()["checked"]; got != 1 || len(r.bot.texts()) != 0 {
		t.Fatalf("carried %d times, notices %v", got, r.bot.texts())
	}
}

// RT-6.67 step 1: with MaxRests checked DMs resting, a new DM without a yes is the
// one given up, though it is the newest; its post is not carried later.
func TestRT667ANewUncheckedDMGoesBeforeCheckedOnes(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	fullOfRests(t, r, dmA, alice, "first") // leaves MaxRests checked ones
	r.prover.always = map[string]error{eve: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	r.c.add(time.Second)
	p := r.bot.write(dmE, eve, "unchecked", r.c.Now())
	r.untilGivenUp(t, 2)
	if r.logs.count("channel="+dmE+" posts=1") != 1 || len(r.noticesIn(dmE)) != 0 {
		t.Fatalf("the unchecked DM was not the one given up; notices %v", r.noticesIn(dmE))
	}
	if !r.h.isDone(p.ID) || r.h.bots[agent].rests[dmE] != nil {
		t.Fatal("the given-up post is still to judge")
	}
}

// RT-6.67 step 1: a resting DM that cannot be read keeps what its last read found,
// so its give-up still tells the person and counts the posts; one never read is
// given up with the count unknown and no notice.
func TestRT667AnUnreadableDMGivenUpPastTheBound(t *testing.T) {
	broken := map[string]error{dmA: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	for _, neverRead := range []bool{false, true} {
		r := newRig(t)
		r.started(t)
		r.pub.fail = errors.New("nats: timeout")
		r.bot.write(dmA, alice, "first", r.c.Now())
		if !neverRead {
			r.run(FreshEvery)
		}
		r.bot.mu.Lock()
		r.bot.sinceErr = broken
		r.bot.mu.Unlock()
		r.fresh(agent)
		r.run(RestFor + FreshEvery) // read again, in vain
		fullOfRests(t, r, dmA, alice)
		posts, notices := "1", 1
		if neverRead {
			posts, notices = "unknown", 0
		}
		if r.logs.count("channel="+dmA+" posts="+posts) != 1 || len(r.noticesIn(dmA)) != notices {
			t.Fatalf("never read %v: notices %v", neverRead, r.noticesIn(dmA))
		}
	}
}

// RT-6.67 step 1: several DMs past the bound in one round: each goes in its turn,
// one without a yes first, then the oldest, each with its own line and notice.
func TestRT667SeveralDMsGivenUpInOneRound(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.prover.always = map[string]error{eve: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	at := func(i int) time.Time { return r.c.Now().Add(time.Duration(i) * time.Millisecond) }
	r.bot.write(dmA, alice, "oldest", at(0))
	for i := 1; i <= MaxRests+1; i++ {
		r.bot.write(id(fmt.Sprintf("dm%03dx", i)), carol, "waiting", at(i))
	}
	r.bot.write(dmE, eve, "newest", at(MaxRests+2))
	r.c.add(time.Second)
	r.untilGivenUp(t, 1)
	if n := len(r.h.bots[agent].rests); n != MaxRests || r.logs.count("too many DMs rest") != 3 {
		t.Fatalf("%d DMs rest, %d given up in the round", n, r.logs.count("too many DMs rest"))
	}
	for dm, notices := range map[string]int{dmE: 0, dmA: 1, id("dm001x"): 1} {
		if r.logs.count("channel="+dm+" posts=1") != 1 || len(r.noticesIn(dm)) != notices {
			t.Fatalf("%s: notices %v", dm, r.noticesIn(dm))
		}
	}
}

// RT-6.67 step 1: the yes of step 5 stays with the resting DM, whatever the
// bridge's memory of the yeses dropped since.
func TestRT667ARestingDMKeepsItsYes(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.bot.write(dmA, alice, "first", r.c.Now())
	r.run(FreshEvery)
	for i := range MemoryDone {
		r.h.wroteYes(fmt.Sprint("later", i))
	}
	b := r.h.bots[agent]
	first := b.rests[dmA].first.ID
	if r.h.mayWriteSaid(first) {
		t.Fatal("the yes is still in the bridge's memory")
	}
	r.prover.always = map[string]error{alice: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	for range 2 { // as it rests, and after it was judged again without an answer
		if !b.rests[dmA].said || b.rests[dmA].first.ID != first {
			t.Fatalf("the rest %+v", b.rests[dmA])
		}
		r.fresh(agent)
		r.run(RestFor + FreshEvery)
	}
	for i := range MaxRests { // newer ones, never checked
		b.rests[id(fmt.Sprintf("dm%03dx", i))] = &dmRest{mark: r.c.Now().UnixMilli() + int64(i)}
	}
	if ch := r.h.nextGivenUp(b); ch == dmA {
		t.Fatal("the checked DM goes first")
	}
	b.rests = map[string]*dmRest{dmA: b.rests[dmA]}
	r.h.leave(context.Background(), b, dmA, b.rests[dmA].first, reasonFull, b.rests[dmA].said)
	if got := r.noticesIn(dmA); len(got) != 1 || got[0] != TextFull {
		t.Fatalf("notices %v", got)
	}
}

// RT-6.67 step 12: a give-up does not wait for its notice: one that fails is logged
// on a line of its own and not tried again.
func TestRT667AFailedNoticeOfAGiveUpIsLogged(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	r.bot.createErr = &mm.StatusError{Status: http.StatusBadGateway, Err: errors.New("502")}
	fullOfRests(t, r, dmA, alice, "first")
	r.fresh(agent)
	r.run(RestFor + FreshEvery)
	if n := r.logs.count("the notice of a DM given up was not posted"); n != 1 || len(r.noticesIn(dmA)) != 0 {
		t.Fatalf("%d lines, notices %v", n, r.noticesIn(dmA))
	}
	if r.logs.count("channel="+dmA+" posts=1") != 1 {
		t.Fatal("the give-up itself is not logged")
	}
}

// RT-6.67 step 1: the yes is for the first waiting post alone: once that one is
// judged, a later post that rests unchecked in the same DM has none.
func TestRT667ARestingDMsYesIsForItsFirstPostAlone(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats: timeout")
	first := r.bot.write(dmA, alice, "first", r.c.Now())
	r.run(FreshEvery)
	b := r.h.bots[agent]
	if d := b.rests[dmA]; d == nil || !d.said || d.first.ID != first.ID {
		t.Fatalf("the rest %+v", d)
	}
	r.prover.always = map[string]error{alice: &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}}
	second := r.bot.write(dmA, alice, "second", r.c.Now())
	r.h.noteDone(context.Background(), first.ID, "n")
	r.fresh(agent)
	r.run(RestFor + FreshEvery)
	if d := b.rests[dmA]; d == nil || d.said || d.first.ID != second.ID {
		t.Fatalf("the rest %+v", d)
	}
}
