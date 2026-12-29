package persondm

import (
	"context"
	"errors"
	"net/http"
	"strconv"
	"sync"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
)

// editedPost is a person's top-level post in a DM, edited a second after it was
// written, before the reader's next poll.
func editedPost(r *rig, user, channel, name, text string) mm.Post {
	at := r.c.Now()
	p := mm.Post{ID: id(name), UserID: user, ChannelID: channel, Message: text,
		CreateAt: at.UnixMilli(), UpdateAt: at.Add(time.Second).UnixMilli(), EditAt: at.Add(time.Second).UnixMilli()}
	r.bot.add(p)
	return p
}

// editedLines are the lines on an edited yes the agent's bot posted.
func (r *rig) editedLines() []created {
	r.bot.mu.Lock()
	defer r.bot.mu.Unlock()
	var out []created
	for _, c := range r.bot.created {
		if c.text == permission.EditedYesText {
			out = append(out, c)
		}
	}
	return out
}

// RT-6.13 step 7, RT-6.67 steps 7 and 9: a yes counts only from a post that was
// never edited, also in a person's DM. A `yes <id>` no prompt claims (one
// written before the prompt and edited, or one the bridge's permission handler
// holds no prompt for, as after its restart) is the reader's; carried on
// <bus>.hu.dm.<agent>.<anchor>, a host hands it to its permission relay by its
// form (persondm.for_relay), which takes a top-level yes for its open prompt of
// that id. The reader carries no edited yes (permission.EditedYes).
func TestRT667AYesCountsOnlyFromAPostNeverEditedAlsoInAPersonsDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.run(3 * FreshEvery)
	for _, got := range r.pub.got {
		if got.body["text"] == "yes abcde" {
			t.Fatalf("an edited yes was carried: %s %v", got.subject, got.body)
		}
	}
}

// RT-6.13 step 7, RT-6.67 steps 7 and 9: a no counts also after an edit: an edited
// `no <id>` no prompt claims is carried, and the person gets no line.
func TestRT667ANoIsCarriedAlsoAfterAnEditInAPersonsDM(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := editedPost(r, alice, dmA, "edno", "no abcde")
	r.run(3 * FreshEvery)
	if r.pub.n() != 1 || r.pub.got[0].subject != "bus.hu.dm."+agent+".alice" || r.pub.got[0].body["mm"] != p.ID ||
		r.pub.got[0].body["text"] != "no abcde" {
		t.Fatalf("published %+v", r.pub.got)
	}
	if len(r.bot.created) != 0 || r.seen.has(editedKey(p.ID, p.EditAt)) {
		t.Fatalf("lines %+v on an edited no", r.bot.created)
	}
}

// RT-6.13 step 7, RT-6.67 steps 7 and 9: after a bridge restart its permission
// handler holds no prompt, and a yes from an edited post still counts for none:
// the reader carries nothing, tells the person once and notes it as judged. An
// edited no is carried.
func TestRT667AfterARestartAnEditedYesIsNotCarriedAnEditedNoIs(t *testing.T) {
	r := newRig(t)
	r.h.Claims = &permission.Handler{Log: quiet, Now: r.c.Now} // restarted: no prompt open
	r.started(t)
	yes := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.c.add(time.Millisecond)
	no := editedPost(r, alice, dmA, "edno", "no abcde")
	r.run(3 * FreshEvery)
	if r.pub.n() != 1 || r.pub.got[0].subject != "bus.hu.dm."+agent+".alice" || r.pub.got[0].body["mm"] != no.ID ||
		r.pub.got[0].body["text"] != "no abcde" {
		t.Fatalf("published %+v", r.pub.got)
	}
	if len(r.bot.created) != 1 || len(r.editedLines()) != 1 || r.seen.m[yes.ID] != "n" {
		t.Fatalf("lines %+v, the edited yes seen as %q", r.bot.created, r.seen.m[yes.ID])
	}
}

// RT-6.13 step 7, RT-6.67 step 7: a yes written before the prompt and edited is no
// prompt's answer, so the prompt's poll posts no line on it; the reader does, once,
// where the notices go (top-level, with the notice prop, so it is never read back
// as the person's DM), and keeps the key per post and edit.
func TestRT667AnEditedYesFromBeforeThePromptGetsTheLineOnce(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.claims[p.ID] = true // Claims takes an edited yes with or without a prompt
	r.run(3 * FreshEvery)
	lines := r.editedLines()
	if r.pub.n() != 0 || len(r.bot.created) != 1 || len(lines) != 1 {
		t.Fatalf("published %+v, lines %+v", r.pub.got, r.bot.created)
	}
	if l := lines[0]; l.channel != dmA || l.root != "" || l.props["cb_dm_notice"] != true {
		t.Fatalf("the line %+v", l)
	}
	if !r.seen.has(editedKey(p.ID, p.EditAt)) || r.seen.m[p.ID] != "n" {
		t.Fatalf("seen %v", r.seen.m)
	}
}

// RT-6.67 step 7: a yes edited in a thread gets the line in that thread.
func TestRT667TheLineOnAnEditedYesInAThreadGoesThere(t *testing.T) {
	r := newRig(t)
	r.started(t)
	root := r.bot.write(dmA, alice, "a thread of mine", r.c.Now())
	r.run(2 * FreshEvery)
	at := r.c.Now()
	r.bot.add(mm.Post{ID: id("edreply"), UserID: alice, ChannelID: dmA, RootID: root.ID, Message: "y abcde",
		CreateAt: at.UnixMilli(), UpdateAt: at.Add(time.Second).UnixMilli(), EditAt: at.Add(time.Second).UnixMilli()})
	r.run(3 * FreshEvery)
	lines := r.editedLines()
	if len(lines) != 1 || lines[0].root != root.ID || lines[0].channel != dmA || r.pub.n() != 1 {
		t.Fatalf("lines %+v, published %d", lines, r.pub.n())
	}
}

// RT-6.13 step 7, RT-6.67 step 7: the line comes once per post and edit also over a
// restart: its key is in the seen bucket, so a fresh reader that judges the post
// again (here its judged note was refused) posts no second line.
func TestRT667TheLineOnAnEditedYesComesOnceAcrossARestart(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.seen.fail = true // the judged notes stay in memory: the restart judges the post again
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.run(3 * FreshEvery)
	reads := r.seen.toldReads
	r.h = r.handler() // the restart: a fresh reader and Teller, the same seen bucket
	r.run(3 * FreshEvery)
	if r.seen.toldReads == reads {
		t.Fatal("the restarted reader did not judge the post again")
	}
	if n := len(r.editedLines()); n != 1 || r.pub.n() != 0 || !r.seen.has(editedKey(p.ID, p.EditAt)) {
		t.Fatalf("%d lines, published %d", n, r.pub.n())
	}
}

// RT-6.13 step 7, RT-6.67 step 7: the prompt's poll and the reader share the line's
// key: once the poll told the person (its key in the seen bucket), a restarted
// reader posts no second line for that post and edit; another edit is a key of its
// own.
func TestRT667NoSecondLineAfterThePollsLineAndARestart(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	poll := &permission.Teller{Told: r.seen, Log: quiet} // the permission handler's, before the restart
	polled := 0
	if posted, err := poll.Tell(context.Background(), p, func(context.Context, string) error {
		polled++
		return nil
	}); !posted || err != nil {
		t.Fatalf("the poll's line: %v %v", posted, err)
	}
	r.h = r.handler() // the restart
	r.run(3 * FreshEvery)
	if n := len(r.editedLines()); n != 0 || polled != 1 || r.pub.n() != 0 || r.seen.m[p.ID] != "n" {
		t.Fatalf("%d more lines, the poll's %d, published %d", n, polled, r.pub.n())
	}
	if posted, _ := poll.Tell(context.Background(), mm.Post{ID: p.ID, EditAt: p.EditAt + 1}, func(context.Context, string) error {
		return nil
	}); !posted {
		t.Fatal("another edit of the post was taken as told")
	}
}

// RT-6.67 step 7: a line that failed is posted at the next poll, once, and its key
// is written only after it went out; a key that was not read sends no line yet.
func TestRT667TheLineOnAnEditedYesIsTriedAgain(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.createErr = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.run(FreshEvery)
	if r.bot.createTries != 1 || len(r.editedLines()) != 0 || r.seen.has(editedKey(p.ID, p.EditAt)) {
		t.Fatalf("tries %d, lines %+v, the key before the line", r.bot.createTries, r.bot.created)
	}
	r.seen.toldErr = errors.New("seen bucket down")
	r.run(RestFor + FreshEvery)
	if r.bot.createTries != 1 {
		t.Fatalf("a line went out while its key was not read: %d tries", r.bot.createTries)
	}
	r.seen.toldErr = nil
	r.run(RestFor + 3*FreshEvery)
	if n := len(r.editedLines()); n != 1 || r.pub.n() != 0 || !r.seen.has(editedKey(p.ID, p.EditAt)) {
		t.Fatalf("%d lines after the retry, published %d", n, r.pub.n())
	}
}

// RT-6.67 steps 1 and 7: an edited yes from one who may write rests as theirs
// while its line fails, so past the resting bound it is given up with the
// notice, not as a stranger's (#1784).
func TestRT667AnEditedYesWhoseLineFailsRestsAsOneWhoMayWrite(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.createErr = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.run(FreshEvery)
	if d := r.h.bots[agent].rests[dmA]; d == nil || !d.said || d.first.ID != p.ID {
		t.Fatalf("the rest %+v", d)
	}
}

// RT-6.67 steps 5 and 7: one who may not write to the agent gets `other` for an
// edited yes, as for any post, and no line.
func TestRT667AStrangersEditedYesGetsOther(t *testing.T) {
	r := newRig(t)
	r.started(t)
	editedPost(r, eve, dmE, "edyes", "yes abcde")
	r.run(3 * FreshEvery)
	if texts := r.bot.texts(); len(texts) != 1 || texts[0] != TextOther || r.pub.n() != 0 {
		t.Fatalf("notices %v, published %d", texts, r.pub.n())
	}
}

// RT-6.67 steps 1 and 7: an edited yes waiting behind a post whose judging failed
// keeps its turn, which tells the person, though Claims takes it.
func TestRT667AnEditedYesBehindARestingPostGetsTheLine(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.pub.fail = errors.New("nats down")
	first := r.bot.write(dmA, alice, "first", r.c.Now())
	r.c.add(time.Millisecond)
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.claims[p.ID] = true
	r.run(FreshEvery)
	if len(r.bot.created) != 0 || r.seen.m[p.ID] != "" {
		t.Fatalf("judged behind the resting post: lines %+v, seen %q", r.bot.created, r.seen.m[p.ID])
	}
	r.pub.mu.Lock()
	r.pub.fail = nil
	r.pub.mu.Unlock()
	r.run(RestFor + 3*FreshEvery)
	if r.carried()["first"] != 1 || len(r.editedLines()) != 1 || r.seen.m[first.ID] == "" {
		t.Fatalf("carried %v, lines %+v", r.carried(), r.bot.created)
	}
}

// RT-6.67 step 7: a carried DM names its Mattermost create_at in the header
// Cb-Written, an edited one its edit_at in Cb-Edited too, never in the body.
func TestRT667ACarriedDMCarriesItsMattermostTimesInHeaders(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := editedPost(r, alice, dmA, "edno", "no abcde")
	r.run(3 * FreshEvery)
	if r.pub.n() != 1 {
		t.Fatalf("published %+v", r.pub.got)
	}
	h := r.pub.got[0].header
	if h.Get(inbound.HeaderWritten) != strconv.FormatInt(p.CreateAt, 10) ||
		h.Get(inbound.HeaderEdited) != strconv.FormatInt(p.EditAt, 10) {
		t.Fatalf("the headers of an edited DM: %v", h)
	}
	if _, ok := r.pub.got[0].body["edit_at"]; ok {
		t.Fatalf("a time in the body: %v", r.pub.got[0].body)
	}
}

// RT-6.67 step 7: the line on an edited yes is tried NoticeTries times, as a
// notice is; then the post is left and the posts behind it are judged.
func TestRT667TheLineOnAnEditedYesIsTriedAFewTimes(t *testing.T) {
	r := newRig(t)
	r.started(t)
	r.bot.createFail = &mm.StatusError{Status: http.StatusServiceUnavailable, Err: errors.New("503")}
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	r.c.add(time.Millisecond)
	r.bot.write(dmA, alice, "after it", r.c.Now())
	for range 20 {
		r.fresh(agent) // no notice `away` beside the line
		r.run(FreshEvery)
	}
	if r.bot.createTries != NoticeTries || r.seen.m[p.ID] != "n" {
		t.Fatalf("tried %d times, seen %q", r.bot.createTries, r.seen.m[p.ID])
	}
	if r.carried()["after it"] != 1 {
		t.Fatalf("the post behind it was held back: carried %v", r.carried())
	}
}

// RT-6.13 step 7, RT-6.67 step 7: the reader waits for its request slot before it
// takes the Teller the prompts' poll shares, so the poll's line on another post
// never waits behind the reader's rate.
func TestRT667TheReadersRateHoldsNotThePollsLine(t *testing.T) {
	r := newRig(t)
	waiting, release := make(chan struct{}), make(chan struct{})
	var once sync.Once
	r.h.Sleep = func(ctx context.Context, d time.Duration) {
		if d > 0 {
			once.Do(func() { close(waiting) })
			<-release
		}
		r.c.add(d)
	}
	r.h.anchors = put(r.h.anchors, alice, cached[string]{"alice", r.c.Now()})
	r.h.pausedTill = r.c.Now().Add(time.Minute) // a 429's pause: the reader's next request waits
	p := editedPost(r, alice, dmA, "edyes", "yes abcde")
	done := make(chan error, 1)
	go func() { done <- r.h.editedYes(context.Background(), &botState{agent: agent, bot: r.bot}, dmA, p) }()
	<-waiting
	told := make(chan bool, 1)
	go func() {
		other := mm.Post{ID: id("other"), EditAt: 1}
		posted, _ := r.h.Edited.Tell(context.Background(), other, func(context.Context, string) error { return nil })
		told <- posted
	}()
	select {
	case posted := <-told:
		if !posted {
			t.Fatal("the poll's line did not go out")
		}
	case <-time.After(2 * time.Second):
		close(release)
		<-done
		t.Fatal("the poll's line waited behind the reader's rate")
	}
	close(release)
	if err := <-done; err != nil || len(r.editedLines()) != 1 {
		t.Fatalf("the reader's line: %v, lines %+v", err, r.bot.created)
	}
}

// RT-6.13 step 7, RT-6.67 step 7: a yes counts only from a post never edited, a no
// always. A yes the prompt's poll carried before the person edited it counted then:
// the reader that first reads it after the edit sends no line and carries nothing.
func TestRT667AYesThePollCarriedBeforeItsEditGetsNoLine(t *testing.T) {
	r := newRig(t)
	r.started(t)
	p := editedPost(r, alice, dmA, "edyes", "Yes abcde")
	r.claims["carried "+p.ID] = true
	r.run(3 * FreshEvery)
	if n := len(r.editedLines()); n != 0 || r.pub.n() != 0 || r.seen.m[p.ID] != "n" {
		t.Fatalf("%d lines, published %d, seen %q", n, r.pub.n(), r.seen.m[p.ID])
	}
}

// lateCarried is Claims whose Carried says false at the reader's first ask and true
// from then on: a prompt's poll marks the post as carried between the reader's check
// and its line.
type lateCarried struct {
	fakeClaims
	mu    sync.Mutex
	asked int
}

func (l *lateCarried) Carried(string, mm.Post) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.asked++
	return l.asked > 1
}

// RT-6.13 step 7, RT-6.67 step 7: a yes counts only from a post never edited, a no
// always. A yes the prompt's poll starts to carry, as it read it before the edit,
// after the reader first asked Carried counted then: the reader asks again under the
// Teller's lock right before its line, sends none and carries nothing
// (permission.TestRT613AYesThePollIsCarryingGetsNoLineOnItsEdit for the poll's side).
func TestRT667AYesThePollStartsToCarryBeforeTheLineGetsNoLine(t *testing.T) {
	r := newRig(t)
	claims := &lateCarried{fakeClaims: r.claims}
	r.h.Claims = claims
	r.started(t)
	p := editedPost(r, alice, dmA, "edyes", "Yes abcde")
	r.run(3 * FreshEvery)
	if n := len(r.editedLines()); n != 0 || r.pub.n() != 0 || r.seen.m[p.ID] != "n" || claims.asked < 2 {
		t.Fatalf("%d lines, published %d, seen %q, Carried asked %d times", n, r.pub.n(), r.seen.m[p.ID], claims.asked)
	}
}
