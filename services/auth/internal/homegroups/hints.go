package homegroups

import (
	"strings"
	"sync"
	"time"
)

// hintEvery is how often one identity's short-name warning is logged; hintsMax bounds the
// identities remembered.
const (
	hintEvery = time.Hour
	hintsMax  = 10000
)

// Hints says when to warn that a token's group claim holds no full path (ADR-043 point 2): a
// mapper without "Full group path" writes "alpha" for "/teams/alpha", so no home's group ever
// counts and nobody learns why. Once an hour per identity, and only for a claim that holds
// groups at all: an empty claim is not the mapper's doing. The zero value is ready.
type Hints struct {
	mu   sync.Mutex
	last map[string]time.Time
}

// ShortOnly reports whether to warn now for the identity sub with this claim, and notes it.
func (h *Hints) ShortOnly(sub string, claim []string, now time.Time) bool {
	if !shortOnly(claim) {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if at, ok := h.last[sub]; ok && now.Sub(at) < hintEvery {
		return false
	}
	if h.last == nil || len(h.last) >= hintsMax {
		h.last = map[string]time.Time{}
	}
	h.last[sub] = now
	return true
}

// shortOnly: the claim holds entries, and none starts with "/".
func shortOnly(claim []string) bool {
	if len(claim) == 0 {
		return false
	}
	for _, g := range claim {
		if strings.HasPrefix(g, "/") {
			return false
		}
	}
	return true
}
