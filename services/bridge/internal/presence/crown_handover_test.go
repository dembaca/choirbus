package presence

import (
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// handover is a home with three fresh members claiming in the order a, b, c,
// read to the end, with the claim order's rule wired (RT-6.38 step 12, #597).
// Its clock moves with at.
type handoverEnv struct {
	t    *testing.T
	c    *Claims
	snap *Snapshot
	clk  time.Time
	seq  uint64
}

func newHandover(t *testing.T) *handoverEnv {
	t.Helper()
	e := &handoverEnv{t: t, snap: New(), clk: t0, seq: 3}
	e.c = &Claims{Clock: func() time.Time { return e.clk }, Presence: e.snap, Member: e.snap.CrownMember}
	e.c.Begin()
	e.c.Observed("home", "a", 1, t0.Add(-3*time.Hour))
	e.c.Observed("home", "b", 2, t0.Add(-2*time.Hour))
	e.c.Observed("home", "c", 3, t0.Add(-time.Hour))
	e.c.Seed(t0)
	e.c.Commit()
	for i, n := range []string{"a", "b", "c"} {
		e.snap.ObservedMember("home", n, t0.Add(-time.Hour), uint64(i+1))
	}
	e.at(0)
	return e
}

// at moves the server's time to t0+d, every presence fresh then.
func (e *handoverEnv) at(d time.Duration) {
	e.clk = t0.Add(d)
	fresh(e.snap, e.clk, "a", "b", "c")
}

// claim is a live claim of name at the current time.
func (e *handoverEnv) claim(name string, body Claim) {
	e.seq++
	e.c.ObservedClaim("home", name, e.seq, e.clk, body)
}

func (e *handoverEnv) holder(want string) {
	e.t.Helper()
	if got := e.c.Holder("home", e.snap, CrownWindow, e.snap.CrownMember); got != want {
		e.t.Fatalf("at %s: holder %q, want %q", e.clk.Sub(t0), got, want)
	}
}

func TestHandoverTakeBeforeReleaseTakerHoldsFromTheRelease(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.holder("a")
	e.at(20 * time.Second)
	e.claim("a", Claim{To: "c"}) // a's release: the order is b, c, a now
	e.holder("c")
	if name, at := e.c.HolderClaim("home", e.snap, CrownWindow, e.snap.CrownMember); name != "c" ||
		!at.Equal(t0.Add(10*time.Second)) {
		t.Fatalf("holder claim %q %s", name, at)
	}
	// the crown record stays the raw claim order
	if q := e.c.Qualified("home", e.snap, CrownWindow, e.snap.CrownMember); q[0].Name != "b" {
		t.Fatalf("qualified %v", q)
	}
}

// #618: a release naming c before c's take: c holds from the release on (the
// taker it awaits), never a again and never b, the claim order's first; c's take
// keeps it. A taker that never takes holds two crown beats from the release, then
// the claim order decides (b), never a.
func TestHandoverReleaseBeforeTakeNeverBackToTheReleaser(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("a", Claim{To: "c"}) // recorded, c's take not yet marked
	e.holder("c")                // awaited: never a again, nor b
	e.at(30 * time.Second)
	e.claim("c", Claim{Take: true})
	e.holder("c")

	e = newHandover(t)
	e.at(10 * time.Second)
	e.claim("a", Claim{To: "c"})
	e.at(10*time.Second + 2*DefaultBeat - time.Second)
	e.holder("c")
	e.at(10*time.Second + 2*DefaultBeat)
	e.holder("b") // c never took: the claim order, never a
}

// #618 (the read of #604): once the taker took and then claimed plainly (its own
// release), the handover is spent: a take again within HandoverKeep is pending in
// the claim order, never the taker by the old handover.
func TestASpentHandoverCountsNoSecondTake(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("a", Claim{To: "c"})
	e.at(11 * time.Second)
	e.claim("c", Claim{Take: true})
	e.holder("c")
	e.at(20 * time.Second)
	e.claim("c", Claim{}) // c releases plainly: the order is b, a, c
	e.holder("b")
	e.at(30 * time.Second)
	e.claim("c", Claim{Take: true}) // within HandoverKeep of a's release
	e.holder("b")
}

func TestHandoverTakerStaleOrGoneIsTheClaimOrderAtOnce(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"})
	e.holder("c")
	e.snap.Observed("c", "owner", "", Online, e.clk.Add(-CrownWindow))
	e.holder("b")
	e.snap.Observed("c", "owner", "", Bye, e.clk)
	e.holder("b")
}

func TestAPlainReleaseIsTheClaimOrder(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{})
	e.holder("b")
	// a to naming the claimer itself, or from one that is not first, records nothing
	e.claim("b", Claim{To: "b"})
	e.holder("c")
	e.claim("a", Claim{To: "b"}) // a is last: no handover
	e.holder("c")
}

func TestAHandoverSeenOnlyInAReplayIsNone(t *testing.T) {
	e := newHandover(t)
	e.c.Begin()
	e.c.Observed("home", "a", 1, t0.Add(-3*time.Hour))
	e.c.Observed("home", "b", 2, t0.Add(-2*time.Hour))
	e.c.ObservedClaim("home", "c", 4, t0.Add(-time.Minute), Claim{Take: true})
	e.c.ObservedClaim("home", "a", 5, t0, Claim{To: "c"})
	e.c.Commit()
	e.holder("b")
	// nor before the claims were read, nor without the claim order's rule
	c := &Claims{Clock: func() time.Time { return t0 }, Presence: e.snap}
	c.ObservedClaim("home", "a", 1, t0, Claim{To: "c"})
	if len(c.handovers) != 0 {
		t.Fatal("recorded before the claims were read")
	}
	e.c.Presence = nil
	e.at(10 * time.Second)
	e.claim("b", Claim{To: "c"})
	if len(e.c.handovers) != 0 {
		t.Fatal("recorded without the claim order's rule")
	}
}

func TestTheHandoverBoundIsTwoCrownBeats(t *testing.T) {
	for _, beat := range []time.Duration{0, 30 * time.Second} {
		e := newHandover(t)
		e.c.Beat = beat
		bound := 2 * DefaultBeat
		if beat > 0 {
			bound = 2 * beat
		}
		e.at(10 * time.Second)
		e.claim("c", Claim{Take: true})
		e.at(20 * time.Second)
		e.claim("a", Claim{To: "c"}) // the bound counts from the release, the later
		e.at(20*time.Second + bound - time.Second)
		e.holder("c")
		e.at(20*time.Second + bound)
		e.holder("b")
		// a later take restarts the bound, while the handover is younger than HandoverKeep
		e.claim("c", Claim{Take: true})
		e.holder("c")
		e.at(20*time.Second + 2*bound - time.Second)
		e.holder("c")
		e.at(20*time.Second + 2*bound)
		e.holder("b")
	}
}

func TestTheHandoverCountsForHandoverKeep(t *testing.T) {
	e := newHandover(t)
	e.c.Beat = 5 * time.Minute
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"})
	e.at(10*time.Second + HandoverKeep - time.Second)
	e.holder("c")
	e.at(10*time.Second + HandoverKeep)
	e.holder("b")
}

func TestTheReleasersByeInsideTheBoundKeepsTheTaker(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"})
	e.at(20 * time.Second)
	e.snap.Observed("a", "owner", "", Bye, e.clk)
	e.holder("c")
}

// A claim whose take or to is bad still counts in the claim order (RT-6.38
// step 12, #597).
func TestABadTakeOrToStillCounts(t *testing.T) {
	e := newHandover(t)
	r := &ClaimsReader{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Into: e.c}
	e.at(10 * time.Second)
	r.one(&nats.Msg{Subject: "presence.crown.home.c", Data: []byte(`{"v":1,"take":"yes"}`)}, 10, e.clk)
	r.one(&nats.Msg{Subject: "presence.crown.home.a", Data: []byte(`{"v":1,"to":"-c"}`)}, 11, e.clk)
	if got := e.c.Claimants("home"); !slices.Equal(got, []string{"a", "b", "c"}) {
		t.Fatalf("claimants %v", got)
	}
	e.holder("b") // a moved behind, no handover recorded
	if q := e.c.Qualified("home", e.snap, CrownWindow, nil); q[0].Name != "b" || q[2].Name != "a" {
		t.Fatalf("qualified %v", q)
	}
	r.one(&nats.Msg{Subject: "presence.crown.home.b", Data: []byte(`{"v":1,"to":"c"}`)}, 12, e.clk)
	e.holder("c") // the claim order's first after b's release: c's take was not true
	r.one(&nats.Msg{Subject: "presence.crown.home.c", Data: []byte(`{"v":1,"take":true}`)}, 13, e.clk)
	e.holder("c")
}

// A claimant that is no member of the home is skipped, first in the claim
// order or not, and records no handover (#597).
func TestANonMemberFirstIsSkipped(t *testing.T) {
	e := newHandover(t)
	snap := e.snap
	member := func(ch, n string) bool { return n != "a" && snap.CrownMember(ch, n) }
	e.c.Member = member
	if got := e.c.Holder("home", e.snap, CrownWindow, member); got != "b" {
		t.Fatalf("holder %q", got)
	}
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"}) // a is not first by the rule: nothing recorded
	if len(e.c.handovers) != 0 {
		t.Fatal("a non-member recorded a handover")
	}
}

// RT-6.38 step 12 (#597), as natsbus records it: a claim with to from a
// claimant that is not first of the claim order, or naming the claimer itself,
// records nothing.
func TestOnlyTheFirstRecordsAHandoverAndNeverToItself(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true}) // the order is a, b, c
	e.claim("b", Claim{To: "c"})    // b is not first
	if len(e.c.handovers) != 0 {
		t.Fatalf("a claimant not first recorded %v", e.c.handovers)
	}
	e.holder("a")
	e.claim("a", Claim{Take: true, To: "a"}) // first, naming itself
	if len(e.c.handovers) != 0 {
		t.Fatalf("a claim naming its claimer recorded %v", e.c.handovers)
	}
	e.holder("c") // the claim order: c, b, a
}

// #597: before the memberships were read every claimant reads as no member,
// so no handover is recorded; once they are, it is.
func TestNoHandoverBeforeTheMembershipsWereRead(t *testing.T) {
	e := newHandover(t)
	read := false
	e.c.MembersRead = func() bool { return read }
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"})
	if len(e.c.handovers) != 0 {
		t.Fatalf("recorded before the memberships were read: %v", e.c.handovers)
	}
	read = true
	e.claim("b", Claim{To: "c"}) // b is first now (b, c, a)
	if h := e.c.handovers["home"]; h.from != "b" || h.to != "c" {
		t.Fatalf("handover %+v", h)
	}
}

// #597: agentOK refuses what the MCP server's natsbus.agent_ok refuses. The
// lists are read from natsbus.py as text, so neither side drifts alone; the
// MCP side's test_natsbus.py reads this file's list back.
func TestTheReservedNamesAreTheMCPServers(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "mcp", "src", "choirbus", "natsbus.py"))
	if err != nil {
		t.Fatal(err)
	}
	block := regexp.MustCompile(`(?s)\nRESERVED_NAMES = frozenset\(\((.*?)\)\)`).FindSubmatch(src)
	prefix := regexp.MustCompile(`\nPERSON_NAME_PREFIX = "([^"]*)"`).FindSubmatch(src)
	if block == nil || prefix == nil {
		t.Fatal("natsbus.py: RESERVED_NAMES or PERSON_NAME_PREFIX not found")
	}
	var py []string
	for _, m := range regexp.MustCompile(`"([^"]+)"`).FindAllSubmatch(block[1], -1) {
		py = append(py, string(m[1]))
	}
	slices.Sort(py)
	if !slices.Equal(py, slices.Sorted(slices.Values(reservedNames))) {
		t.Fatalf("reservedNames %v, natsbus.RESERVED_NAMES %v", reservedNames, py)
	}
	if string(prefix[1]) != personNamePrefix {
		t.Fatalf("personNamePrefix %q, natsbus.PERSON_NAME_PREFIX %q", personNamePrefix, prefix[1])
	}
	for _, r := range reservedNames {
		if agentOK(r) || agentOK(strings.ToUpper(r)) || !agentOK(r+"0") {
			t.Errorf("%q: agentOK wrong", r)
		}
	}
}

// #597: a reserved name in to never records a handover, so it cannot replace
// one that still counts (the sessions keep it too).
func TestAReservedToKeepsTheHandover(t *testing.T) {
	e := newHandover(t)
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"}) // a hands to c; order b, c, a
	c, err := DecodeClaim([]byte(`{"v":1,"to":"member"}`))
	if err != nil {
		t.Fatal(err)
	}
	e.claim("b", c)
	if h := e.c.handovers["home"]; h.from != "a" || h.to != "c" {
		t.Fatalf("handover %+v", h)
	}
}

// #597: after a start the presences arrive only with each agent's next one;
// until the reader listened for CrownWindow no handover is recorded, as the
// real first may not be in the snapshot yet.
func TestNoHandoverBeforeThePresencesWereRead(t *testing.T) {
	e := newHandover(t)
	read := false
	e.c.PresencesRead = func() bool { return read }
	e.at(10 * time.Second)
	e.claim("c", Claim{Take: true})
	e.claim("a", Claim{To: "c"})
	if len(e.c.handovers) != 0 {
		t.Fatalf("recorded before the presences were read: %v", e.c.handovers)
	}
	read = true
	e.claim("b", Claim{To: "c"}) // b is first now (b, c, a)
	if h := e.c.handovers["home"]; h.from != "b" || h.to != "c" {
		t.Fatalf("handover %+v", h)
	}
}

func TestThePresencesAreReadOneCrownWindowAfterTheSubscription(t *testing.T) {
	clk := t0
	s := New()
	s.Clock = func() time.Time { return clk }
	if s.PresencesRead() {
		t.Fatal("read before the subscription")
	}
	s.MarkPresencesSubscribed()
	clk = clk.Add(CrownWindow - time.Second)
	s.MarkPresencesSubscribed() // a later call keeps the first time
	if s.PresencesRead() {
		t.Fatal("read before CrownWindow passed")
	}
	clk = clk.Add(time.Second)
	if !s.PresencesRead() {
		t.Fatal("not read after CrownWindow")
	}
}
