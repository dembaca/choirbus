package permission

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// RT-6.67 step 7, RT-6.13 step 7: a yes counts only from a post that was never
// edited, a no also after an edit. Claims takes a yes from an edited post with or
// without a prompt: one written before the prompt and edited (the poll neither
// carries it nor writes a line), and every one at a handler that holds no open
// prompt, after a restart; the person-DM reader leaves it, and nobody carries it
// (persondm.TestRT667AYesCountsOnlyFromAPostNeverEditedAlsoInAPersonsDM). An
// edited no it takes only as a prompt's answer, as any other post.
func TestRT667AnEditedYesIsClaimedWithOrWithoutAPromptAnEditedNoOnlyAsAnAnswer(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	before := mm.Post{ID: "p-before", UserID: acct, ChannelID: dm, CreateAt: 999, EditAt: 1500, Message: "yes abcde"}
	r.bridge.posts = []mm.Post{before}
	r.poll()
	if s := r.subjects(); len(s) != 0 {
		t.Fatalf("carried %v", s)
	}
	if n := r.lines(EditedYesText); n != 0 {
		t.Fatalf("%d lines on a post from before the prompt", n)
	}
	if !r.h.Claims(dm, before) {
		t.Fatal("an edited yes from before the prompt is not claimed")
	}
	after := mm.Post{ID: "p-after", UserID: acct, ChannelID: dm, CreateAt: 1001, EditAt: 1500, Message: "yes abcde"}
	if !r.h.Claims(dm, after) {
		t.Fatal("an edited yes after the prompt is not claimed while the prompt is open")
	}
	restarted := newRig(t)
	if !restarted.h.Claims(dm, after) {
		t.Fatal("a handler without the prompt does not claim an edited yes")
	}
	noBefore := mm.Post{ID: "n-before", UserID: acct, ChannelID: dm, CreateAt: 999, EditAt: 1500, Message: "no abcde"}
	noAfter := mm.Post{ID: "n-after", UserID: acct, ChannelID: dm, CreateAt: 1001, EditAt: 1500, Message: "no abcde"}
	unedited := mm.Post{ID: "y-before", UserID: acct, ChannelID: dm, CreateAt: 999, Message: "yes abcde"}
	switch {
	case r.h.Claims(dm, noBefore) || r.h.Claims(dm, unedited):
		t.Fatal("a post from before the prompt that is no edited yes is claimed")
	case !r.h.Claims(dm, noAfter):
		t.Fatal("an edited no after the prompt is not claimed while the prompt is open")
	case restarted.h.Claims(dm, noAfter) || restarted.h.Claims(dm, unedited):
		t.Fatal("a handler without the prompt claims a post that is no edited yes")
	}
}

// fakeTold is the seen bucket's keys of the lines on edited yeses.
type fakeTold struct {
	mu      sync.Mutex
	keys    map[string]bool
	readErr error
	marks   int
}

func (f *fakeTold) EditedTold(_ context.Context, post string, editAt int64) (bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.readErr != nil {
		return false, f.readErr
	}
	return f.keys[fmt.Sprintf("e.%s.%d", post, editAt)], nil
}

func (f *fakeTold) MarkEditedTold(_ context.Context, post string, editAt int64) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.keys == nil {
		f.keys = map[string]bool{}
	}
	f.keys[fmt.Sprintf("e.%s.%d", post, editAt)] = true
	f.marks++
	return nil
}

func (f *fakeTold) has(post string, editAt int64) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.keys[fmt.Sprintf("e.%s.%d", post, editAt)]
}

// RT-6.13 step 7: the poll's line on an edited yes is kept per post and edit in the
// seen bucket, so a restarted bridge whose poll reads the same post again posts no
// second line; the key is written only after the line went out, and a key that was
// not read sends none yet.
func TestRT613PollTheLineOnAnEditedYesComesOnceAcrossARestart(t *testing.T) {
	told := &fakeTold{}
	post := mm.Post{ID: "p1", UserID: acct, CreateAt: 1001, EditAt: 1500, Message: "yes abcde"}
	r := newRig(t)
	r.h.Edited = &Teller{Told: told, Log: quiet}
	if _, err := r.do("coder", prompt10(rid, "alice", "alice", "Bash: ls")); err != nil {
		t.Fatal(err)
	}
	r.bridge.posts = []mm.Post{post}
	r.bridge.failMake = context.DeadlineExceeded
	r.poll()
	if told.has("p1", 1500) || r.lines(EditedYesText) != 0 {
		t.Fatal("the key was written for a line that did not go out")
	}
	r.bridge.failMake = nil
	told.readErr = errors.New("seen bucket down")
	r.now = r.now.Add(FastEvery)
	r.poll()
	if r.lines(EditedYesText) != 0 {
		t.Fatal("a line went out while its key was not read")
	}
	told.readErr = nil
	r.now = r.now.Add(FastEvery)
	r.poll()
	if r.lines(EditedYesText) != 1 || !told.has("p1", 1500) {
		t.Fatalf("%d lines, key %v", r.lines(EditedYesText), told.has("p1", 1500))
	}

	restarted := newRig(t) // a fresh handler and Teller over the same seen bucket
	restarted.h.Edited = &Teller{Told: told, Log: quiet}
	if _, err := restarted.do("coder", prompt10(rid, "alice", "alice", "Bash: ls")); err != nil {
		t.Fatal(err)
	}
	restarted.bridge.posts = []mm.Post{post}
	restarted.poll()
	restarted.now = restarted.now.Add(FastEvery)
	restarted.poll()
	if n := restarted.lines(EditedYesText); n != 0 || len(restarted.subjects()) != 0 || told.marks != 1 {
		t.Fatalf("%d lines after the restart, carried %v, %d keys written", n, restarted.subjects(), told.marks)
	}
}

// RT-6.13 step 7, RT-6.67 step 7: the poll and the person-DM reader share one
// Teller, so the two asking for the same post and edit at once post one line.
func TestRT667OneTellerPostsOneLineForThePollAndTheReader(t *testing.T) {
	tl := &Teller{Told: &fakeTold{}, Log: quiet}
	post := mm.Post{ID: "p1", EditAt: 1500}
	var mu sync.Mutex
	posted := 0
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _ = tl.Tell(context.Background(), post, func(context.Context, string) error {
				mu.Lock()
				posted++
				mu.Unlock()
				time.Sleep(time.Millisecond)
				return nil
			})
		}()
	}
	wg.Wait()
	if posted != 1 {
		t.Fatalf("%d lines", posted)
	}
}

// fakeJudged is the person-DM reader's judged keys (`pdm.<post>`) in the seen bucket.
type fakeJudged struct {
	mu sync.Mutex
	m  map[string]string
}

func (f *fakeJudged) MarkDMPost(_ context.Context, post, value string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.m == nil {
		f.m = map[string]string{}
	}
	f.m[post] = value
	return nil
}

func (f *fakeJudged) get(post string) string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.m[post]
}

// RT-6.13 step 7, RT-6.67 step 7: a yes counts only from a post never edited, a no
// always; one the poll carried before its edit counted then. The poll sends no line
// on it at a later poll, it is Carried while the prompt is open and ClosedClaims
// after its close, and its judged key tells the person-DM reader, also after a
// restart, to leave it without a line.
func TestRT613AnAnswerCarriedBeforeItsEditGetsNoLine(t *testing.T) {
	r := opened(t)
	judged := &fakeJudged{}
	r.h.Judged = judged
	dm := "dm-" + acct
	post := mm.Post{ID: "p-yes", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: "yes abcde"}
	r.bridge.posts = []mm.Post{post}
	r.poll()
	if s := r.subjects(); len(s) != 1 || judged.get(post.ID) != "n" {
		t.Fatalf("carried %v, judged %q", s, judged.get(post.ID))
	}
	edited := post
	edited.Message, edited.EditAt = "Yes abcde", 1500
	r.bridge.posts = []mm.Post{edited}
	r.now = r.now.Add(FastEvery)
	r.poll()
	if n := r.lines(EditedYesText); n != 0 || len(r.subjects()) != 1 {
		t.Fatalf("%d lines, carried %v", n, r.subjects())
	}
	if !r.h.Carried(dm, edited) || r.h.Carried("dm-other", edited) || r.h.Carried(dm, mm.Post{ID: "p-other"}) {
		t.Fatal("Carried names another post or DM, or not the carried one")
	}
	if _, err := r.do("coder", note10(rid, "done", true)); err != nil {
		t.Fatal(err)
	}
	if !r.h.Carried(dm, edited) {
		t.Fatal("not Carried after the prompt's close")
	}
	r.now = r.now.Add(ClosedClaims + time.Second)
	if r.h.Carried(dm, edited) {
		t.Fatal("Carried past ClosedClaims")
	}
}
