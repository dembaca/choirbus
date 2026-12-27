package persondm

import (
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
