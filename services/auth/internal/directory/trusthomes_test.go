package directory

// RT-6.52 step 10a from 0.134.0 (the amendment of 2026-12-31 to ADR-024): the homes of a person's
// trust right are the homes of their own running agents, as before, and then the open homes they
// own or belong to, a group's home included, with no agent of theirs there. Halted and retired
// homes give nothing, another person's home gives nothing, and the list is bounded with the
// agents' homes first.

import (
	"slices"
	"strconv"
	"testing"
	"time"
)

// trustHomesLab: ann (anchor sub-ann.k) with a running agent in xhome, which is sub-x's and names
// her nowhere, and in norecord, which the directory holds no record of.
func trustHomesLab(t *testing.T) (*Store, Persons) {
	t.Helper()
	s, _ := open(t)
	loginAll(t, s, "sub-ann")
	exp := time.Now().Add(time.Hour).Unix()
	for _, r := range []AgentTrust{
		{Agent: "a-ann1", Owner: "sub-ann.k", Channels: []string{"xhome"}, Home: "xhome", Exp: exp},
		{Agent: "a-ann2", Owner: "sub-ann.k", Channels: []string{"norecord"}, Home: "norecord", Exp: exp},
	} {
		must(t, s.PutAgentTrust(ctx(t), r))
	}
	putHomes(t, s, Channel{Name: "xhome", Owner: "sub-x", Members: []string{"sub-x"}})
	return s, Persons{Store: s}
}

func putHomes(t *testing.T, s *Store, homes ...Channel) {
	t.Helper()
	for _, c := range homes {
		_, err := s.PutChannel(ctx(t), c, 0)
		must(t, err)
	}
}

// trustHomesOf reads the list and fails on an error.
func trustHomesOf(t *testing.T, p Persons, who Who) (homes []string, cut bool) {
	t.Helper()
	homes, cut, err := p.TrustHomesOf(ctx(t), who)
	must(t, err)
	return homes, cut
}

func TestTheTrustHomesAreTheAgentsHomesThenTheOpenHomesThePersonOwnsOrBelongsTo(t *testing.T) {
	s, p := trustHomesLab(t)
	halt, retired := &Halt{By: "sub-x", At: time.Now()}, &Retired{By: "sub-x", At: time.Now()}
	putHomes(t, s,
		Channel{Name: "owned", Owner: "sub-ann"},                              // hers, no agent
		Channel{Name: "member", Owner: "sub-x", Members: []string{"sub-ann"}}, // a member, no agent
		Channel{Name: "amember", Owner: "sub-x", Members: []string{"sub-x", "sub-ann"}},
		Channel{Name: "foreign", Owner: "sub-x", Members: []string{"sub-x", "sub-bob"}}, // neither hers nor a membership
		Channel{Name: "pub", Owner: "sub-x", Public: true},                              // public is no membership
		Channel{Name: "haltedowned", Owner: "sub-ann", Halt: halt},
		Channel{Name: "haltedmember", Owner: "sub-x", Members: []string{"sub-ann"}, Halt: halt},
		Channel{Name: "retiredowned", Owner: "sub-ann", Retired: retired},
		Channel{Name: "retiredmember", Owner: "sub-x", Members: []string{"sub-ann"}, Retired: retired},
	)
	got, cut := trustHomesOf(t, p, Who{Sub: "sub-ann"})
	wantList := []string{"norecord", "xhome", "amember", "member", "owned"}
	if !slices.Equal(got, wantList) || cut {
		t.Fatalf("trust homes %v (cut %v), want %v", got, cut, wantList)
	}
	// another person: only what names them
	loginAll(t, s, "sub-bob")
	got, _ = trustHomesOf(t, p, Who{Sub: "sub-bob"})
	want(t, slices.Equal(got, []string{"foreign"}), "bob's trust homes %v", got)
}

// A halted or retired home gives nothing with an agent of the person there either, as before.
func TestAHaltedOrRetiredHomeGivesNoTrustRightWithAnAgentEither(t *testing.T) {
	for name, edit := range map[string]func(*Channel){
		"halted":  func(c *Channel) { c.Halt = &Halt{By: "sub-x", At: time.Now()} },
		"retired": func(c *Channel) { c.Retired = &Retired{By: "sub-x", At: time.Now()} },
	} {
		t.Run(name, func(t *testing.T) {
			s, p := trustHomesLab(t)
			c, rev, _, err := s.Channel(ctx(t), "xhome")
			must(t, err)
			c.Members = append(c.Members, "sub-ann") // a member too
			edit(&c)
			_, err = s.PutChannel(ctx(t), c, rev)
			must(t, err)
			got, _ := trustHomesOf(t, p, Who{Sub: "sub-ann"})
			want(t, slices.Equal(got, []string{"norecord"}), "trust homes %v", got)
		})
	}
}

// The agents' homes alone are TrustHomes' as before 0.134.0, and reading them changes nothing.
func TestTrustHomesStaysTheHomesOfThePersonsOwnAgents(t *testing.T) {
	s, p := trustHomesLab(t)
	putHomes(t, s, Channel{Name: "owned", Owner: "sub-ann"},
		Channel{Name: "member", Owner: "sub-x", Members: []string{"sub-ann"}})
	for range 2 {
		wantSame(t, "the homes of ann's agents", []string{"norecord", "xhome"})(p.TrustHomes(ctx(t), "sub-ann"))
	}
	got, _ := trustHomesOf(t, p, Who{Sub: "sub-ann"})
	want(t, slices.Equal(got, []string{"norecord", "xhome", "member", "owned"}), "trust homes %v", got)
	wantSame(t, "after the wider read", []string{"norecord", "xhome"})(p.TrustHomes(ctx(t), "sub-ann"))
}

// A home offered for a handover is open for its owner and its members as for every list of a
// person's homes, while its groups give nobody anything (ADR-043 point 4).
func TestAHomeOfferedForAHandoverStaysATrustHomeOfItsOwnerAndMembersNotOfItsGroups(t *testing.T) {
	s := groupLab(t)
	p := Persons{Store: s}
	loginAll(t, s, "sub-owner", "sub-direct", "sub-g", "sub-new")
	c, rev, _, err := s.Channel(ctx(t), "teamhome")
	must(t, err)
	c.Offer = &Offer{To: "sub-new", By: "sub-owner", At: time.Now()}
	_, err = s.PutChannel(ctx(t), c, rev)
	must(t, err)
	for _, sub := range []string{"sub-owner", "sub-direct"} {
		got, _ := trustHomesOf(t, p, Who{Sub: sub})
		want(t, slices.Equal(got, []string{"teamhome"}), "%s during the handover: %v", sub, got)
	}
	got, _ := trustHomesOf(t, p, groupMember("/teams/alpha"))
	want(t, len(got) == 0, "a group gave %v during the handover", got)
	got, _ = trustHomesOf(t, p, Who{Sub: "sub-new"})
	want(t, len(got) == 0, "the person it is offered to has %v before accepting", got)
}

func TestAGroupsHomeIsATrustHomeOnlyWhileTheClaimAndTheGroupCount(t *testing.T) {
	s := groupLab(t)
	p := Persons{Store: s}
	loginAll(t, s, "sub-g")
	got, _ := trustHomesOf(t, p, groupMember("/teams/alpha"))
	want(t, slices.Equal(got, []string{"teamhome"}), "with the group's claim: %v", got)
	for _, claim := range [][]string{nil, {"/teams/beta"}, {"/teams"}} {
		got, _ = trustHomesOf(t, p, groupMember(claim...))
		want(t, len(got) == 0, "claim %q gave %v", claim, got)
	}
	for name, edit := range map[string]func(*Channel){
		"halted":  func(c *Channel) { c.Halt = &Halt{By: "sub-owner", At: time.Now()} },
		"retired": func(c *Channel) { c.Retired = &Retired{By: "sub-owner", At: time.Now()} },
	} {
		s := groupLab(t)
		loginAll(t, s, "sub-g")
		c, rev, _, err := s.Channel(ctx(t), "teamhome")
		must(t, err)
		edit(&c)
		_, err = s.PutChannel(ctx(t), c, rev)
		must(t, err)
		got, _ = trustHomesOf(t, Persons{Store: s}, groupMember("/teams/alpha"))
		want(t, len(got) == 0, "a %s group home gave %v", name, got)
	}
}

func TestAMemberWhoWasRemovedHasNoTrustHomeAtTheNextRead(t *testing.T) {
	s, _ := open(t)
	p := Persons{Store: s}
	loginAll(t, s, "sub-ann")
	rev, err := s.PutChannel(ctx(t), Channel{Name: "member", Owner: "sub-x", Members: []string{"sub-x", "sub-ann"}}, 0)
	must(t, err)
	got, _ := trustHomesOf(t, p, Who{Sub: "sub-ann"})
	want(t, slices.Equal(got, []string{"member"}), "as a member: %v", got)
	_, err = s.PutChannel(ctx(t), Channel{Name: "member", Owner: "sub-x", Members: []string{"sub-x"}}, rev)
	must(t, err)
	got, _ = trustHomesOf(t, p, Who{Sub: "sub-ann"})
	want(t, len(got) == 0, "after the removal: %v", got)
}

// Without an anchor in the directory there is no subject to publish on: no right, as before.
func TestAPersonWithoutAnAnchorHasNoTrustHome(t *testing.T) {
	s, _ := open(t)
	putHomes(t, s, Channel{Name: "owned", Owner: "sub-new"})
	got, cut := trustHomesOf(t, Persons{Store: s}, Who{Sub: "sub-new"})
	want(t, len(got) == 0 && !cut, "trust homes %v, cut %v", got, cut)
}

func TestTheTrustHomesAreBoundedWithTheAgentsHomesFirst(t *testing.T) {
	s, p := trustHomesLab(t) // her agents' homes sort after every h…
	var owned []string
	for i := range TrustHomesMax - 2 {
		owned = append(owned, "h"+strconv.Itoa(1000+i))
		putHomes(t, s, Channel{Name: owned[i], Owner: "sub-ann"})
	}
	got, cut := trustHomesOf(t, p, Who{Sub: "sub-ann"})
	full := append([]string{"norecord", "xhome"}, owned...)
	if len(got) != TrustHomesMax || cut || !slices.Equal(got, full) {
		t.Fatalf("at the bound: %d homes, cut %v: %v", len(got), cut, got)
	}
	putHomes(t, s, Channel{Name: "a-first-by-name", Owner: "sub-ann"}, Channel{Name: "z-last", Owner: "sub-ann"})
	got, cut = trustHomesOf(t, p, Who{Sub: "sub-ann"})
	wantCut := append([]string{"norecord", "xhome", "a-first-by-name"}, owned[:TrustHomesMax-3]...)
	if !cut || !slices.Equal(got, wantCut) {
		t.Fatalf("over the bound: %d homes, cut %v: %v", len(got), cut, got)
	}
}

// A person with agents in more homes than the bound keeps every one of them, as before 0.134.0,
// when the list had no bound: the bound leaves out only homes without an agent of theirs.
func TestTheHomesOfThePersonsAgentsAreNeverCutByTheBound(t *testing.T) {
	s, p := trustHomesLab(t)
	exp := time.Now().Add(time.Hour).Unix()
	agents := []string{"norecord", "xhome"}
	for i := range TrustHomesMax + 3 {
		h := "g" + strconv.Itoa(1000+i)
		agents = append(agents, h)
		must(t, s.PutAgentTrust(ctx(t), AgentTrust{Agent: "a-" + h, Owner: "sub-ann.k", Channels: []string{h}, Home: h, Exp: exp}))
	}
	slices.Sort(agents)
	got, cut := trustHomesOf(t, p, Who{Sub: "sub-ann"})
	if cut || !slices.Equal(got, agents) {
		t.Fatalf("agents' homes alone: %d homes, cut %v: %v", len(got), cut, got)
	}
	own, err := p.TrustHomes(ctx(t), "sub-ann")
	must(t, err)
	want(t, slices.Equal(own, agents), "TrustHomes %v", own)
	putHomes(t, s, Channel{Name: "a-owned-no-agent", Owner: "sub-ann"})
	got, cut = trustHomesOf(t, p, Who{Sub: "sub-ann"})
	if !cut || !slices.Equal(got, agents) {
		t.Fatalf("with a home without an agent: %d homes, cut %v: %v", len(got), cut, got)
	}
}
