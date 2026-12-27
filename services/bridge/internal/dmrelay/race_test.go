package dmrelay

import (
	"context"
	"errors"
	"net/http"
	"sync"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/directdm"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// racyDM: two concurrent opens of one new direct channel both get it, but a
// post right after the one that lost the insert is refused with 403 (presumed:
// a membership cache its path leaves stale); `refuse` 403s are owed besides.
type racyDM struct {
	*fake
	mu       sync.Mutex
	inFlight int
	stale    int
	attempts int
}

func (f *racyDM) DirectChannel(ctx context.Context, other string) (string, error) {
	f.mu.Lock()
	f.inFlight++
	if f.inFlight > 1 {
		f.stale++
	}
	f.mu.Unlock()
	time.Sleep(50 * time.Millisecond)
	f.mu.Lock()
	f.inFlight--
	f.mu.Unlock()
	return f.fake.DirectChannel(ctx, other)
}

func (f *racyDM) Create(ctx context.Context, ch, text, root string, props map[string]any) (string, error) {
	f.mu.Lock()
	f.attempts++
	stale := f.stale > 0
	if stale {
		f.stale--
	}
	f.mu.Unlock()
	if stale {
		return "", &mm.StatusError{Status: http.StatusForbidden, Err: errors.New("403 Forbidden")}
	}
	return f.fake.Create(ctx, ch, text, root, props)
}

// RT-6.47 (as RT-6.13 step 7): two DMs of one agent relayed at once to a bot
// it has no direct channel with yet both arrive, with no post refused.
func TestRT647TwoConcurrentRelaysToANewDMBothArrive(t *testing.T) {
	h, f, _, _ := rig(t)
	bot := &racyDM{fake: f}
	h.Bots = bots{bot}
	var wg sync.WaitGroup
	errs := make([]error, 2)
	for i, id := range []string{reqID, reqID2} {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, errs[i] = ask(h, id, `{"to":"@lab-agent","text":"go?"}`)
		}()
	}
	wg.Wait()
	for i, err := range errs {
		if err != nil {
			t.Errorf("DM %d not relayed: %v", i+1, err)
		}
	}
	if len(f.created) != 2 || bot.attempts != 2 {
		t.Fatalf("posted: %d of 2 in %d attempts", len(f.created), bot.attempts)
	}
}

// RT-6.47 (as RT-6.13 step 7): a relayed DM refused with 403 right after the
// open is posted once more into the same channel; a second 403 is the answer.
func TestRT647ADMRefusedWith403IsPostedOnceMore(t *testing.T) {
	old := directdm.RetryAfter
	directdm.RetryAfter = time.Millisecond
	defer func() { directdm.RetryAfter = old }()
	for _, c := range []struct {
		stale, attempts, posts int
		ok                     bool
	}{{1, 2, 1, true}, {2, 2, 0, false}} {
		h, f, _, _ := rig(t)
		bot := &racyDM{fake: f, stale: c.stale}
		h.Bots = bots{bot}
		_, err := ask(h, reqID, `{"to":"@lab-agent","text":"go?"}`)
		if (err == nil) != c.ok || bot.attempts != c.attempts || len(f.created) != c.posts {
			t.Errorf("%d 403s: %d attempts, %d posts, %v", c.stale, bot.attempts, len(f.created), err)
		}
	}
}
