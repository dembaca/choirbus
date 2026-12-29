package permission

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// yesVector is tests/vectors/permission-yes.json, which the host's test reads too
// (mcp/tests/test_permission_yes_vector.py).
type yesVector struct {
	Space   []rune `json:"space"`
	Letters []rune `json:"letters"`
	Cases   []struct {
		Why     string  `json:"why"`
		Text    string  `json:"text"`
		Verdict *string `json:"verdict"`
	} `json:"cases"`
}

func readYesVector(t *testing.T) yesVector {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/vectors/permission-yes.json")
	if err != nil {
		t.Fatal(err)
	}
	var v yesVector
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	return v
}

// RT-6.13 step 7, RT-6.67 step 7: a yes counts only from a post never edited, a no
// always: the bridge takes as an edited yes every text the host reads as a yes, in
// the vector's forms, and no other.
func TestRT613AnEditedYesIsEveryTextTheHostReadsAsAYes(t *testing.T) {
	v := readYesVector(t)
	for _, c := range v.Cases {
		yes := c.Verdict != nil && *c.Verdict == "allow"
		if got := EditedYes(mm.Post{EditAt: 1, Message: c.Text}); got != yes {
			t.Errorf("%s (%q): edited yes %v, the host reads it a yes: %v", c.Why, c.Text, got, yes)
		}
		if EditedYes(mm.Post{Message: c.Text}) {
			t.Errorf("%s: a post never edited taken as an edited yes", c.Why)
		}
	}
}

// RT-6.13 step 7: the bridge's space and the id's letters are exactly the host's,
// code point by code point (the vector's `space` and `letters`).
func TestRT613TheBridgeReadsTheHostsSpacesAndLetters(t *testing.T) {
	v := readYesVector(t)
	space, letters := map[rune]bool{}, map[rune]bool{}
	for _, r := range v.Space {
		space[r] = true
	}
	for _, r := range v.Letters {
		letters[r] = true
	}
	for r := rune(0); r < 0x110000; r++ {
		if r >= 0xd800 && r < 0xe000 {
			continue // no text holds a surrogate
		}
		s := string(r)
		if got := EditedYes(mm.Post{EditAt: 1, Message: "yes" + s + "abcde"}); got != space[r] {
			t.Errorf("%U between the words: %v, the host %v", r, got, space[r])
		}
		lower := r < 128 && strings.ContainsRune("abcdefghijkmnopqrstuvwxyzABCDEFGHIJKMNOPQRSTUVWXYZ", r)
		if got := EditedYes(mm.Post{EditAt: 1, Message: "yes abcd" + s}); got != (lower || letters[r]) {
			t.Errorf("%U in the id: %v, the host %v", r, got, lower || letters[r])
		}
	}
}
