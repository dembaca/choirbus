package presence

import (
	"encoding/json"
	"os"
	"slices"
	"testing"
	"time"
)

// withdrawVector is one case of tests/vectors/crown-withdraw.json (#1573,
// RT-6.38 step 1): the MCP server's and the console's tests read the same
// cases, so the bridge drops a withdrawn claim as the hosts do.
type withdrawVector struct {
	Name   string          `json:"name"`
	Events []withdrawEvent `json:"events"`
	Now    float64         `json:"now"`
	Order  []string        `json:"order"`
	Holder string          `json:"holder"`
}

type withdrawEvent struct {
	At        float64  `json:"at"`
	Seq       uint64   `json:"seq"`
	Name      string   `json:"name"`
	Take      bool     `json:"take"`
	To        string   `json:"to"`
	Since     *float64 `json:"since"`
	Withdrawn bool     `json:"withdrawn"`
	Body      *string  `json:"body"`
	Error     bool     `json:"error"`
}

// body is the event's message as a host writes it.
func (ev withdrawEvent) body() []byte {
	switch {
	case ev.Body != nil:
		return []byte(*ev.Body)
	case ev.Withdrawn:
		return []byte(`"withdrawn"`)
	}
	msg := map[string]any{"v": 1}
	if ev.Since != nil {
		msg["since"] = *ev.Since
	}
	if ev.Take {
		msg["take"] = true
	}
	if ev.To != "" {
		msg["to"] = ev.To
	}
	data, _ := json.Marshal(msg)
	return data
}

// withdrawEnv is a home whose members are the vector's names, read to the
// end, with the claim order's rule wired; its clock is the newest time seen.
type withdrawEnv struct {
	c     *Claims
	snap  *Snapshot
	clk   time.Time
	names []string
}

func newWithdrawEnv(v withdrawVector) *withdrawEnv {
	e := &withdrawEnv{snap: New(), clk: epoch(v.Events[0].At)}
	e.c = &Claims{Clock: func() time.Time { return e.clk }, Presence: e.snap, Member: e.snap.CrownMember}
	e.c.Begin()
	e.c.Commit()
	for _, ev := range v.Events {
		if !slices.Contains(e.names, ev.Name) {
			e.names = append(e.names, ev.Name)
		}
	}
	for i, n := range e.names {
		e.snap.ObservedMember("home", n, e.clk, uint64(i+1))
	}
	e.at(e.clk)
	return e
}

// at moves the clock to t when it is newer, every presence fresh then.
func (e *withdrawEnv) at(t time.Time) {
	if t.After(e.clk) {
		e.clk = t
	}
	fresh(e.snap, e.clk, e.names...)
}

func (e *withdrawEnv) deliver(t *testing.T, i int, ev withdrawEvent) {
	t.Helper()
	body, err := DecodeClaim(ev.body())
	if (err != nil) != ev.Error {
		t.Fatalf("event %d: error %v, want one: %v", i, err, ev.Error)
	}
	if err != nil {
		return
	}
	seq := ev.Seq
	if seq == 0 {
		seq = uint64(i + 1)
	}
	e.at(epoch(ev.At))
	e.c.ObservedClaim("home", ev.Name, seq, epoch(ev.At), body)
}

func TestTheWithdrawVectorsHoldAsOnTheMCPServer(t *testing.T) {
	raw, err := os.ReadFile("../../../../tests/vectors/crown-withdraw.json")
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Cases []withdrawVector `json:"cases"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil || len(doc.Cases) == 0 {
		t.Fatalf("vectors: %v", err)
	}
	for _, v := range doc.Cases {
		t.Run(v.Name, func(t *testing.T) {
			e := newWithdrawEnv(v)
			for i, ev := range v.Events {
				e.deliver(t, i, ev)
			}
			e.at(epoch(v.Now))
			var got []string
			for _, k := range e.c.Qualified("home", e.snap, CrownWindow, e.snap.CrownMember) {
				got = append(got, k.Name)
			}
			holder := e.c.Holder("home", e.snap, CrownWindow, e.snap.CrownMember)
			if !slices.Equal(got, v.Order) || holder != v.Holder {
				t.Fatalf("order %v holder %q, want %v %q", got, holder, v.Order, v.Holder)
			}
		})
	}
}

func TestAWithdrawalIsKeptADay(t *testing.T) {
	now := epoch(1000)
	c := &Claims{Clock: func() time.Time { return now }}
	c.Begin()
	c.Commit()
	c.ObservedClaim("home", "a", 1, epoch(1000), Claim{})
	c.ObservedClaim("home", "a", 2, epoch(1010), Claim{Withdrawn: true})
	c.ObservedClaim("home", "a", 1, epoch(1000), Claim{})
	if got := c.Claimants("home"); len(got) != 0 {
		t.Fatalf("a late claim counted again: %v", got)
	}
	// a day after the withdrawal it is forgotten, as the stream forgets the claim
	now = epoch(1010).Add(ClaimKeep)
	c.Seed(now)
	c.ObservedClaim("home", "a", 1, epoch(1000).Add(ClaimKeep), Claim{})
	if got := c.Claimants("home"); !slices.Equal(got, []string{"a"}) {
		t.Fatalf("claimants %v", got)
	}
}
