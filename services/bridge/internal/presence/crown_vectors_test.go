package presence

import (
	"encoding/json"
	"os"
	"slices"
	"testing"
	"time"
)

// crownVector is one case of tests/vectors/crown-handover.json (#618): the MCP
// server's test reads the same cases, so both decide the holder alike.
type crownVector struct {
	Name   string `json:"name"`
	Events []struct {
		At   float64 `json:"at"`
		Name string  `json:"name"`
		Take bool    `json:"take"`
		To   string  `json:"to"`
	} `json:"events"`
	Now    float64 `json:"now"`
	Beat   float64 `json:"beat"`
	Holder string  `json:"holder"`
}

func secs(s float64) time.Duration { return time.Duration(s * float64(time.Second)) }

func TestTheHandoverVectorsHoldAsOnTheMCPServer(t *testing.T) {
	raw, err := os.ReadFile("../../../../tests/vectors/crown-handover.json")
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Cases []crownVector `json:"cases"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil || len(doc.Cases) == 0 {
		t.Fatalf("vectors: %v", err)
	}
	for _, v := range doc.Cases {
		t.Run(v.Name, func(t *testing.T) {
			e := newHandover(t)
			e.c.Beat = secs(v.Beat)
			for _, ev := range v.Events {
				e.at(secs(ev.At))
				e.claim(ev.Name, Claim{Take: ev.Take, To: ev.To})
			}
			e.at(secs(v.Now))
			e.holder(v.Holder)
		})
	}
}

// renewalVector is one case of tests/vectors/crown-renewal.json (#1416, RT-6.38
// step 1) or crown-since.json (#1573's review): the MCP server's and the
// console's tests read the same cases, so the bridge orders a renewal's claim
// and reads its since as the hosts do. Since is any JSON value, as it stands.
type renewalVector struct {
	Name   string `json:"name"`
	Events []struct {
		At    float64         `json:"at"`
		Name  string          `json:"name"`
		Since json.RawMessage `json:"since"`
	} `json:"events"`
	Now   float64  `json:"now"`
	Order []string `json:"order"`
}

func epoch(s float64) time.Time { return time.Unix(0, 0).Add(secs(s)) }

// replayVector feeds a vector's claims and renewals to c and marks each
// claimant fresh in snap at the vector's now.
func replayVector(t *testing.T, c *Claims, snap *Snapshot, v renewalVector) {
	t.Helper()
	now := epoch(v.Now)
	for i, ev := range v.Events {
		msg := map[string]any{"v": 1}
		if ev.Since != nil {
			msg["since"] = ev.Since
		}
		data, _ := json.Marshal(msg)
		body, err := DecodeClaim(data)
		if err != nil {
			t.Fatal(err)
		}
		c.ObservedClaim("home", ev.Name, uint64(i+1), epoch(ev.At), body)
		fresh(snap, now, ev.Name)
	}
}

func TestTheRenewalVectorsOrderAsOnTheMCPServer(t *testing.T) {
	var cases []renewalVector
	for _, file := range []string{"crown-renewal.json", "crown-since.json"} {
		raw, err := os.ReadFile("../../../../tests/vectors/" + file)
		if err != nil {
			t.Fatal(err)
		}
		var doc struct {
			Cases []renewalVector `json:"cases"`
		}
		if err := json.Unmarshal(raw, &doc); err != nil || len(doc.Cases) == 0 {
			t.Fatalf("vectors %s: %v", file, err)
		}
		cases = append(cases, doc.Cases...)
	}
	for _, v := range cases {
		t.Run(v.Name, func(t *testing.T) {
			now := epoch(v.Now)
			c := &Claims{Clock: func() time.Time { return now }}
			c.Begin()
			c.Commit()
			snap := New()
			replayVector(t, c, snap, v)
			c.Seed(now)
			var got []string
			for _, k := range c.Qualified("home", snap, CrownWindow, nil) {
				got = append(got, k.Name)
			}
			if !slices.Equal(got, v.Order) {
				t.Fatalf("order %v, want %v", got, v.Order)
			}
		})
	}
}
