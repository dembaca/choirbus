package permission

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// slowOpen is a bot whose DirectChannel takes `takes` on the rig's clock.
type slowOpen struct {
	*fakePoster
	r     *rig
	takes time.Duration
	opens int
}

func (f *slowOpen) DirectChannel(ctx context.Context, user string) (string, error) {
	f.opens++
	f.r.now = f.r.now.Add(f.takes)
	return f.fakePoster.DirectChannel(ctx, user)
}

// RT-6.13 step 7: a prompt the bridge reaches after the host's wait (wait_ms
// from the receive time) posts nothing, neither before the direct channel is
// opened nor between that and the post; the answer is the code late and the
// prompt is forgotten, so the same id can be asked again. Within the wait, and
// without wait_ms (an older host), the prompt is posted as before; wait_ms
// above requests.MaxWait counts as MaxWait.
func TestRT613APromptPastTheHostsWaitPostsNothing(t *testing.T) {
	for _, c := range []struct {
		name          string
		wait          int64
		before, takes time.Duration
		posted        bool
		opens         int
	}{
		{"past before the open", 35_000, 36 * time.Second, 0, false, 0},
		{"past during the open", 35_000, 30 * time.Second, 10 * time.Second, false, 1},
		{"within", 35_000, 30 * time.Second, time.Second, true, 1},
		{"no wait_ms", 0, time.Hour, time.Hour, true, 1},
		{"capped", 600_000, requests.MaxWait + time.Second, 0, false, 0},
	} {
		r := newRig(t)
		bot := &slowOpen{fakePoster: &fakePoster{name: "own", clock: 1000}, r: r, takes: c.takes}
		r.h.Bots = fakeBots{"coder": bot}
		req := requests.Request{V: 1, Kind: "permission", WaitMs: c.wait, Received: r.now,
			Payload: json.RawMessage(prompt10("abcde", "alice", "Alice", "Bash: ls"))}
		r.now = r.now.Add(c.before)
		_, err := r.h.Piece(context.Background(), "coder", req)
		if c.posted != (err == nil) || len(bot.created) != map[bool]int{true: 1}[c.posted] || bot.opens != c.opens {
			t.Errorf("%s: %d posts, %d opens, %v", c.name, len(bot.created), bot.opens, err)
		}
		if !c.posted && !errors.Is(err, requests.ErrLate) {
			t.Errorf("%s: %v is not late", c.name, err)
		}
		if !c.posted { // forgotten: the same id is asked again and posted
			if _, err := r.do("coder", prompt10("abcde", "alice", "Alice", "Bash: ls")); err != nil || len(bot.created) != 1 {
				t.Errorf("%s: the id stays taken: %d posts, %v", c.name, len(bot.created), err)
			}
		}
	}
}
