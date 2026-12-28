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
