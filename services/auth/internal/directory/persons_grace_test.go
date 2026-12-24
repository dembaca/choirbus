package directory

// #1547 (RT-6.43): a member's sphere and answer right with the agents whose credential ended within
// AnswerGrace. Beside persons_test.go, in a file of its own, so that file's mean complexity does not
// grow.

import (
	"slices"
	"strconv"
	"testing"
	"time"
)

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
