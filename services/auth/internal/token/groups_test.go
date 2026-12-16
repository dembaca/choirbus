package token

// The shared group vectors (tests/vectors/groups.json): the console's twin
// (console/server/tests/test_groups.py, config.in_group and config.check_group)
// reads the same file, so the login service and the console match a member or
// operator group alike.

import (
	"encoding/json"
	"os"
	"testing"
)

type groupVectors struct {
	Match []struct {
		Group  string   `json:"group"`
		Claims []string `json:"claims"`
		In     bool     `json:"in"`
	} `json:"match"`
	Accepted []string `json:"accepted"`
	Refused  []string `json:"refused"`
}

func TestTheSharedGroupVectors(t *testing.T) {
	raw, err := os.ReadFile("../../../../tests/vectors/groups.json")
	if err != nil {
		t.Fatal(err)
	}
	var v groupVectors
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	if len(v.Match) == 0 || len(v.Accepted) == 0 || len(v.Refused) == 0 {
		t.Fatalf("empty vectors: %+v", v)
	}
	for _, m := range v.Match {
		if got := InGroup(m.Claims, m.Group); got != m.In {
			t.Errorf("InGroup(%q, %q) = %v, want %v", m.Claims, m.Group, got, m.In)
		}
	}
	for _, g := range v.Accepted {
		if err := CheckGroup(g); err != nil {
			t.Errorf("CheckGroup(%q) refused: %v", g, err)
		}
	}
	for _, g := range v.Refused {
		if CheckGroup(g) == nil {
			t.Errorf("CheckGroup(%q) accepted", g)
		}
	}
}
