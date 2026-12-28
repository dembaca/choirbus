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

// blockingUsers is a Mattermost whose user read waits for release, after it tells
// entered: the poll holds inside the account's read (anchorOf), before its publish.
type blockingUsers struct {
	u       mm.User
	entered chan struct{}
	release chan struct{}
}

func (b *blockingUsers) GetUser(context.Context, string) (mm.User, error) {
	select {
	case b.entered <- struct{}{}:
	default:
	}
	<-b.release
	return b.u, nil
}

// blockedPoll starts a poll of post that holds inside the account's read, and waits
// until it does; the returned done closes once the poll ended after release.
func blockedPoll(t *testing.T, r *rig, post mm.Post) (release, done chan struct{}) {
	t.Helper()
	users := &blockingUsers{u: r.users.u, entered: make(chan struct{}, 1), release: make(chan struct{})}
	r.h.mu.Lock()
	r.h.Users, r.h.anchors = users, nil // the account is read again, not cached
	r.h.mu.Unlock()
	r.bridge.mu.Lock()
	r.bridge.posts = []mm.Post{post}
	r.bridge.mu.Unlock()
	done = make(chan struct{})
	go func() {
		r.poll()
		close(done)
	}()
	select {
	case <-users.entered:
	case <-time.After(2 * time.Second):
		close(users.release)
		t.Fatal("the poll did not read the account")
	}
	return users.release, done
}

// RT-6.13 step 7, RT-6.67 step 7: a yes counts only from a post never edited, a no
// always. The poll read "yes abcde" before the person edited it and carries it: from
// before the account's read to the end it is Carried, so the person-DM reader, which
// reads the edited post meanwhile and asks Carried again under the Teller's lock right
// before its line (TellUnless, as persondm's editedYes does), sends no line, and the
// yes is carried as the poll read it.
func TestRT613AYesThePollIsCarryingGetsNoLineOnItsEdit(t *testing.T) {
	r := opened(t)
	r.h.Edited = &Teller{Log: quiet}
	dm := "dm-" + acct
	post := mm.Post{ID: "p-yes", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: "yes abcde"}
	release, done := blockedPoll(t, r, post)
	edited := post
	edited.Message, edited.EditAt = "Yes abcde", 1500
	carried := r.h.Carried(dm, edited)
	posted, err := r.h.Edited.TellUnless(context.Background(), edited, func() bool { return r.h.Carried(dm, edited) },
		func(context.Context, string) error { return nil })
	close(release)
	<-done
	if !carried || posted || err != nil {
		t.Fatalf("Carried %v while the poll carries it; the reader's line went out %v (%v)", carried, posted, err)
	}
	if s := r.subjects(); len(s) != 1 || !r.h.Carried(dm, edited) {
		t.Fatalf("carried %v", s)
	}
}

// RT-6.13 step 7: a carry that failed leaves the post not Carried, so the reader's line
// goes out on its edit, and the next poll judges it again.
func TestRT613AFailedCarryIsNotCarried(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	r.pub.fail = true
	post := mm.Post{ID: "p-yes", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: "yes abcde"}
	r.bridge.posts = []mm.Post{post}
	r.poll()
	if len(r.subjects()) != 0 || r.h.Carried(dm, post) {
		t.Fatalf("carried %v, Carried %v", r.subjects(), r.h.Carried(dm, post))
	}
}

// RT-6.13 step 7, RT-6.67 step 7: once the person was told that the yes of an edit
// does not count, the poll that read the post before the edit carries that yes no
// more; a no it read is carried all the same: a no always counts.
func TestRT613AYesWhoseEditWasToldIsNotCarriedANoIs(t *testing.T) {
	for _, tc := range []struct {
		read string
		want int
	}{{"yes abcde", 0}, {"no abcde", 1}} {
		r := opened(t)
		r.h.Edited = &Teller{Log: quiet}
		dm := "dm-" + acct
		post := mm.Post{ID: "p-ans", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: tc.read}
		edited := post
		edited.Message, edited.EditAt = "yes abcde", 1500
		if posted, err := r.h.Edited.Tell(context.Background(), edited,
			func(context.Context, string) error { return nil }); !posted || err != nil {
			t.Fatalf("the reader's line: %v %v", posted, err)
		}
		r.bridge.posts = []mm.Post{post}
		r.poll()
		if s := r.subjects(); len(s) != tc.want {
			t.Fatalf("%q read before its edit: carried %v", tc.read, s)
		}
	}
}
