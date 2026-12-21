package askhint

import (
	"testing"
	"time"
)

// A failing consumer waits longer each time, up to a minute, and a first failure waits a second
// (the review of #1274: the pause must not stay at a second).
func TestTheWaitAfterAFailureGrowsToAMinute(t *testing.T) {
	var got []time.Duration
	wait := time.Duration(0)
	for range 9 {
		wait = nextBackoff(wait)
		got = append(got, wait)
	}
	same(t, "waits", got, []time.Duration{time.Second, 2 * time.Second, 4 * time.Second, 8 * time.Second,
		16 * time.Second, 32 * time.Second, time.Minute, time.Minute, time.Minute})
}
