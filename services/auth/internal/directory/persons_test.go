package directory

import (
	"slices"
	"strconv"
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

// #1547: an agent whose credential ended within AnswerGrace still takes answers (Answerable), and
// is in the member's sphere among the ended agents, after all running ones, for its last presence
// and attestation. Ended agents never push out running ones: the running ones come first up to
// SphereAgentsMax, the ended ones fill what is left, and they set no Cut.
func TestAMembersSphereKeepsEndedAgentsAfterTheRunningOnes(t *testing.T) {
	s, _ := open(t)
	now := time.Unix(1_800_000_000, 0)
	p := Persons{Store: s, Now: func() time.Time { return now }}
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutChannel(ctx(t), Channel{Name: "big", Owner: "sub-x", Members: []string{"sub-ann"}}, 0); err != nil {
		t.Fatal(err)
	}
	ended, running := now.Add(-time.Hour), now.Add(time.Hour)
	putAll(t, s, big("a-ann", "ann.k", ended, 1))              // her own, ended an hour ago
	putAll(t, s, big("a-far", "x", now.Add(-25*time.Hour), 2)) // a day past: in nothing
	for i := range 5 {
		putAll(t, s, big("e-"+strconv.Itoa(i), "x", ended, i+10))
	}
	for i := range SphereAgentsMax - 3 {
		putAll(t, s, big("r-"+strconv.Itoa(i), "x", running, i+10))
	}
	if got, err := p.Answerable(ctx(t), "sub-ann"); err != nil || !slices.Equal(got, []string{"big"}) {
		t.Fatalf("answerable %v, %v", got, err)
	}
	sp := wantSphere(t, p, sphereSize{SphereAgentsMax - 3, 3, false})
	wantNames(t, "a day past its expiry", slices.Concat(sp.Agents, sp.Ended), func(n string) bool { return n != "a-far" })
	wantNames(t, "running", sp.Agents, func(n string) bool { return n[0] == 'r' })
	// three more running agents: the ended ones make room, nothing is cut
	for i := range 3 {
		putAll(t, s, big("r-more"+strconv.Itoa(i), "x", running, i+1000))
	}
	wantSphere(t, p, sphereSize{SphereAgentsMax, 0, false})
	// one more: the running ones are cut at the bound
	putAll(t, s, big("r-last", "x", running, 2000))
	wantSphere(t, p, sphereSize{SphereAgentsMax, 0, true})
}

// big is the trust record of agent name of owner, at home in big, with its exp and iat.
func big(name, owner string, exp time.Time, iat int) AgentTrust {
	return AgentTrust{Agent: name, Owner: owner, Channels: []string{"big"}, Home: "big", Exp: exp.Unix(), Iat: int64(iat)}
}

// putAll writes the trust records.
func putAll(t *testing.T, s *Store, records ...AgentTrust) {
	t.Helper()
	for _, r := range records {
		if err := s.PutAgentTrust(ctx(t), r); err != nil {
			t.Fatal(err)
		}
	}
}

// sphereSize is how many running and ended agents a sphere holds and whether it is cut.
type sphereSize struct {
	running, ended int
	cut            bool
}

// wantSphere reads ann's sphere and fails unless it has the size want.
func wantSphere(t *testing.T, p Persons, want sphereSize) Sphere {
	t.Helper()
	sp, err := p.Sphere(ctx(t), "sub-ann")
	if err != nil {
		t.Fatal(err)
	}
	if got := (sphereSize{len(sp.Agents), len(sp.Ended), sp.Cut}); got != want {
		t.Fatalf("sphere %+v, want %+v", got, want)
	}
	return sp
}

// wantNames fails for the first agent whose name ok refuses.
func wantNames(t *testing.T, what string, agents []SphereAgent, ok func(string) bool) {
	t.Helper()
	if i := slices.IndexFunc(agents, func(a SphereAgent) bool { return !ok(a.Name) }); i >= 0 {
		t.Fatalf("%s: %v", what, agents[i])
	}
}
