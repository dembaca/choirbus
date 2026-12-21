package askhint

import (
	"context"
	"fmt"
	"log/slog"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// Mark is the token of the bridge's own marker among an ask's answers (mirror.Answers): one
// entry per ask, kept in the bridge's bucket, which keeps its keys (the seen-bucket forgets
// them after an hour, a hint lives a day). It is no person's answer.
const Mark = "askhint"

// Poster says, once per ask, in the ask's Mattermost thread that the answer there counts only
// signed and where to sign. With no console address it says nothing and logs the first miss.
type Poster struct {
	Log     *slog.Logger
	Console string // CB_BRIDGE_CONSOLE_URL as its origin; "" for none
	Store   interface {
		Post(ctx context.Context, home string, seq uint64) (mirror.Post, bool, error)
	}
	Answers interface {
		Answer(ctx context.Context, home string, ask uint64, token string) (mirror.Answer, bool, error)
		SetAnswer(ctx context.Context, home string, ask uint64, token string, a mirror.Answer) error
	}
	Sink      mirror.Sink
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
	now := time.Now
	if p.Now != nil {
		now = p.Now
	}
	if now().Sub(at) > Valid*time.Second {
		return nil
	}
	if p.Console == "" {
		if !p.warned {
			p.warned = true
			p.Log.Info("askhint: no console address (CB_BRIDGE_CONSOLE_URL), so no link to the signing page is posted")
		}
		return nil
	}
	for _, h := range rec.Hints {
		if err := p.post(ctx, home, agent, h); err != nil {
			return err
		}
	}
	return nil
}

// post says it for one ask, once: the marker is set before the post goes out and taken back when
// the post fails, so a transient error is tried again and a crash never makes two.
func (p *Poster) post(ctx context.Context, home, agent string, h Hint) error {
	seq, ok := natsSeq(home, h.Ask)
	if !ok {
		return nil // an ask in Mattermost is answered in the chat: no console to sign on
	}
	last, _, err := p.Answers.Answer(ctx, home, seq, Mark)
	if err != nil || last.Noted {
		return err
	}
	post, ok, err := p.Store.Post(ctx, home, seq)
	if err != nil || !ok || post.ID == "" || post.Reaction {
		return err // the ask's copy is not known (yet): nothing to answer under
	}
	root := post.RootID
	if root == "" {
		root = post.ID
	}
	cid, err := p.ChannelID(ctx, home)
	if err != nil {
		return err
	}
	if err := p.Answers.SetAnswer(ctx, home, seq, Mark, mirror.Answer{Post: post.ID, Noted: true}); err != nil {
		return err
	}
	if _, err := p.Sink.Create(ctx, cid, Text(h.Emoji, p.link(h.Ask, agent)), root, nil); err != nil {
		if clear := p.Answers.SetAnswer(ctx, home, seq, Mark, mirror.Answer{Post: post.ID}); clear != nil {
			p.Log.Error("askhint: the marker could not be taken back", "home", home, "ask", h.Ask, "error", clear)
		}
		return err
	}
	return nil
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
	what := "Your answer here"
	switch emoji {
	case "+1", "thumbsup":
		what = "Your 👍 here"
	case "-1", "thumbsdown":
		what = "Your 👎 here"
	}
	return fmt.Sprintf("%s was not counted: the asking host pins keys, so an approval counts only signed. "+
		"Answer with your passkey on the console: %s", what, link)
}
