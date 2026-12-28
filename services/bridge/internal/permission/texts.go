package permission

// A prompt's text for the console, and the DM's line on how to answer it (RT-6.13, ADR-022's
// amendment of 2026-12-23, points 4 and 12; the shared vectors of tests/vectors/permission-prompt.json,
// C2). Only for a request with the new keys, which a host sends only while the bridge's signal names
// piece 14 (inbound's `pieces`).
//
// Beside the prompt record, one or two messages on <prompt>.<owner token>.<agent>~<id>~<1|2>: the call
// and the description as the host sent them, before the DM's link guard and defused mentions, split at
// exactly textPart bytes. Only for a prompt that went to the agent's attested owner, as the record.
// Written with the prompt, again every RefreshEvery while it is open, valid RecordTTL; once it closes
// every part written is overwritten with `kind` `closed`, so the text is gone at once.
//
// The bridge judges no verdict and carries none: the console publishes it to the host, which checks the
// signature. What the bridge says in the DM is a pointer, never a proof.

import (
	"encoding/base64"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// textPart is how many bytes of the text one message carries.
const textPart = 2048

// textMsg is the body of one text message, in the contract's key order.
type textMsg struct {
	V        int    `json:"v"`
	Kind     string `json:"kind"`
	Parts    int    `json:"parts"`
	Salt     string `json:"salt"`
	Tool     string `json:"tool,omitempty"`
	Allow    string `json:"allow"`
	Asked    int64  `json:"asked"`
	Size     int    `json:"size"`
	CallSize int    `json:"call_size"`
	Data     string `json:"data"`
	IAT      int64  `json:"iat"`
	EXP      int64  `json:"exp"`
	Last     string `json:"last,omitempty"`
}

// closedMsg overwrites a closed prompt's text messages; outcome is left out after a closing note without one.
type closedMsg struct {
	V       int    `json:"v"`
	Kind    string `json:"kind"`
	Outcome string `json:"outcome,omitempty"`
	Closed  int64  `json:"closed"`
	IAT     int64  `json:"iat"`
	EXP     int64  `json:"exp"`
}

// closing is a closed prompt whose text messages are still to be overwritten.
type closing struct {
	owner, outcome string
	parts          int
	at             time.Time
}

// partsOf is how many messages a text of size bytes takes.
func partsOf(size int) int {
	if size > textPart {
		return 2
	}
	return 1
}

// textMsgs are the messages of one open prompt, part 1 first.
func textMsgs(p *prompt, now time.Time) [][]byte {
	data, callSize := p.offer.text()
	parts := partsOf(len(data))
	out := make([][]byte, 0, parts)
	for i := range parts {
		chunk := data[min(len(data), i*textPart):min(len(data), (i+1)*textPart)]
		m := textMsg{V: 1, Kind: "text", Parts: parts, Salt: p.offer.salt, Tool: p.offer.tool, Allow: p.offer.allow,
			Asked: p.opened.Unix(), Size: len(data), CallSize: callSize,
			Data: base64.RawURLEncoding.EncodeToString(chunk), IAT: now.Unix(), EXP: now.Add(RecordTTL).Unix(),
			Last: p.last}
		b, _ := json.Marshal(m)
		out = append(out, b)
	}
	return out
}

func closedBody(c *closing, now time.Time) []byte {
	b, _ := json.Marshal(closedMsg{V: 1, Kind: "closed", Outcome: c.outcome, Closed: c.at.Unix(),
		IAT: now.Unix(), EXP: now.Add(RecordTTL).Unix()})
	return b
}

// ownerToken is the owner's anchor as a subject token, false for one that makes none.
func ownerToken(owner string) (string, bool) {
	tok := inbound.SenderToken(owner)
	return tok, tok != "-" && tok != "" && !strings.Contains(tok, ".")
}

func (h *Handler) textSubject(tok string, k key, part int) string {
	return h.PromptsPrefix + "." + tok + "." + k.agent + "~" + k.id + "~" + strconv.Itoa(part)
}

// hasTexts says whether a prompt gets text messages: a request with the new keys, relayed to the
// agent's attested owner, with records on.
func (h *Handler) hasTexts(p *prompt) bool {
	return p.offer != nil && h.forOwner(p)
}

// forOwner says whether the console is told about a prompt: with records on, one that is out and went to
// the agent's attested owner.
func (h *Handler) forOwner(p *prompt) bool {
	return h.recordsOn() && !p.pending && p.anchor != "" && p.anchor == p.owner
}

// closeTextsLocked keeps a closed prompt's messages to be overwritten; h.mu is held.
func (h *Handler) closeTextsLocked(k key, p *prompt, outcome string) {
	if !h.hasTexts(p) {
		return
	}
	data, _ := p.offer.text()
	if h.closing == nil {
		h.closing = map[key]*closing{}
	}
	parts := partsOf(len(data))
	if c := h.closing[k]; c != nil { // an earlier prompt of this id not yet written over: every chunk of both
		parts = max(parts, c.parts)
	}
	h.closing[k] = &closing{owner: p.owner, outcome: outcome, parts: parts, at: h.now()}
}

// textsDueLocked is the closing messages, then the text and doubt messages that changed or are due again;
// h.mu is held.
func (h *Handler) textsDueLocked(now time.Time) []recordOut {
	list := h.closingsDueLocked(now)
	for k, p := range h.open {
		if o, ok := h.openTextsLocked(k, p, now); ok {
			list = append(list, o)
		}
		if o, ok := h.openDoubtLocked(k, p, now); ok {
			list = append(list, o)
		}
	}
	return list
}

// closingsDueLocked overwrites every part of each closed prompt's text; h.mu is held.
func (h *Handler) closingsDueLocked(now time.Time) []recordOut {
	var list []recordOut
	for k, c := range h.closing {
		tok, ok := ownerToken(c.owner)
		if !ok {
			delete(h.closing, k)
			continue
		}
		o := recordOut{agent: k.agent, sent: func() {
			if h.closing[k] == c {
				delete(h.closing, k)
			}
		}}
		for part := 1; part <= c.parts; part++ {
			o.msgs = append(o.msgs, outMsg{h.textSubject(tok, k, part), closedBody(c, now)})
		}
		list = append(list, o)
	}
	return list
}

// textsDue says whether an open prompt's text messages changed or are due again.
func textsDue(p *prompt, now time.Time) bool {
	return p.textsDirty || now.Sub(p.textsAt) >= RefreshEvery
}

// openTextsLocked is an open prompt's text messages when they are due; h.mu is held.
func (h *Handler) openTextsLocked(k key, p *prompt, now time.Time) (recordOut, bool) {
	if !h.hasTexts(p) || !textsDue(p, now) {
		return recordOut{}, false
	}
	tok, ok := ownerToken(p.owner)
	if !ok {
		return recordOut{}, false
	}
	// taken now: a change while they are out (a refused signature) makes them due again at once
	p.textsDirty, p.textsAt = false, now
	o := recordOut{agent: k.agent, sent: func() {}, failed: func() { p.textsDirty = true }}
	for i, b := range textMsgs(p, now) {
		o.msgs = append(o.msgs, outMsg{h.textSubject(tok, k, i+1), b})
	}
	return o, true
}

// refusedLocked takes a note's outcome refused: the messages get `last`, and it says whether the line
// under the prompt was posted already, so this note posts none; h.mu is held.
func (h *Handler) refusedLocked(p *prompt, outcome string) (again bool) {
	if outcome != "refused" {
		return false
	}
	p.last, p.textsDirty = "refused", true
	again, p.refusedNoted = p.refusedNoted, true
	return again
}

// logDropped logs, once a minute per agent, why a prompt that asked for more is taken as terminal:
// the reason alone, never the call, the description or the salt.
func (h *Handler) logDropped(k key, o *offer) {
	if o.dropped != "" {
		h.warn("dropped "+k.agent, "permission: the prompt's text is not handed on; it is answered at the terminal",
			"agent", k.agent, "id", k.id, "reason", o.dropped)
	}
}

// answerLine is the bridge's line on how to answer, after the DM's text, for a request with the new
// keys; "" for a request without them, whose text has the host's own.
func (h *Handler) answerLine(agent string, r request, toOwner bool) string {
	if r.offer == nil {
		return ""
	}
	k := key{agent, r.ID}
	h.logDropped(k, r.offer)
	l := dmLine{id: r.ID, link: h.consoleLink(k, toOwner), sizeShown: sizeShownRE.MatchString(r.Text)}
	return "\n\n" + l.howToAnswer(r.offer.allow)
}

// consoleLink is the prompt on the console's Asks page: for the owner alone, and only where the bridge
// knows the console and writes the text messages, without which there is nothing to sign.
func (h *Handler) consoleLink(k key, toOwner bool) string {
	if !toOwner || !h.linksOn() {
		return ""
	}
	return mirror.PromptLink(h.Console, k.agent, k.id)
}

func (h *Handler) linksOn() bool { return h.Console != "" && h.recordsOn() }

// sizeShownRE finds a value the host's DM shows as its size (permission.preview).
var sizeShownRE = regexp.MustCompile(`‹[^›]*\d+ (chars|items)[^›]*›`)

// dmLine is what the DM's line on how to answer says: the request id, the console's link ("" for none)
// and whether the DM shows a value as its size.
type dmLine struct {
	id, link  string
	sizeShown bool
}

// howToAnswer is the DM's line on how to answer, by allow (point 12), added after the link guard and the
// defused mentions so its own link stays whole. Only `plain` invites a yes in the DM; without a link
// `signed` is answered as `terminal`.
func (l dmLine) howToAnswer(allow string) string {
	switch {
	case allow == allowPlain:
		return l.plain()
	case allow == allowSigned && l.link != "":
		return l.signed()
	}
	return "To allow it, answer at the terminal; a yes here does not count. " + l.deny()
}

func (l dmLine) deny() string { return "To deny it: `no " + l.id + "` or 👎 here." }

func (l dmLine) signed() string {
	line := "To allow it, sign in the console: " + l.link + ", or answer at the terminal. " + l.deny()
	if l.sizeShown {
		line += " The console shows the whole call."
	}
	return line
}

// plain is today's line of a host that pins no key, where a yes in the DM counts, and the link to
// read the prompt in the console.
func (l dmLine) plain() string {
	line := "Reply `yes " + l.id + "` or `no " + l.id + "`, or 👍 / 👎 on this post. " +
		"The terminal can answer too; the first answer wins."
	if l.link != "" {
		line += "\nRead it in the console: " + l.link
	}
	return line
}
