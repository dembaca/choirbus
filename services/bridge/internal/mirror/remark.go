package mirror

// A person's free text from the operator console in an open ask's thread
// (#770, ADR-031 point 6, RT-6.11 step 14): the console publishes it on
// <bus>.note.<home>.<anchor token> under the person's own credential. The
// bridge copies each into the ask's Mattermost thread with its own bot, so the
// thread is complete for the people there and a person sees every text sent in
// their name (RISK-12). The copy approves nothing and claims no delivery: a
// text the hosts drop is copied too. The name is the account's the subject's
// anchor is bound to, never the body's (the answer card's exception:
// remarkAsked), and the text is defused: a line quote,
// no mention, no sender mark, links checked, no image.
//
// ConsoleRemark runs on the home's reader goroutine alone, as ConsoleAnswer.

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
)

const (
	// MaxRemark is a remark's largest body, the person's payload limit (the
	// login service's MaxPersonPayload, the MCP server's REMARK_MAX).
	MaxRemark = 8 * 1024
	// MaxRemarkText is its text's largest size in bytes of UTF-8 (the MCP
	// server's REMARK_TEXT_MAX).
	MaxRemarkText = 3000
	// RemarkCopiesPerMinute bounds the copies per person and home within a
	// minute of the stream's time, apart from the answers' notes: texts beyond
	// it are not copied, one note names their asks.
	RemarkCopiesPerMinute = 10
	// remarkNameMax bounds the body's `name` in characters.
	remarkNameMax = 64
	// remarkFold starts the key of a person's list of texts not copied in
	// fold.<home>, beside their list of answers; no anchor token holds a ':'.
	remarkFold = "remark:"
)

// ConsoleRemark is what the copy takes from a remark's body.
type ConsoleRemark struct {
	Ask  uint64 // the ask's stream sequence: n1:<home>:<ask>
	Text string
	Name string // the body's display name, unchecked: only for the answer card (remarkAsked)
}

// RemarkMark is what the bridge keeps of one person's copies on one ask: Post
// is the ask's Mattermost post when it was known, Pending the remark's stream
// sequence while its copy is being posted, Noted that a copy named the person
// live for this ask already.
type RemarkMark struct {
	Post    string `json:"post"`
	Pending uint64 `json:"pending,omitempty"`
	Noted   bool   `json:"noted,omitempty"`
}

var remarkKeys = map[string]bool{"v": true, "kind": true, "ask": true, "text": true, "name": true}

// DecodeRemark reads a remark's body as strictly as the MCP server's decoder
// (natsbus.decode_console_remark; the shared cases in
// tests/vectors/console-remark.json): at most MaxRemark bytes of UTF-8, format
// v1, exactly its five keys, none twice. The reason is fixed text, never the
// body's.
func DecodeRemark(data []byte) (ConsoleRemark, string) {
	fields, reason := remarkFields(data)
	if reason != "" {
		return ConsoleRemark{}, reason
	}
	ask, ok := remarkAsk(fields["ask"])
	if !ok {
		return ConsoleRemark{}, "ask is not a sequence"
	}
	name, ok := jsonString(fields["name"])
	if !ok || !remarkName(name) {
		return ConsoleRemark{}, "name is not one line of display text"
	}
	text, ok := jsonString(fields["text"])
	if !ok || !remarkText(text) {
		return ConsoleRemark{}, "text is not a remark's text"
	}
	return ConsoleRemark{Ask: ask, Text: text, Name: name}, ""
}

// remarkFields is the keys of a body of the remark's size, encoding, version
// and kind.
func remarkFields(data []byte) (map[string]json.RawMessage, string) {
	switch {
	case len(data) > MaxRemark:
		return nil, "remark too big"
	case !utf8.Valid(data):
		return nil, "body is not UTF-8"
	}
	fields, reason := objectFields(data, remarkKeys, remarkKeys)
	if reason != "" {
		return nil, reason
	}
	if string(fields["v"]) != "1" {
		return nil, "unknown version"
	}
	if kind, ok := jsonString(fields["kind"]); !ok || kind != "remark" {
		return nil, "unknown kind"
	}
	return fields, ""
}

func remarkAsk(raw json.RawMessage) (uint64, bool) {
	ask, err := strconv.ParseUint(string(raw), 10, 64)
	return ask, err == nil && askSeqRE.Match(raw)
}

// jsonString is the string a raw JSON value holds; false for any other value
// and for one with a lone surrogate, which Go would replace and the MCP server
// refuses.
func jsonString(raw json.RawMessage) (string, bool) {
	var s string
	if !bytes.HasPrefix(raw, []byte(`"`)) || loneSurrogate(raw) {
		return "", false
	}
	err := json.Unmarshal(raw, &s)
	return s, err == nil
}

var (
	surrogatePairRE = regexp.MustCompile(`\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}`)
	surrogateRE     = regexp.MustCompile(`\\u[dD][89a-fA-F][0-9a-fA-F]{2}`)
	// hiddenRE is a control, direction or zero-width character, as the MCP
	// server's card texts refuse them (natsbus._CARD_CONTROL).
	hiddenRE = regexp.MustCompile(`[\x00-\x1f\x7f-\x{9f}\x{ad}\x{61c}\x{180e}\x{200b}-\x{200f}\x{2028}-\x{202e}` +
		`\x{2060}-\x{2069}\x{feff}\x{fff9}-\x{fffb}\x{e0000}-\x{e007f}]`)
)

// loneSurrogate says a JSON string's escapes hold half a surrogate pair: one
// left once the escaped backslashes and the whole pairs are taken out.
func loneSurrogate(raw []byte) bool {
	rest := bytes.ReplaceAll(raw, []byte(`\\`), []byte(" "))
	return surrogateRE.Match(surrogatePairRE.ReplaceAll(rest, []byte(" ")))
}

func remarkName(s string) bool {
	return s != "" && utf8.RuneCountInString(s) <= remarkNameMax && !hiddenRE.MatchString(s)
}

// remarkText: 1 to MaxRemarkText bytes, not of white space alone, no hidden
// character but the line break.
func remarkText(s string) bool {
	return len(s) <= MaxRemarkText && strings.TrimSpace(s) != "" &&
		!hiddenRE.MatchString(strings.ReplaceAll(s, "\n", ""))
}

// ConsoleRemark copies the remark data of the stream sequence seq, published at
// `at` by the anchor token, into the ask's thread (ADR-031 point 6). A body no
// host takes is copied nowhere, logged once a minute per reason; beyond
// RemarkCopiesPerMinute of the stream's time a person's texts are listed by
// their asks. An error is tried again by the reader.
func (m *Mirror) ConsoleRemark(ctx context.Context, channelID func(context.Context) (string, error),
	token string, seq uint64, at time.Time, data []byte) error {
	if seen, done, err := m.Store.Post(ctx, m.Home, seq); err != nil {
		return err
	} else if done {
		return m.save(ctx, seq, seen)
	}
	r, reason := m.remarkOf(token, data)
	if reason != "" {
		m.remarkDrops.warn(m, reason)
	} else if err := m.takeRemark(ctx, channelID, remarkIn{ConsoleRemark: r, token: token, seq: seq, at: at}); err != nil {
		return err
	}
	return m.save(ctx, seq, Post{}) // no way back from the copy's post
}

// remarkIn is one remark being taken: its body, the subject's anchor token and
// its place and time in the stream.
type remarkIn struct {
	ConsoleRemark
	token string
	seq   uint64
	at    time.Time
}

// remarkCopying is where and how a remark's copy is posted.
type remarkCopying struct {
	who, thread string
	last, mark  RemarkMark
}

// noAsk says the entry is a post's that is surely no ask: neither an asker nor, from before
// 0.131.0, answers. Without an entry or a post nobody knows.
func noAsk(p Post, ok bool) bool {
	return ok && p.ID != "" && (p.Reaction || p.Asker == "" && len(p.Answers) == 0)
}

// takeRemark copies or lists one remark and keeps the person's mark of the ask. One that names
// a post that is no ask goes nowhere.
func (m *Mirror) takeRemark(ctx context.Context, channelID func(context.Context) (string, error),
	in remarkIn) error {
	ask, ok, err := m.Store.Post(ctx, m.Home, in.Ask)
	if err != nil {
		return err
	}
	if noAsk(ask, ok) {
		m.remarkDrops.warn(m, "names no ask")
		return nil
	}
	c, err := m.remarkPlace(ctx, in, ask)
	if err != nil {
		return err
	}
	// before the copy: the host may have told the agent, also where no copy is posted
	m.remarkAsked(c.thread, c.who, in)
	posted, err := m.copiedBefore(ctx, channelID, in, c.last)
	if err != nil {
		return err
	}
	if !posted {
		// by the stream's time: a backlog after an outage is copied in full
		ok, _, end := m.remarkLimit.take(in.token, in.at, RemarkCopiesPerMinute)
		if !ok {
			return m.foldRemark(ctx, in, end)
		}
		if err := m.copyRemark(ctx, channelID, in, c); err != nil {
			m.remarkLimit.giveBack(in.token)
			return err
		}
	}
	c.mark.Noted = true
	return m.Answers.SetRemark(ctx, m.Home, in.Ask, in.token, c.mark)
}

// remarkPlace looks up what the copy needs beside the ask's entry (its thread): the
// person's name and their mark of the ask.
func (m *Mirror) remarkPlace(ctx context.Context, in remarkIn, ask Post) (remarkCopying, error) {
	who, err := m.answerer(ctx, in.seq, presence.OwnerAnchor(in.token))
	if err != nil {
		return remarkCopying{}, err
	}
	last, _, err := m.Answers.Remark(ctx, m.Home, in.Ask, in.token)
	mark := RemarkMark{Post: ask.ID, Noted: last.Noted && last.Post == ask.ID}
	return remarkCopying{who: who, thread: cmp.Or(ask.RootID, ask.ID), last: last, mark: mark}, err
}

// remarkOf decodes a remark of the anchor token; the reason is why it is not
// copied.
func (m *Mirror) remarkOf(token string, data []byte) (ConsoleRemark, string) {
	r, reason := DecodeRemark(data)
	if reason == "" {
		reason = m.personReason(token)
	}
	return r, reason
}

// copiedBefore says a copy of this very message was being posted (a crash
// after it, or a failed post) and Mattermost holds it.
func (m *Mirror) copiedBefore(ctx context.Context, channelID func(context.Context) (string, error),
	in remarkIn, last RemarkMark) (bool, error) {
	if last.Pending != in.seq || m.Notes == nil {
		return false, nil
	}
	cid, err := channelID(ctx)
	if err != nil {
		return false, err
	}
	posted, err := m.Notes.PropPosted(ctx, cid, m.Prefix+"nats_id", m.natsID(in.seq), in.at.Add(-noteSkew).UnixMilli())
	if posted {
		m.Log.Info("bridge: the console text was copied before a restart", "home", m.Home, "seq", in.seq)
	}
	return posted, err
}

// copyRemark marks the copy pending and posts it: the person is mentioned live
// with their first copy on this ask, defused after it.
func (m *Mirror) copyRemark(ctx context.Context, channelID func(context.Context) (string, error),
	in remarkIn, c remarkCopying) error {
	who := c.who
	if c.mark.Noted {
		who = DefuseMentions(who)
	}
	pending := c.mark
	pending.Pending = in.seq
	if err := m.Answers.SetRemark(ctx, m.Home, in.Ask, in.token, pending); err != nil {
		return err
	}
	return m.answerNote(ctx, channelID, in.seq, ConsoleAnswer{Ask: in.Ask}, RemarkCopy(who, in.Text, in.at), c.thread)
}

// foldRemark lists a text beyond the person's copies of its minute, which ends
// at `end` of the stream's time, due when what is left of it has passed: during
// a backlog the note so waits until the rest of the minute is read.
func (m *Mirror) foldRemark(ctx context.Context, in remarkIn, end time.Time) error {
	m.Log.Info("bridge: a console text not copied: the person's copies of its minute are out",
		"home", m.Home, "seq", in.seq, "ask", in.Ask)
	return m.fold(ctx, remarkFold+in.token, in.seq, ConsoleAnswer{Ask: in.Ask}, m.now().Add(end.Sub(in.at)))
}

// RemarkCopy is the copy's text: who wrote, the stream's time in UTC, and the
// text defused, every line quoted, so none of it reads as a line of the
// bridge's. A copy the link guard made longer than MaxPost is cut; it holds no
// code and no markup the cut could open.
func RemarkCopy(who, text string, at time.Time) string {
	body := unmark(linkguard.Guard(plainText(text)))
	body = defuseAll(strings.ReplaceAll(body, "![", `!\[`))
	body = strings.ReplaceAll(body, "\n", "\n> ")
	return cutCopy(who + " wrote in the console at " + at.UTC().Format("2006-01-02 15:04:05") + " UTC:\n> " + body)
}

// entityRE is what Mattermost reads as a character reference, `&#64;` an @.
var entityRE = regexp.MustCompile(`&(#[0-9]+;|#[xX][0-9a-fA-F]+;|[a-zA-Z][a-zA-Z0-9]*;)`)

// tildeFenceRE is a run of tildes that could open a code block.
var tildeFenceRE = regexp.MustCompile(`~{3,}`)

// plainText takes from the text what the link guard and Mattermost could read
// differently, before the guard reads it: every backtick is shown as "｀" and a
// run of three or more tildes gets a zero-width space between them, so nothing
// is code and nothing is left out for being code (RT-6.11 step 13); no line
// defines a reference link (a zero-width space in `]:`), which Mattermost also
// takes from quotes and lists and not from code; and no character reference is
// decoded.
func plainText(text string) string {
	text = strings.ReplaceAll(text, "`", "｀")
	text = tildeFenceRE.ReplaceAllStringFunc(text, func(run string) string {
		return strings.TrimSuffix(strings.ReplaceAll(run, "~", "~\u200b"), "\u200b")
	})
	text = strings.ReplaceAll(text, "]:", "]\u200b:")
	return entityRE.ReplaceAllString(text, "＆$1")
}

// copyMax leaves room for the id a copy of an unknown ask starts with.
const copyMax = MaxPost - 100

func cutCopy(line string) string {
	if utf8.RuneCountInString(line) <= copyMax {
		return line
	}
	return string([]rune(line)[:copyMax]) + " …"
}
