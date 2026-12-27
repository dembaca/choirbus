package permission

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/directdm"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// racyDM is Mattermost's POST /api/v4/channels/direct under two concurrent
// calls for one pair of users with no direct channel yet: both get the one
// stored channel, but a post right after the call that lost the insert is
// refused with 403 api.context.permissions.app_error (presumed: a membership
// cache the losing path leaves stale). Calls one at a time never race.
type racyDM struct {
	*fakePoster
	mu       sync.Mutex
	inFlight int
	stale    int // 403s owed to the losers of a race
	attempts int
}

func (f *racyDM) DirectChannel(ctx context.Context, user string) (string, error) {
	f.mu.Lock()
	f.inFlight++
	if f.inFlight > 1 {
		f.stale++ // this call races another one
	}
	f.mu.Unlock()
	time.Sleep(50 * time.Millisecond) // both calls in flight before either answers, as in the lab
	f.mu.Lock()
	f.inFlight--
	f.mu.Unlock()
	return "dm-" + user, nil
}

func (f *racyDM) Create(ctx context.Context, dm, text, root string, props map[string]any) (string, error) {
	f.mu.Lock()
	f.attempts++
	stale := f.stale > 0
	if stale {
		f.stale--
	}
	f.mu.Unlock()
	if stale {
		return "", forbidden()
	}
	return f.fakePoster.Create(ctx, dm, text, root, props)
}

func forbidden() error {
	return &mm.StatusError{Status: http.StatusForbidden,
		Err: errors.New("mattermost POST /api/v4/posts: 403 Forbidden: api.context.permissions.app_error")}
}

// RT-6.13 step 7: two prompts of one agent to one person with no direct
// channel yet, sent at once, both reach the person's DM; neither is lost to
// the direct channel's creation race (the lab, dev 6f92710e1: the first got a
// 403 on its post and was shown nowhere, not in the DM and not in the console).
// The opens run one at a time, so no post is refused and none is retried.
func TestRT613TwoConcurrentPromptsToANewDMBothArrive(t *testing.T) {
	r := newRig(t)
	bot := &racyDM{fakePoster: &fakePoster{name: "own", clock: 1000}}
	r.h.Bots = fakeBots{"coder": bot}
	var wg sync.WaitGroup
	errs := make([]error, 2)
	for i, id := range []string{"abcde", "fghij"} {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, errs[i] = r.do("coder", prompt10(id, "alice", "Alice", "Bash: ls "+id))
		}()
	}
	wg.Wait()
	for i, err := range errs {
		if err != nil {
			t.Errorf("prompt %d not relayed: %v", i+1, err)
		}
	}
	if len(bot.created) != 2 || bot.attempts != 2 {
		t.Fatalf("posted in the DM: %d of 2 in %d attempts: %+v", len(bot.created), bot.attempts, bot.created)
	}
}

// refusing answers Create with errs in turn, then posts.
type refusing struct {
	*fakePoster
	errs     []error
	attempts int
}

func (f *refusing) Create(ctx context.Context, dm, text, root string, props map[string]any) (string, error) {
	f.attempts++
	if f.attempts <= len(f.errs) {
		return "", f.errs[f.attempts-1]
	}
	return f.fakePoster.Create(ctx, dm, text, root, props)
}

// RT-6.13 step 7: a post refused with 403 right after the open is tried once
// more into the same DM; a second 403 is a real no, and another error is not
// retried. A prompt not relayed is logged with ids only.
func TestRT613APromptRefusedWith403IsPostedOnceMore(t *testing.T) {
	old := directdm.RetryAfter
	directdm.RetryAfter = time.Millisecond
	defer func() { directdm.RetryAfter = old }()
	boom := &mm.StatusError{Status: http.StatusInternalServerError, Err: errors.New("mattermost: 500")}
	for _, c := range []struct {
		name     string
		errs     []error
		attempts int
		ok       bool
	}{
		{"403 then posted", []error{forbidden()}, 2, true},
		{"403 twice", []error{forbidden(), forbidden()}, 2, false},
		{"500", []error{boom}, 1, false},
	} {
		r := newRig(t)
		var logged bytes.Buffer
		r.h.Log = slog.New(slog.NewTextHandler(&logged, nil))
		bot := &refusing{fakePoster: &fakePoster{name: "own", clock: 1000}, errs: c.errs}
		r.h.Bots = fakeBots{"coder": bot}
		_, err := r.do("coder", prompt10("abcde", "alice", "Alice", "Bash: secret-cmd"))
		if (err == nil) != c.ok || bot.attempts != c.attempts {
			t.Errorf("%s: %d attempts, %v", c.name, bot.attempts, err)
		}
		if posts := map[bool]int{true: 1, false: 0}[c.ok]; len(bot.created) != posts {
			t.Errorf("%s: %d posts", c.name, len(bot.created))
		}
		line := logged.String()
		if !c.ok && !strings.Contains(line, "permission: a prompt was not relayed") {
			t.Errorf("%s: no warning: %q", c.name, line)
		}
		for _, private := range []string{"secret-cmd", "Alice", "alice", acct} {
			if strings.Contains(line, private) {
				t.Errorf("%s: the log names %q: %q", c.name, private, line)
			}
		}
	}
}
