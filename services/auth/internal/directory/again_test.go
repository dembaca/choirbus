package directory

import (
	"slices"
	"testing"
	"time"
)

// RT-6.50 step 8: a login sees only homes that are open when its credential is issued. The
// second read keeps a home the trust index gave on the first read's ground: one the first read
// kept for want of a record stays while it still has none; one that had a record then and has
// none now, or has a closed one now, is not open.
func TestTheSecondReadKeepsAHomeWithoutARecordOnlyWhereTheFirstHadNone(t *testing.T) {
	s, _ := open(t)
	now := time.Unix(1_800_000_000, 0)
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	for _, c := range []Channel{
		{Name: "recorded", Owner: "sub-x", Members: []string{"sub-x"}},
		{Name: "staying", Owner: "sub-x", Members: []string{"sub-x"}},
	} {
		if _, err := s.PutChannel(ctx(t), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	// ann's agents: two homes with a record, two without one (from before the import)
	for agent, home := range map[string]string{"agent-r": "recorded", "agent-s": "staying",
		"agent-u": "unrecorded", "agent-l": "laterhalted"} {
		if err := s.PutAgentTrust(ctx(t), AgentTrust{Agent: agent, Owner: "ann.k", Channels: []string{home},
			Home: home, Exp: now.Unix() + 900}); err != nil {
			t.Fatal(err)
		}
	}
	p := Persons{Store: s, Now: func() time.Time { return now }}
	who := Who{Sub: "sub-ann"}
	c, noRecord := WithNoRecord(ctx(t))
	var first LoginHomes
	var err error
	if first.Visible, err = p.VisibleOf(c, who); err != nil {
		t.Fatal(err)
	}
	if first.Answerable, err = p.Answerable(c, who.Sub); err != nil {
		t.Fatal(err)
	}
	if first.Trust, err = p.TrustHomes(c, who.Sub); err != nil {
		t.Fatal(err)
	}
	first.NoRecord = noRecord.Homes()
	all := []string{"laterhalted", "recorded", "staying", "unrecorded"}
	for what, got := range map[string][]string{"visible": first.Visible, "answerable": first.Answerable, "trust": first.Trust} {
		if !slices.Equal(got, all) {
			t.Fatalf("the first read's %s homes: %v, want %v", what, got, all)
		}
	}
	if want := []string{"laterhalted", "unrecorded"}; !slices.Equal(first.NoRecord, want) {
		t.Fatalf("the first read noted %v without a record, want %v", first.NoRecord, want)
	}

	// between the reads: a record goes, and a home without one gets a halted one
	if err := s.kv.Delete(ctx(t), channelPrefix+"recorded"); err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutChannel(ctx(t), Channel{Name: "laterhalted", Owner: "sub-x", Members: []string{"sub-x"},
		Halt: &Halt{By: "sub-x"}}, 0); err != nil {
		t.Fatal(err)
	}
	again, err := p.Again(ctx(t), who, first)
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"staying", "unrecorded"}
	for what, got := range map[string][]string{"visible": again.Visible, "answerable": again.Answerable, "trust": again.Trust} {
		if !slices.Equal(got, want) {
			t.Errorf("the second read's %s homes: %v, want %v", what, got, want)
		}
	}
}

// RT-6.50 step 8, RT-6.70 step 2: the second read keeps a home of the role wish while it is open and
// still the person's own, as WishTargets read it: not one that closed, not one handed to someone
// else, not one whose record is gone.
func TestTheSecondReadKeepsAWishHomeOnlyWhileItIsOpenAndThePersonsOwn(t *testing.T) {
	s, _ := open(t)
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	homes := []string{"halts", "handed", "stays"}
	for _, h := range homes {
		if _, err := s.PutChannel(ctx(t), Channel{Name: h, Owner: "sub-ann", Members: []string{"sub-ann"}}, 0); err != nil {
			t.Fatal(err)
		}
	}
	first := LoginHomes{Wish: append(slices.Clone(homes), "norecord")}
	edit := func(name string, change func(*Channel)) {
		c, rev, ok, err := s.Channel(ctx(t), name)
		if err != nil || !ok {
			t.Fatalf("home %s: %v", name, err)
		}
		change(&c)
		if _, err := s.PutChannel(ctx(t), c, rev); err != nil {
			t.Fatal(err)
		}
	}
	p := Persons{Store: s}
	who := Who{Sub: "sub-ann"}
	got, err := p.Again(ctx(t), who, first)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(got.Wish, homes) {
		t.Fatalf("with nothing changed the second read keeps %v, want %v", got.Wish, homes)
	}
	edit("halts", func(c *Channel) { c.Halt = &Halt{By: "sub-ann", At: time.Now(), Why: "closed"} })
	edit("handed", func(c *Channel) { c.Owner = "sub-bob" })
	if got, err = p.Again(ctx(t), who, first); err != nil {
		t.Fatal(err)
	}
	if want := []string{"stays"}; !slices.Equal(got.Wish, want) {
		t.Errorf("the second read keeps %v, want %v", got.Wish, want)
	}
}
