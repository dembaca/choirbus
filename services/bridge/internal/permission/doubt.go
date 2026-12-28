package permission

// That an open prompt may already be answered at the terminal (RT-6.13 step 5, #1696): a hint from the
// host for the console's card, which closes nothing (the shared vectors of
// tests/vectors/permission-prompt.json, "doubts"). The request is {"op":"doubt","channel","id"}; the
// message goes on <prompt>.<owner token>.<agent>~<id>~doubt, only for a prompt that went to the agent's
// attested owner, again every RefreshEvery while it is open, valid RecordTTL, and no more once it closes.
// It is never taken back.

import (
	"encoding/json"
	"errors"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// doubtMsg is the body of the doubt message, in the contract's key order.
type doubtMsg struct {
	V     int    `json:"v"`
	Kind  string `json:"kind"`
	Asked int64  `json:"asked"`
	IAT   int64  `json:"iat"`
	EXP   int64  `json:"exp"`
}

// doubt marks an open prompt of this agent, also one whose DM is still being sent. No line in the DM,
// and the prompt stays as open as it was.
func (h *Handler) doubt(agent string, r request) ([]requests.Reply, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.expireLocked()
	pr := h.open[key{agent, r.ID}]
	if pr == nil || pr.home != r.Channel {
		return nil, errors.New("no open prompt")
	}
	if !pr.doubt {
		pr.doubt, pr.doubtDirty = true, true
	}
	return result(struct {
		V int `json:"v"`
	}{1})
}

// openDoubtLocked is an open prompt's doubt message when it is due; h.mu is held.
func (h *Handler) openDoubtLocked(k key, p *prompt, now time.Time) (recordOut, bool) {
	if !p.doubt || p.answered || !h.forOwner(p) || (!p.doubtDirty && now.Sub(p.doubtAt) < RefreshEvery) {
		return recordOut{}, false
	}
	tok, ok := ownerToken(p.owner)
	if !ok {
		return recordOut{}, false
	}
	p.doubtDirty, p.doubtAt = false, now
	b, _ := json.Marshal(doubtMsg{V: 1, Kind: "doubt", Asked: p.opened.Unix(), IAT: now.Unix(),
		EXP: now.Add(RecordTTL).Unix()})
	subject := h.PromptsPrefix + "." + tok + "." + k.agent + "~" + k.id + "~doubt"
	return recordOut{agent: k.agent, msgs: []outMsg{{subject, b}}, sent: func() {},
		failed: func() { p.doubtDirty = true }}, true
}
