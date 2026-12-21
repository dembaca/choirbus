package askhint

import (
	"context"
	"fmt"
	"log/slog"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// Threads finds the Mattermost thread of an ask over NATS: the root post id its copy sits under,
// ok false while the bridge does not know the copy (yet).
type Threads interface {
	Thread(ctx context.Context, home string, seq uint64) (root string, ok bool, err error)
}

// Marks keeps, per ask, that its note was posted (or is being posted). The bridge's answers
// bucket keeps it, which holds its keys; the seen bucket forgets them after an hour and a hint
// lives a day.
type Marks interface {
	Marked(ctx context.Context, home string, seq uint64) (bool, error)
	SetMarked(ctx context.Context, home string, seq uint64, on bool) error
}

// Notes posts the note into a thread.
type Notes interface {
	Note(ctx context.Context, channelID, root, text string) error
}

// Poster says, once per ask, in the ask's Mattermost thread that the answer there counts only
// signed and where to sign. With no console address it says nothing and logs the first miss.
type Poster struct {
	Log       *slog.Logger
	Console   string // CB_BRIDGE_CONSOLE_URL as its origin; "" for none
	Threads   Threads
	Marks     Marks
	Notes     Notes
	ChannelID func(ctx context.Context, home string) (string, error)
	Now       func() time.Time // nil: time.Now
	warned    bool
}

// Handle reads one hint record the stream stamped at `at`. A record older than its validity is a
// replay after a start: the host renews a live hint every ten minutes, so an old one says nothing
// current. An error is tried again at the next renewal.
func (p *Poster) Handle(ctx context.Context, home, agent string, data []byte, at time.Time) error {
	rec, err := Decode(data)
	if err != nil {
		p.Log.Warn("askhint: a record that does not decode, ignored", "home", home, "agent", agent, "error", err)
		return nil
	}
	if p.now().Sub(at) > Valid*time.Second {
		return nil
	}
	if p.Console == "" {
		p.warnOnce()
		return nil
	}
	for _, h := range rec.Hints {
		if err := p.post(ctx, home, agent, h); err != nil {
			return err
		}
	}
	return nil
}

func (p *Poster) now() time.Time {
	if p.Now != nil {
		return p.Now()
	}
	return time.Now()
}

func (p *Poster) warnOnce() {
	if !p.warned {
		p.warned = true
		p.Log.Info("askhint: no console address (CB_BRIDGE_CONSOLE_URL), so no link to the signing page is posted")
	}
}

// target is one ask's place for its note.
type target struct {
	home string
	seq  uint64
	root string
}

// post says it for one ask, once.
func (p *Poster) post(ctx context.Context, home, agent string, h Hint) error {
	seq, ok := natsSeq(home, h.Ask)
	if !ok {
		return nil // an ask in Mattermost is answered in the chat: no console to sign on
	}
	done, err := p.Marks.Marked(ctx, home, seq)
	if err != nil || done {
		return err
	}
	root, known, err := p.Threads.Thread(ctx, home, seq)
	if err != nil || !known {
		return err // the ask's copy is not known (yet): nothing to answer under
	}
	return p.say(ctx, target{home, seq, root}, Text(h.Emoji, p.link(h.Ask, agent)))
}

// say posts the note: the marker is set before the post goes out and taken back when the post
// fails, so a transient error is tried again and a crash never makes two.
func (p *Poster) say(ctx context.Context, t target, text string) error {
	cid, err := p.ChannelID(ctx, t.home)
	if err != nil {
		return err
	}
	if err := p.Marks.SetMarked(ctx, t.home, t.seq, true); err != nil {
		return err
	}
	err = p.Notes.Note(ctx, cid, t.root, text)
	if err != nil {
		if undo := p.Marks.SetMarked(ctx, t.home, t.seq, false); undo != nil {
			p.Log.Error("askhint: the marker could not be taken back", "home", t.home, "ask", t.seq, "error", undo)
		}
	}
	return err
}

// natsSeq is the sequence of an ask over NATS, n1:<home>:<n>, of this home.
func natsSeq(home, ask string) (uint64, bool) {
	rest, ok := strings.CutPrefix(ask, "n1:"+home+":")
	if !ok {
		return 0, false
	}
	n, err := strconv.ParseUint(rest, 10, 64)
	return n, err == nil
}

// link is the ask on the console's Asks page, as the page's own place names it.
func (p *Poster) link(ask, agent string) string {
	q := url.Values{"view": {"asks"}, "ask": {ask}, "agent": {agent}}
	return p.Console + "/?" + q.Encode()
}

// Text is the note: the answer counts only signed on the asking host, and the console is where to
// sign. It names the emoji's meaning without offering to count it.
func Text(emoji, link string) string {
	what := map[string]string{"+1": "Your 👍 here", "thumbsup": "Your 👍 here",
		"-1": "Your 👎 here", "thumbsdown": "Your 👎 here"}[emoji]
	if what == "" {
		what = "Your answer here"
	}
	return fmt.Sprintf("%s was not counted: the asking host pins keys, so an approval counts only signed. "+
		"Answer with your passkey on the console: %s", what, link)
}
