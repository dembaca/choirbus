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

// Delivery is one hint record as the stream carried it: the home and the agent its subject names,
// its body and the time the stream stamped it.
type Delivery struct {
	Home, Agent string
	Data        []byte
	At          time.Time
}

// Ask is an ask over NATS: its home, the agent that sent it and its sequence there.
type Ask struct {
	Home, Agent string
	Seq         uint64
}

// Note is what is posted: into a channel, under a root.
type Note struct {
	Channel, Root, Text string
}

// Threads finds the Mattermost thread of an ask over NATS: the root post id its copy sits under.
// ok is false while the bridge does not know the copy (yet), or when the post is no ask of that
// agent: a hint names only its own agent's asks.
type Threads interface {
	Thread(ctx context.Context, ask Ask) (root string, ok bool, err error)
}

// Marks keeps, per ask, that its note was posted (or is being posted). The bridge's answers
// bucket keeps it, which holds its keys; the seen bucket forgets them after an hour and a hint
// lives a day.
type Marks interface {
	Marked(ctx context.Context, ask Ask) (bool, error)
	SetMarked(ctx context.Context, ask Ask, on bool) error
}

// Notes posts the note.
type Notes interface {
	Post(ctx context.Context, note Note) error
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

// Handle reads one hint record. A record older than its validity is a replay after a start: the
// host renews a live hint every ten minutes, so an old one says nothing current. An error is
// tried again at the next renewal.
func (p *Poster) Handle(ctx context.Context, d Delivery) error {
	rec, err := Decode(d.Data)
	if err != nil {
		p.Log.Warn("askhint: a record that does not decode, ignored", "home", d.Home, "agent", d.Agent, "error", err)
		return nil
	}
	if p.now().Sub(d.At) > Valid*time.Second {
		return nil
	}
	if p.Console == "" {
		p.warnOnce()
		return nil
	}
	for _, h := range rec.Hints {
		if err := p.post(ctx, d, h); err != nil {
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

// post says it for one ask, once.
func (p *Poster) post(ctx context.Context, d Delivery, h Hint) error {
	seq, ok := natsSeq(d.Home, h.Ask)
	if !ok {
		return nil // an ask in Mattermost is answered in the chat: no console to sign on
	}
	ask := Ask{Home: d.Home, Agent: d.Agent, Seq: seq}
	done, err := p.Marks.Marked(ctx, ask)
	if err != nil || done {
		return err
	}
	root, known, err := p.Threads.Thread(ctx, ask)
	if err != nil || !known {
		return err // the copy is not known (yet), or no ask of this agent: nothing to answer under
	}
	return p.say(ctx, ask, Note{Root: root, Text: Text(h, p.link(h.Ask, d.Agent))})
}

// say posts the note: the marker is set before the post goes out and taken back when the post
// fails, so a transient error is tried again and a crash never makes two.
func (p *Poster) say(ctx context.Context, ask Ask, note Note) error {
	cid, err := p.ChannelID(ctx, ask.Home)
	if err != nil {
		return err
	}
	if err := p.Marks.SetMarked(ctx, ask, true); err != nil {
		return err
	}
	note.Channel = cid
	err = p.Notes.Post(ctx, note)
	if err != nil {
		if undo := p.Marks.SetMarked(ctx, ask, false); undo != nil {
			p.Log.Error("askhint: the marker could not be taken back", "home", ask.Home, "ask", ask.Seq, "error", undo)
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

var meanings = map[string]string{"+1": "Your 👍 here", "thumbsup": "Your 👍 here",
	"-1": "Your 👎 here", "thumbsdown": "Your 👎 here"}

// Text is the note: the answer counts only signed on the asking host, and the console is where to
// sign. It names the emoji's meaning without offering to count it.
func Text(h Hint, link string) string {
	what, ok := meanings[h.Emoji]
	if !ok {
		what = "Your answer here"
	}
	return fmt.Sprintf("%s was not counted: the asking host pins keys, so an approval counts only signed. "+
		"Answer with your passkey on the console: %s", what, link)
}
