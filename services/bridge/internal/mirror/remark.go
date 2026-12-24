package mirror

// A person's free text from the operator console in an open ask's thread
// (#770, ADR-031 point 6, RT-6.11 step 13): the console publishes it on
// <bus>.remark.<home>.<anchor token> under the person's own credential. The
// bridge copies each into the ask's Mattermost thread with its own bot, so the
// thread is complete for the people there and a person sees every text sent in
// their name (RISK-12). The copy approves nothing and claims no delivery: a
// text the hosts drop is copied too. The name is the account's the subject's
// anchor is bound to, never the body's, and the text is defused: a line quote,
// no mention, no sender mark, links checked, no image.
//
// ConsoleRemark runs on the home's reader goroutine alone, as ConsoleAnswer.

import (
	"context"
	"encoding/json"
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
	// remarkNameMax bounds the body's `name` in characters (never shown).
	remarkNameMax = 64
	// remarkFold starts the key of a person's list of texts not copied in
	// fold.<home>, beside their list of answers; no anchor token holds a ':'.
	remarkFold = "remark:"
)

// ConsoleRemark is what the copy takes from a remark's body.
type ConsoleRemark struct {
	Ask  uint64 // the ask's stream sequence: n1:<home>:<ask>
	Text string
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
	switch {
	case len(data) > MaxRemark:
		return ConsoleRemark{}, "remark too big"
	case !utf8.Valid(data):
		return ConsoleRemark{}, "body is not UTF-8"
	}
	fields, reason := objectFields(data, remarkKeys, "")
	if reason != "" {
		return ConsoleRemark{}, reason
	}
	if string(fields["v"]) != "1" {
		return ConsoleRemark{}, "unknown version"
	}
	if kind, ok := jsonString(fields["kind"]); !ok || kind != "remark" {
		return ConsoleRemark{}, "unknown kind"
	}
	ask, err := strconv.ParseUint(string(fields["ask"]), 10, 64)
	if !askSeqRE.Match(fields["ask"]) || err != nil {
		return ConsoleRemark{}, "ask is not a sequence"
	}
	if name, ok := jsonString(fields["name"]); !ok || !remarkName(name) {
		return ConsoleRemark{}, "name is not one line of display text"
	}
	text, ok := jsonString(fields["text"])
	if !ok || !remarkText(text) {
		return ConsoleRemark{}, "text is not a remark's text"
	}
	return ConsoleRemark{Ask: ask, Text: text}, ""
}

// jsonString is the string a raw JSON value holds; false for any other value
// and for one with a lone surrogate, which Go would replace and the MCP server
// refuses.
func jsonString(raw json.RawMessage) (string, bool) {
	var s string
	if len(raw) == 0 || raw[0] != '"' || json.Unmarshal(raw, &s) != nil || loneSurrogate(raw) {
		return "", false
	}
	return s, true
}

// loneSurrogate says a JSON string's escapes hold half a surrogate pair.
func loneSurrogate(raw []byte) bool {
	unit := func(i int) rune {
		if i+6 > len(raw) || raw[i] != '\\' || raw[i+1] != 'u' {
			return 0
		}
		n, err := strconv.ParseUint(string(raw[i+2:i+6]), 16, 16)
		if err != nil {
			return 0
		}
		return rune(n)
	}
	for i := 0; i < len(raw); i++ {
		if raw[i] != '\\' {
			continue
		}
		switch r := unit(i); {
		case r >= 0xd800 && r <= 0xdbff:
			if low := unit(i + 6); low < 0xdc00 || low > 0xdfff {
				return true
			}
			i += 11
		case r >= 0xdc00 && r <= 0xdfff:
			return true
		default:
			i++ // the escaped character, a backslash too
		}
	}
	return false
}

// hiddenRune is a control, direction or zero-width character, as the MCP
// server's card texts refuse them (natsbus._CARD_CONTROL).
func hiddenRune(r rune) bool {
	switch {
	case r < 0x20, r >= 0x7f && r <= 0x9f, r == 0xad, r == 0x61c, r == 0x180e, r == 0xfeff:
		return true
	case r >= 0x200b && r <= 0x200f, r >= 0x2028 && r <= 0x202e, r >= 0x2060 && r <= 0x2069:
		return true
	}
	return r >= 0xfff9 && r <= 0xfffb || r >= 0xe0000 && r <= 0xe007f
}

func remarkName(s string) bool {
	return s != "" && utf8.RuneCountInString(s) <= remarkNameMax && strings.IndexFunc(s, hiddenRune) < 0
}

// remarkText: 1 to MaxRemarkText bytes, not of white space alone, no hidden
// character but the line break.
func remarkText(s string) bool {
	return len(s) <= MaxRemarkText && strings.TrimSpace(s) != "" &&
		strings.IndexFunc(s, func(r rune) bool { return r != '\n' && hiddenRune(r) }) < 0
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
		return m.save(ctx, seq, Post{})
	}
	who, err := m.answerer(ctx, seq, presence.OwnerAnchor(token))
	if err != nil {
		return err
	}
	post, thread, err := m.askThread(ctx, r.Ask)
	if err != nil {
		return err
	}
	last, _, err := m.Answers.Remark(ctx, m.Home, r.Ask, token)
	if err != nil {
		return err
	}
	now := RemarkMark{Post: post, Noted: last.Noted && last.Post == post}
	posted, err := m.copiedBefore(ctx, channelID, seq, last, at)
	if err != nil {
		return err
	}
	if posted {
		now.Noted = true
	} else {
		// by the stream's time: a backlog after an outage is copied in full
		ok, _, end := m.remarkLimit.take(token, at, RemarkCopiesPerMinute)
		if !ok {
			if err := m.foldRemark(ctx, token, seq, r, end.Sub(at)); err != nil {
				return err
			}
			return m.save(ctx, seq, Post{})
		}
		if err := m.copyRemark(ctx, channelID, token, seq, r, now, who, thread, at); err != nil {
			m.remarkLimit.giveBack(token)
			return err
		}
		now.Noted = true
	}
	if err := m.Answers.SetRemark(ctx, m.Home, r.Ask, token, now); err != nil {
		return err
	}
	return m.save(ctx, seq, Post{}) // no way back from the copy's post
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
	seq uint64, last RemarkMark, at time.Time) (bool, error) {
	if last.Pending != seq || m.Notes == nil {
		return false, nil
	}
	cid, err := channelID(ctx)
	if err != nil {
		return false, err
	}
	posted, err := m.Notes.PropPosted(ctx, cid, m.Prefix+"nats_id", m.natsID(seq), at.Add(-noteSkew).UnixMilli())
	if posted {
		m.Log.Info("bridge: the console text was copied before a restart", "home", m.Home, "seq", seq)
	}
	return posted, err
}

// copyRemark marks the copy pending and posts it: the person is mentioned live
// with their first copy on this ask, defused after it.
func (m *Mirror) copyRemark(ctx context.Context, channelID func(context.Context) (string, error),
	token string, seq uint64, r ConsoleRemark, mark RemarkMark, who, thread string, at time.Time) error {
	if mark.Noted {
		who = DefuseMentions(who)
	}
	mark.Pending = seq
	if err := m.Answers.SetRemark(ctx, m.Home, r.Ask, token, mark); err != nil {
		return err
	}
	return m.answerNote(ctx, channelID, seq, ConsoleAnswer{Ask: r.Ask}, RemarkCopy(who, r.Text, at), thread)
}

// foldRemark lists a text beyond the person's copies of its minute, due when
// what is left of that minute has passed: during a backlog the note so waits
// until the rest of the minute is read.
func (m *Mirror) foldRemark(ctx context.Context, token string, seq uint64, r ConsoleRemark,
	left time.Duration) error {
	m.Log.Info("bridge: a console text not copied: the person's copies of its minute are out",
		"home", m.Home, "seq", seq, "ask", r.Ask)
	return m.fold(ctx, remarkFold+token, seq, ConsoleAnswer{Ask: r.Ask}, m.now().Add(left))
}

// RemarkCopy is the copy's text: who wrote, the stream's time in UTC, and the
// text defused, every line quoted, so none of it reads as a line of the
// bridge's. A copy the link guard made longer than MaxPost is cut; its code
// then goes plain first, so the cut opens nothing that was code.
func RemarkCopy(who, text string, at time.Time) string {
	body := plainCode(text)
	body = noImages(unmark(linkguard.Guard(body)))
	body = strings.ReplaceAll(DefuseMentions(body), "\n", "\n> ")
	line := who + " wrote in the console at " + at.UTC().Format("2006-01-02 15:04:05") + " UTC:\n> " + body
	return cutCopy(line)
}

// copyMax leaves room for the id a copy of an unknown ask starts with.
const copyMax = MaxPost - 100

func cutCopy(line string) string {
	if utf8.RuneCountInString(line) <= copyMax {
		return line
	}
	line = DefuseMentions(strings.ReplaceAll(line, "`", "｀"))
	runes := []rune(line)
	return string(runes[:min(copyMax, len(runes))]) + " …"
}

// plainCode makes the text's code one that the link guard and Mattermost read
// alike: a backtick that opens no code (a run Mattermost shows as text, an
// escaped one) or stands inside code becomes "｀" (a symbol, no letter, so an @
// after it is still defused), and a code span is opened
// and closed by one backtick. A run the guard took for code and Mattermost
// does not would hide a link from the guard.
func plainCode(text string) string {
	var b strings.Builder
	for i := 0; i < len(text); {
		if text[i] != '`' {
			b.WriteByte(text[i])
			i++
			continue
		}
		n := len(text[i:]) - len(strings.TrimLeft(text[i:], "`"))
		end := codeEnd(text, i)
		if end == i || i > 0 && text[i-1] == '\\' {
			b.WriteString(strings.Repeat("｀", n))
			i += n
			continue
		}
		b.WriteString(plainSegment(text[i:end], n, n >= 3 && lineStart(text, i) &&
			!strings.Contains(restOfLine(text[i+n:]), "`")))
		i = end
	}
	return b.String()
}

// plainSegment is one code segment with its opening run of n backticks: a
// fence keeps its runs, cut to n, a span gets single ones.
func plainSegment(code string, n int, fence bool) string {
	inner, run := code[n:], "`"
	closed := true
	if fence {
		run = code[:n]
		trimmed := strings.TrimRight(inner, " \t")
		closed = strings.HasSuffix(trimmed, run)
		if closed {
			inner = strings.TrimRight(trimmed, "`")
		}
	} else {
		inner = inner[:len(inner)-n]
	}
	out := run + strings.ReplaceAll(inner, "`", "｀")
	if closed {
		out += run
	}
	return out
}

// noImages shows an image as its source text: its bracket escaped, outside
// code, so Mattermost renders none.
func noImages(text string) string {
	var b strings.Builder
	for i := 0; i < len(text); {
		if n := codeEnd(text, i); n > i {
			b.WriteString(text[i:n])
			i = n
			continue
		}
		if strings.HasPrefix(text[i:], "![") {
			b.WriteString(`!\[`)
			i += 2
			continue
		}
		b.WriteByte(text[i])
		i++
	}
	return b.String()
}
