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
	v := loadGroupVectors(t)
	t.Run("match", func(t *testing.T) { checkGroupMatches(t, v) })
	t.Run("accepted", func(t *testing.T) { checkGroupsAccepted(t, v.Accepted) })
	t.Run("refused", func(t *testing.T) { checkGroupsRefused(t, v.Refused) })
}

func loadGroupVectors(t *testing.T) groupVectors {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/vectors/groups.json")
	if err != nil {
		t.Fatal(err)
	}
	var v groupVectors
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	requireNonEmpty(t, "match", len(v.Match))
	requireNonEmpty(t, "accepted", len(v.Accepted))
	requireNonEmpty(t, "refused", len(v.Refused))
	return v
}

func requireNonEmpty(t *testing.T, what string, n int) {
	t.Helper()
	if n == 0 {
		t.Fatalf("empty vectors: no %s", what)
	}
}

func checkGroupMatches(t *testing.T, v groupVectors) {
	for _, m := range v.Match {
		if got := InGroup(m.Claims, m.Group); got != m.In {
			t.Errorf("InGroup(%q, %q) = %v, want %v", m.Claims, m.Group, got, m.In)
		}
	}
}

func checkGroupsAccepted(t *testing.T, groups []string) {
	for _, g := range groups {
		if err := CheckGroup(g); err != nil {
			t.Errorf("CheckGroup(%q) refused: %v", g, err)
		}
	}
}

func checkGroupsRefused(t *testing.T, groups []string) {
	for _, g := range groups {
		if CheckGroup(g) == nil {
			t.Errorf("CheckGroup(%q) accepted", g)
		}
	}
}
