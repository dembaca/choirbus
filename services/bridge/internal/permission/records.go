package permission

import (
	"context"
	"encoding/json"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
)

// The prompt record (RT-6.43, ADR-015's amendment "permission prompts in the console, read only"):
// for each agent the bridge publishes ONE message on <prompt>.<owner token>.<agent> that lists the
// agent's permission prompts the bridge relayed, newest first: open ones, and for RecordKeep the ones
// just answered or expired. Only the agent's owner (the attested owner, which is the prompt's
// target) ever gets a prompt on the record; a prompt DMed to a trusted human other than the owner
// stays in that DM. The login service's stream PROMPTS holds it in memory for 35 minutes, one
// message per subject; only the owner's console login has a consumer for the subject. The text is
// the DM's, cut to MaxShownText runes: what the person needs to recognise the request, never a
// file's content. The record names neither agent nor home: the console takes the agent from the
// subject's last token (which NATS ties to nobody but the bridge) and the home from the agent's
// attestation.
const (
	MaxShownText = 500
	RecordTTL    = 30 * time.Minute
	RefreshEvery = 10 * time.Minute
	RecordKeep   = 30 * time.Minute
	maxListed    = 8
	maxRecord    = 3840
)

// DefaultPromptsPrefix is the subject prefix when none is set.
const DefaultPromptsPrefix = "prompt"

type donePrompt struct {
	id, text, state string
	cut             bool
	asked, closed   time.Time
}

// agentRecord is what is kept of one agent's prompts: the owner whose subject carries them, and the
// closed ones for RecordKeep.
type agentRecord struct {
	owner     string
	done      []donePrompt
	dirty     bool
	published time.Time
}

type recPrompt struct {
	ID     string `json:"id"`
	Text   string `json:"text"`
	Cut    bool   `json:"cut,omitempty"`
	Asked  int64  `json:"asked"`
	State  string `json:"state"`
	Closed int64  `json:"closed,omitempty"`
}

type record struct {
	V       int         `json:"v"`
	Prompts []recPrompt `json:"prompts"`
	More    int         `json:"more,omitempty"`
	IAT     int64       `json:"iat"`
	EXP     int64       `json:"exp"`
}

// shown is the DM text cut to MaxShownText runes, and whether it was cut.
func shown(s string) (string, bool) {
	if utf8.RuneCountInString(s) <= MaxShownText {
		return s, false
	}
	r := []rune(s)
	return string(r[:MaxShownText]), true
}

// recordsOn says whether records are written at all.
func (h *Handler) recordsOn() bool { return h.PromptsPrefix != "" }

// touchLocked marks an agent's record for the next publish; h.mu is held. It keeps the agent's owner.
func (h *Handler) touchLocked(agent, owner string) {
	if !h.recordsOn() || owner == "" {
		return
	}
	if h.recs == nil {
		h.recs = map[string]*agentRecord{}
	}
	r := h.recs[agent]
	if r == nil {
		r = &agentRecord{owner: owner}
		h.recs[agent] = r
	}
	r.owner = owner
	r.dirty = true
}

// stateOnLeaving is "answered" for a prompt whose answer was carried, else def.
func stateOnLeaving(p *prompt, def string) string {
	if p.answered {
		return "answered"
	}
	return def
}

// archiveLocked moves a prompt that has left h.open onto its agent's closed list, and its text
// messages to be overwritten with outcome ("" for none); h.mu is held.
func (h *Handler) archiveLocked(k key, p *prompt, state, outcome string) {
	h.closeTextsLocked(k, p, outcome)
	if !h.recordsOn() || p.pending || p.anchor == "" || p.anchor != p.owner {
		return
	}
	h.touchLocked(k.agent, p.owner)
	r := h.recs[k.agent]
	r.done = append(r.done, donePrompt{id: k.id, text: p.text, cut: p.cut, state: state,
		asked: p.opened, closed: h.now()})
}

// finish forgets a prompt the agent closed and records it as answered: an answer was carried, or the
// agent saw one in its terminal. outcome is the closing note's ("" for none).
func (h *Handler) finish(k key, p *prompt, outcome string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.open[k] == p {
		delete(h.open, k)
		h.closedLocked(k, p)
		h.archiveLocked(k, p, "answered", outcome)
	}
}

// outMsg is one message to publish.
type outMsg struct {
	subject string
	data    []byte
}

// recordOut is one record, or the text messages of one prompt, due to be published; sent runs (h.mu
// held) once all of msgs are out, else a record's own bookkeeping does.
type recordOut struct {
	agent  string
	msgs   []outMsg
	empty  bool
	sent   func()
	failed func() // run (h.mu held) when it is not out; nil: nothing to undo
}

// Publish writes the records that changed, and the open ones again every RefreshEvery. A failure is
// logged (throttled) and retried at the next call.
func (h *Handler) Publish(ctx context.Context) {
	if !h.recordsOn() || h.Publisher == nil {
		return
	}
	h.mu.Lock()
	list := h.dueLocked()
	h.mu.Unlock()
	for _, o := range list {
		if ctx.Err() != nil {
			return
		}
		if err := h.publishAll(o.msgs); err != nil {
			h.warn("record "+o.agent, "permission: a prompt record was not published; retrying", "agent", o.agent, "error", err)
			h.undo(o)
			continue
		}
		h.mu.Lock()
		if o.sent != nil {
			o.sent()
		} else if r := h.recs[o.agent]; r != nil {
			r.dirty, r.published = false, h.now()
			if o.empty {
				delete(h.recs, o.agent)
			}
		}
		h.mu.Unlock()
	}
}

func (h *Handler) undo(o recordOut) {
	if o.failed != nil {
		h.mu.Lock()
		o.failed()
		h.mu.Unlock()
	}
}

func (h *Handler) publishAll(msgs []outMsg) error {
	for _, m := range msgs {
		if err := h.Publisher.Publish(m.subject, m.data); err != nil {
			return err
		}
	}
	return nil
}

// openOf is the agent's open prompts the record may show, newest first; h.mu is held.
func (h *Handler) openOf(agent string) []donePrompt {
	var out []donePrompt
	for k, p := range h.open {
		if k.agent != agent || p.pending || p.anchor == "" || p.anchor != p.owner {
			continue
		}
		out = append(out, donePrompt{id: k.id, text: p.text, cut: p.cut, state: stateOnLeaving(p, "open"), asked: p.opened})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].asked.After(out[j].asked) })
	return out
}

// encodeRecord lists the open prompts, then the closed ones newest first, as many as fit: at most
// maxListed and maxRecord bytes; the rest is counted in more.
func (h *Handler) encodeRecord(open, done []donePrompt, now time.Time) []byte {
	sort.Slice(done, func(i, j int) bool { return done[i].closed.After(done[j].closed) })
	all := append(append([]donePrompt{}, open...), done...)
	rec := record{V: 1, Prompts: []recPrompt{}, IAT: now.Unix(), EXP: now.Add(RecordTTL).Unix()}
	for _, d := range all {
		rp := recPrompt{ID: d.id, Text: d.text, Cut: d.cut, Asked: d.asked.Unix(), State: d.state}
		if !d.closed.IsZero() {
			rp.Closed = d.closed.Unix()
		}
		next := rec
		next.Prompts = append(append([]recPrompt{}, rec.Prompts...), rp)
		b, _ := json.Marshal(next)
		if len(rec.Prompts) >= maxListed || len(b) > maxRecord {
			rec.More++
			continue
		}
		rec = next
	}
	b, _ := json.Marshal(rec)
	return b
}

// shownLocked keeps what the console may show of a relayed prompt: the DM's text cut, and the
// agent's record touched only when the prompt went to the agent's attested owner; h.mu is held.
func (h *Handler) shownLocked(agent string, pr *prompt, to, text string) {
	pr.text, pr.cut = shown(text)
	if to == pr.owner {
		h.touchLocked(agent, pr.owner)
	}
}

// dueLocked expires, trims and encodes the records that are due; h.mu is held.
func (h *Handler) dueLocked() []recordOut {
	h.expireLocked()
	now := h.now()
	list := h.textsDueLocked(now)
	for agent, r := range h.recs {
		kept := r.done[:0]
		for _, d := range r.done {
			if now.Sub(d.closed) < RecordKeep {
				kept = append(kept, d)
			} else {
				r.dirty = true
			}
		}
		r.done = kept
		open := h.openOf(agent)
		if !(r.dirty || (len(open) > 0 && now.Sub(r.published) >= RefreshEvery)) {
			continue
		}
		tok := inbound.SenderToken(r.owner)
		if tok == "-" || tok == "" || strings.Contains(tok, ".") {
			delete(h.recs, agent)
			continue
		}
		list = append(list, recordOut{agent: agent, msgs: []outMsg{{h.PromptsPrefix + "." + tok + "." + agent,
			h.encodeRecord(open, r.done, now)}}, empty: len(open) == 0 && len(r.done) == 0})
	}
	return list
}
