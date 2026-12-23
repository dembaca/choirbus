package permission

// A prompt's text for the console, and the DM's line on how to answer it (RT-6.13, ADR-022's
// amendment of 2026-12-23, points 4 and 12; the shared vectors of tests/vectors/permission-prompt.json,
// C2). Only for a request with the new keys, which a host sends only while the bridge's signal names
// piece 14; until the bridge announces it, none of this runs.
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
	return h.recordsOn() && p.offer != nil && !p.pending && p.anchor != "" && p.anchor == p.owner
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
	h.closing[k] = &closing{owner: p.owner, outcome: outcome, parts: partsOf(len(data)), at: h.now()}
}

// textsDueLocked is the closing messages, then the text messages that changed or are due again; h.mu is held.
func (h *Handler) textsDueLocked(now time.Time) []recordOut {
	var list []recordOut
	for k, c := range h.closing {
		tok, ok := ownerToken(c.owner)
		if !ok {
			delete(h.closing, k)
			continue
		}
		o := recordOut{agent: k.agent}
		for part := 1; part <= c.parts; part++ {
			o.msgs = append(o.msgs, outMsg{h.textSubject(tok, k, part), closedBody(c, now)})
		}
		o.sent = func() {
			if h.closing[k] == c {
				delete(h.closing, k)
			}
		}
		list = append(list, o)
	}
	for k, p := range h.open {
		if !h.hasTexts(p) || !(p.textsDirty || now.Sub(p.textsAt) >= RefreshEvery) {
			continue
		}
		tok, ok := ownerToken(p.owner)
		if !ok {
			continue
		}
		o := recordOut{agent: k.agent}
		for i, b := range textMsgs(p, now) {
			o.msgs = append(o.msgs, outMsg{h.textSubject(tok, k, i+1), b})
		}
		o.sent = func() { p.textsDirty, p.textsAt = false, now }
		list = append(list, o)
	}
	return list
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
func (h *Handler) logDropped(agent, id string, o *offer) {
	if o.dropped != "" {
		h.warn("dropped "+agent, "permission: the prompt's text is not handed on; it is answered at the terminal",
			"agent", agent, "id", id, "reason", o.dropped)
	}
}

// withAnswerLine is a prompt's DM with the bridge's line on how to answer, for a request with the new
// keys; a request without them keeps the host's text, which has its own.
func (h *Handler) withAnswerLine(agent string, p payload, o *offer, toOwner bool, body string) string {
	if o == nil {
		return body
	}
	h.logDropped(agent, p.ID, o)
	return body + "\n\n" + h.howToAnswer(agent, p.ID, o, toOwner, p.Text)
}

// sizeShownRE finds a value the host's DM shows as its size (permission.preview).
var sizeShownRE = regexp.MustCompile(`‹[^›]*\d+ (chars|items)[^›]*›`)

// howToAnswer is the DM's line on how to answer, by allow (point 12), added after the link guard and the
// defused mentions so its own link stays whole. Only `plain` invites a yes in the DM; a link goes only
// to the owner, and only where the bridge knows the console and writes the text messages.
func (h *Handler) howToAnswer(agent, id string, o *offer, toOwner bool, dmText string) string {
	link := ""
	if toOwner && h.Console != "" && h.recordsOn() { // without the text messages there is nothing to sign

		link = mirror.PromptLink(h.Console, agent, id)
	}
	no := "To deny it: `no " + id + "` or 👎 here."
	switch {
	case o.allow == allowPlain && link != "":
		return plainLine(id) + "\nRead it in the console: " + link
	case o.allow == allowPlain:
		return plainLine(id)
	case o.allow == allowSigned && link != "":
		line := "To allow it, sign in the console: " + link + ", or answer at the terminal. " + no
		if sizeShownRE.MatchString(dmText) {
			line += " The console shows the whole call."
		}
		return line
	}
	return "To allow it, answer at the terminal; a yes here does not count. " + no
}

// plainLine is today's line of a host that pins no key, where a yes in the DM counts.
func plainLine(id string) string {
	return "Reply `yes " + id + "` or `no " + id + "`, or 👍 / 👎 on this post. " +
		"The terminal can answer too; the first answer wins."
}
