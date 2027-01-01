package directory

import (
	"cmp"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

// An operator's anchor and channels (RT-6.43): the anchor only when the
// directory holds one, never made; the public channels and the member's.
func TestPersonsReadTheAnchorAndTheVisibleChannels(t *testing.T) {
	s, _ := open(t)
	p := Persons{Store: s}
	if a, ok, err := p.Anchor(ctx(t), "sub-ann"); err != nil || ok || a != "" {
		t.Fatalf("unbound: %q %v %v", a, ok, err)
	}
	if _, ok, _ := p.Anchor(ctx(t), "sub-ann"); ok {
		t.Fatal("the read made an anchor")
	}
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	if a, ok, err := p.Anchor(ctx(t), "sub-ann"); err != nil || !ok || a != "ann.k" {
		t.Fatalf("bound: %q %v %v", a, ok, err)
	}
	for _, c := range []Channel{
		{Name: "open", Owner: "sub-x", Public: true},
		{Name: "mine", Owner: "sub-x", Members: []string{"sub-ann"}},
		{Name: "theirs", Owner: "sub-x", Members: []string{"sub-x"}},
	} {
		if _, err := s.PutChannel(ctx(t), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	got, err := p.Visible(ctx(t), "sub-ann")
	if err != nil || !slices.Equal(got, []string{"mine", "open"}) {
		t.Fatalf("visible %v, %v", got, err)
	}
}

// RT-6.46 step 4, decision 9: the goal records a person may read are those of the channels it
// is a member of and the public ones, never those of agents that only trust the person (a
// private channel it is no member of, which an agent there lists the person as trusted for).
func TestAPersonReadsGoalsOfMembershipsAndPublicChannelsNotOfTrustingAgents(t *testing.T) {
	s, _ := open(t)
	now := time.Unix(1_800_000_000, 0)
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	for _, c := range []Channel{
		{Name: "open", Owner: "sub-x", Public: true},
		{Name: "mine", Owner: "sub-x", Members: []string{"sub-ann"}},
		{Name: "theirs", Owner: "sub-x", Members: []string{"sub-x"}},
	} {
		if _, err := s.PutChannel(ctx(t), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	// an agent in the private channel `theirs` trusts ann directly
	if err := s.PutAgentTrust(ctx(t), AgentTrust{Agent: "agent-x", Owner: "bob.k", Trusted: []string{"ann.k"},
		Channels: []string{"theirs"}, Exp: now.Unix() + 900}); err != nil {
		t.Fatal(err)
	}
	p := Persons{Store: s, Now: func() time.Time { return now }}
	if got, err := p.Visible(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"mine", "open", "theirs"}) {
		t.Fatalf("visible %v, %v", got, err)
	}
	if got, err := p.Readable(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"mine", "open"}) {
		t.Fatalf("readable %v, %v", got, err)
	}
	// a non-member reads a public channel's goals and nothing of a private one
	if got, err := p.Readable(ctx(t), "sub-nobody"); err != nil || !slices.Equal(got, []string{"open"}) {
		t.Fatalf("a non-member reads %v, %v", got, err)
	}
}

// ADR-023 point 5, RT-6.50 step 8: the console's lists leave out halted and
// retired channels, also those an agent's trust opens; a lift lists them again.
func TestThePersonListsLeaveOutHaltedAndRetiredChannels(t *testing.T) {
	s, _ := open(t)
	now := time.Unix(1_800_000_000, 0)
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	for _, c := range []Channel{
		{Name: "fine", Owner: "sub-x", Members: []string{"sub-ann"}},
		{Name: "halted", Owner: "sub-x", Members: []string{"sub-ann"}, Halt: &Halt{By: "sub-x"}},
		{Name: "retired", Owner: "sub-x", Members: []string{"sub-ann"}, Retired: &Retired{By: "sub-x"}},
		{Name: "pubhalt", Owner: "sub-x", Public: true, Halt: &Halt{By: "sub-x"}},
		{Name: "trusted", Owner: "sub-x", Members: []string{"sub-x"}, Halt: &Halt{By: "sub-x"}},
	} {
		if _, err := s.PutChannel(ctx(t), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	if err := s.PutAgentTrust(ctx(t), AgentTrust{Agent: "agent-x", Owner: "ann.k", Channels: []string{"trusted", "fine"},
		Home: "trusted", Exp: now.Unix() + 900}); err != nil {
		t.Fatal(err)
	}
	if err := s.PutAgentTrust(ctx(t), AgentTrust{Agent: "agent-y", Owner: "ann.k", Channels: []string{"fine"},
		Home: "fine", Exp: now.Unix() + 900}); err != nil {
		t.Fatal(err)
	}
	p := Persons{Store: s, Now: func() time.Time { return now }}
	if got, err := p.Visible(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"fine"}) {
		t.Fatalf("visible %v, %v", got, err)
	}
	if got, err := p.Readable(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"fine"}) {
		t.Fatalf("readable %v, %v", got, err)
	}
	if got, err := p.Answerable(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"fine"}) {
		t.Fatalf("answerable %v, %v", got, err)
	}
	c, rev, _, err := s.Channel(ctx(t), "trusted")
	if err != nil {
		t.Fatal(err)
	}
	c.Halt = nil
	if _, err := s.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	if got, err := p.Visible(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"fine", "trusted"}) {
		t.Fatalf("visible after the lift %v, %v", got, err)
	}
}

// ADR-035 point 2: a member's sphere is the open homes they own or belong to and their own
// agents' homes; their own agents first, then the agents whose attested home is in the sphere,
// at most SphereAgentsMax; no public channel they do not belong to, no guest channel, no halted
// or retired home, no expired record.
func TestAMembersSphere(t *testing.T) {
	s, _ := open(t)
	p := Persons{Store: s}
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	retired := &Retired{By: "sub-x", At: time.Now()}
	for _, c := range []Channel{
		{Name: "own", Owner: "sub-ann"},
		{Name: "mine", Owner: "sub-x", Members: []string{"sub-ann"}},
		{Name: "open", Owner: "sub-x", Public: true},
		{Name: "old", Owner: "sub-x", Members: []string{"sub-ann"}, Retired: retired},
		{Name: "theirs", Owner: "sub-x", Members: []string{"sub-x"}},
		{Name: "guest", Owner: "sub-x", Members: []string{"sub-x"}},
	} {
		if _, err := s.PutChannel(ctx(t), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	exp := time.Now().Add(time.Hour).Unix()
	for _, r := range []AgentTrust{
		{Agent: "a-ann", Owner: "ann.k", Channels: []string{"open", "guest"}, Home: "open", Exp: exp, Iat: 1},
		{Agent: "a-x", Owner: "x", Channels: []string{"mine"}, Home: "mine", Exp: exp, Iat: 5},
		{Agent: "a-guest", Owner: "x", Channels: []string{"guest"}, Home: "guest", Exp: exp, Iat: 5},
		{Agent: "a-open", Owner: "x", Channels: []string{"open"}, Home: "open", Exp: exp, Iat: 5},
		{Agent: "a-old", Owner: "x", Channels: []string{"old"}, Home: "old", Exp: exp, Iat: 5},
		{Agent: "a-gone", Owner: "x", Channels: []string{"mine"}, Home: "mine", Exp: time.Now().Add(-time.Minute).Unix()},
	} {
		if err := s.PutAgentTrust(ctx(t), r); err != nil {
			t.Fatal(err)
		}
	}
	sp, err := p.Sphere(ctx(t), "sub-ann")
	if err != nil {
		t.Fatal(err)
	}
	// her own agent's home is the public channel open, which she does not belong to: not hers to read
	if !slices.Equal(sp.Homes, []string{"mine", "own"}) {
		t.Fatalf("homes %v", sp.Homes)
	}
	want := []SphereAgent{{Name: "a-ann", Owner: "ann.k"}, {Name: "a-x", Owner: "x"}}
	if !slices.Equal(sp.Agents, want) || sp.Cut {
		t.Fatalf("agents %v, cut %v", sp.Agents, sp.Cut)
	}
	// she leaves mine: at the next issue its home and its agent are gone
	c, rev, _, err := s.Channel(ctx(t), "mine")
	if err != nil {
		t.Fatal(err)
	}
	c.Members = nil
	if _, err := s.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	if sp, err = p.Sphere(ctx(t), "sub-ann"); err != nil || !slices.Equal(sp.Homes, []string{"own"}) ||
		!slices.Equal(sp.Agents, []SphereAgent{{Name: "a-ann", Owner: "ann.k"}}) {
		t.Fatalf("after leaving: %+v, %v", sp, err)
	}
}

func TestAMembersHomesAreBounded(t *testing.T) {
	s, _ := open(t)
	p := Persons{Store: s}
	for i := range SphereHomesMax + 3 {
		if _, err := s.PutChannel(ctx(t), Channel{Name: "h" + strconv.Itoa(1000+i), Owner: "sub-ann"}, 0); err != nil {
			t.Fatal(err)
		}
	}
	sp, err := p.Sphere(ctx(t), "sub-ann")
	if err != nil || len(sp.Homes) != SphereHomesMax || !sp.Cut {
		t.Fatalf("%d homes, cut %v, %v", len(sp.Homes), sp.Cut, err)
	}
}

func TestAMembersSphereIsCutAtTheBoundWithTheirOwnAgentsKept(t *testing.T) {
	s, _ := open(t)
	p := Persons{Store: s}
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutChannel(ctx(t), Channel{Name: "big", Owner: "sub-x", Members: []string{"sub-ann"}}, 0); err != nil {
		t.Fatal(err)
	}
	exp := time.Now().Add(time.Hour).Unix()
	if err := s.PutAgentTrust(ctx(t), AgentTrust{Agent: "a-ann", Owner: "ann.k", Channels: []string{"big"}, Home: "big", Exp: exp}); err != nil {
		t.Fatal(err)
	}
	for i := range SphereAgentsMax + 5 {
		r := AgentTrust{Agent: "a-" + strconv.Itoa(i), Owner: "x", Channels: []string{"big"}, Home: "big", Exp: exp, Iat: int64(i + 10)}
		if err := s.PutAgentTrust(ctx(t), r); err != nil {
			t.Fatal(err)
		}
	}
	sp, err := p.Sphere(ctx(t), "sub-ann")
	if err != nil {
		t.Fatal(err)
	}
	if len(sp.Agents) != SphereAgentsMax || !sp.Cut || sp.Agents[0].Name != "a-ann" {
		t.Fatalf("%d agents, cut %v, first %v", len(sp.Agents), sp.Cut, sp.Agents[0])
	}
	if sp.Agents[1].Name != "a-"+strconv.Itoa(SphereAgentsMax+4) {
		t.Fatalf("not the newest first: %v", sp.Agents[1])
	}
}

// RT-6.70 step 2: at most WishTargetsMax wish targets, those with the newest credentials, sorted by
// home and agent after the cut; one agent more drops the one with the oldest credential, and the
// cut says how many were left out.
func TestTheWishTargetsAreCutAtTheBoundOldestCredentialFirst(t *testing.T) {
	s, _ := open(t)
	p := Persons{Store: s}
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	for _, h := range []string{"hone", "htwo"} {
		if _, err := s.PutChannel(ctx(t), Channel{Name: h, Owner: "sub-ann", Members: []string{"sub-ann"}}, 0); err != nil {
			t.Fatal(err)
		}
	}
	exp := time.Now().Add(time.Hour).Unix()
	// The names run against the issue times, so the newest-first order is not the sorted one.
	target := func(i int) WishTarget {
		return WishTarget{Home: []string{"hone", "htwo"}[i%2], Agent: fmt.Sprintf("a-%03d", 999-i)}
	}
	put := func(i int) {
		w := target(i)
		r := AgentTrust{Agent: w.Agent, Owner: "ann.k", Channels: []string{w.Home}, Home: w.Home, Exp: exp, Iat: int64(1000 + i)}
		if err := s.PutAgentTrust(ctx(t), r); err != nil {
			t.Fatal(err)
		}
	}
	byHomeAndAgent := func(a, b WishTarget) int {
		return cmp.Or(strings.Compare(a.Home, b.Home), strings.Compare(a.Agent, b.Agent))
	}
	want := func(from, to int) []WishTarget {
		var out []WishTarget
		for i := from; i < to; i++ {
			out = append(out, target(i))
		}
		slices.SortFunc(out, byHomeAndAgent)
		return out
	}
	for i := range WishTargetsMax {
		put(i)
	}
	got, cut, err := p.WishTargets(ctx(t), "sub-ann")
	if err != nil || cut != 0 || !slices.Equal(got, want(0, WishTargetsMax)) {
		t.Fatalf("at the bound: %d targets, cut %d, %v", len(got), cut, err)
	}
	put(WishTargetsMax)
	got, cut, err = p.WishTargets(ctx(t), "sub-ann")
	if err != nil || cut != 1 || len(got) != WishTargetsMax {
		t.Fatalf("one over: %d targets, cut %d, %v", len(got), cut, err)
	}
	if slices.Contains(got, target(0)) || !slices.Contains(got, target(WishTargetsMax)) {
		t.Errorf("not the oldest credential cut: %v", got)
	}
	if !slices.Equal(got, want(1, WishTargetsMax+1)) {
		t.Errorf("not sorted by home and agent after the cut: %v", got[:4])
	}
}
