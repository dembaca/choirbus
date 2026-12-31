package permission

// The findings of the review of #1502, each with its test (RT-6.13).

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// hookPoster runs before on DirectChannel, outside the handler's lock.
type hookPoster struct {
	*fakePoster
	before func()
}

func (p *hookPoster) DirectChannel(ctx context.Context, user string) (string, error) {
	if p.before != nil {
		p.before()
	}
	return p.fakePoster.DirectChannel(ctx, user)
}

// hookPub runs on before each publish on a text subject.
type hookPub struct {
	*fakePub
	on func()
}

func (p *hookPub) Publish(subject string, data []byte) error {
	if p.on != nil && strings.Contains(subject, "~"+rid+"~") {
		p.on()
	}
	return p.fakePub.Publish(subject, data)
}

func (p *hookPub) PublishMsg(m *nats.Msg) error {
	if p.on != nil && strings.Contains(m.Subject, "~"+rid+"~") {
		p.on()
	}
	return p.fakePub.PublishMsg(m)
}

// nested is a call in the vectors' names whose description is depth arrays, one in the other.
func nested(depth int) string {
	return strings.Replace(signedReq("{}", "d"), `"description":"d"`,
		`"description":`+strings.Repeat("[", depth)+strings.Repeat("]", depth), 1)
}

// Finding 1: a deeply nested body is refused in one pass, fast, by its depth: 32 levels with the
// request's own object are taken, 33 are not.
func TestRT613DeepNestingIsRefusedFast(t *testing.T) {
	r := vectorRig(t)
	start := time.Now()
	for range 4 {
		if _, err := r.do(vAgent, nested(9990)); err == nil {
			t.Fatal("9990 levels taken")
		}
	}
	if d := time.Since(start); d > 200*time.Millisecond {
		t.Fatalf("four deep bodies took %v", d)
	}
	if _, err := r.do(vAgent, nested(32)); err == nil {
		t.Fatal("33 levels taken")
	}
	r.must(t, nested(31)) // a description that is no text: terminal, the DM still out
	if o := r.h.open[key{vAgent, rid}].offer; o.dropped != "type" {
		t.Fatalf("%+v", o)
	}
}

// Finding 2: a closing note that comes while the DM is still being sent closes the prompt once it is
// out: nothing stays open, no text reaches the console, and the note is posted under the DM.
func TestRT613AClosingNoteWhileTheDMIsSentClosesIt(t *testing.T) {
	r := vectorRig(t)
	var res map[string]any
	var noteErr error
	p := &hookPoster{fakePoster: r.bridge}
	p.before = func() {
		p.before = nil
		res, noteErr = r.do(vAgent, vNote(map[string]any{"close": true, "outcome": "allowed", "text": "allowed early"}))
	}
	r.h.Bridge = p
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	if noteErr != nil || res["posted"] != false {
		t.Fatalf("%v %v", res, noteErr)
	}
	if len(r.h.open) != 0 {
		t.Fatal("the prompt stays open")
	}
	c := r.bridge.created
	if len(c) != 2 {
		t.Fatalf("%+v", c)
	}
	same(t, "the note", []string{c[1].text, c[1].root}, []string{"allowed early", c[0].id})
	r.h.Publish(context.Background())
	if n := len(r.texts(t)); n != 0 {
		t.Fatalf("%d text messages", n)
	}
}

// Finding 2, the other side: a line that does not close still waits for the DM, as before.
func TestRT613ALineWhileTheDMIsSentIsRefused(t *testing.T) {
	var noteErr error
	r2 := vectorRig(t)
	p2 := &hookPoster{fakePoster: r2.bridge}
	p2.before = func() {
		p2.before = nil
		_, noteErr = r2.do(vAgent, vNote(map[string]any{"close": false}))
	}
	r2.h.Bridge = p2
	r2.must(t, signedReq(`{"command":"ls"}`, "list"))
	if noteErr == nil || len(r2.h.open) != 1 {
		t.Fatalf("a line before the DM: %v", noteErr)
	}
}

// Finding 3: when the line for a refused signature fails, the next refused one posts it.
func TestRT613AFailedRefusedLineIsPostedNextTime(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	refused := vNote(map[string]any{"outcome": "refused"})
	r.bridge.failMake = context.DeadlineExceeded
	if _, err := r.do(vAgent, refused); err == nil {
		t.Fatal("a failed line")
	}
	r.bridge.failMake = nil
	if res := r.must(t, refused); res["posted"] != true || len(r.bridge.created) != 2 {
		t.Fatalf("%v %+v", res, r.bridge.created)
	}
}

// Finding 4: a refused signature while the text is being published, or a failed publish, makes the
// text due again at once, not ten minutes later.
func TestRT613ARefusedDuringPublishIsWrittenAtOnce(t *testing.T) {
	r := vectorRig(t)
	pub := &hookPub{fakePub: r.pub}
	r.h.Publisher = pub
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	pub.on = func() {
		pub.on = nil
		r.must(t, vNote(map[string]any{"outcome": "refused"}))
	}
	r.h.Publish(context.Background())
	r.h.Publish(context.Background())
	if got := join(t, r.texts(t), r.now.Unix()); got.Last == nil {
		t.Fatalf("refused not written: %+v", got)
	}
	r.pub.fail = true
	r.must(t, vNote(map[string]any{"outcome": "refused"}))
	r.h.Publish(context.Background())
	r.pub.fail = false
	n := len(r.texts(t))
	r.h.Publish(context.Background())
	if len(r.texts(t)) != n+1 {
		t.Fatal("not written again after a failed publish")
	}
}

// Finding 5: a closing note overwrites the text before the note goes to Mattermost, so a hanging
// Mattermost keeps no text open.
func TestRT613ClosingTakesTheTextBeforeTheNoteIsPosted(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	r.h.Publish(context.Background())
	closed := false
	r.bridge.onCreate = func() {
		r.h.mu.Lock()
		closed = len(r.h.open) == 0 && r.h.closing[key{vAgent, rid}] != nil
		r.h.mu.Unlock()
	}
	r.must(t, vNote(map[string]any{"close": true, "outcome": "denied"}))
	if !closed {
		t.Fatal("the note was posted before the prompt closed")
	}
}

// The small one: a close that replaces one not yet written keeps the larger number of parts, so every
// chunk of the earlier prompt is written over too.
func TestRT613AReplacedCloseOverwritesEveryChunk(t *testing.T) {
	r := vectorRig(t)
	long := `{"a":"` + strings.Repeat("x", 3000) + `"}`
	r.must(t, signedReq(long, "d"))
	r.h.Publish(context.Background())
	r.pub.fail = true
	r.must(t, vNote(map[string]any{"close": true}))
	r.h.Publish(context.Background())
	r.now = r.now.Add(time.Minute) // past the rate's minute
	r.must(t, signedReq(`{"command":"ls"}`, "short"))
	r.must(t, vNote(map[string]any{"close": true}))
	r.pub.fail = false
	r.h.Publish(context.Background())
	r.everyPartClosed(t, "replaced", nil)
}

// wholeNumber takes integers of at most 2^53 - 1 in size, on both sides of zero: -2^63 must not
// pass through the overflow of its negation (a review finding on #1502).
func TestRT613WholeNumberBoundsBothSides(t *testing.T) {
	for in, want := range map[string]bool{
		"0":                    true,
		"9007199254740991":     true,  // 2^53 - 1
		"-9007199254740991":    true,  // -(2^53 - 1)
		"9007199254740992":     false, // 2^53
		"-9007199254740992":    false, // -(2^53)
		"-9223372036854775808": false, // -2^63, whose negation overflows
		"9223372036854775807":  false, // 2^63 - 1
		"1.0":                  false,
		"1e3":                  false,
	} {
		if got := wholeNumber([]byte(in)); got != want {
			t.Errorf("wholeNumber(%s) = %v, want %v", in, got, want)
		}
	}
}
