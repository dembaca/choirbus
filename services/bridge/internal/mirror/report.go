package mirror

import (
	"encoding/json"
	"net/http"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

// Refusal codes a report carries in `why`: a fixed short list, the host builds its
// text from it (mcp: refusals.REASONS) and says a general sentence for one it does
// not know. Never Mattermost's own words or an address.
const (
	CodeRefused           = "refused"           // Mattermost's 400
	CodeNotFound          = "not_found"         // 404
	CodeTooLarge          = "too_large"         // 413
	CodeTargetUnreadable  = "target_unreadable" // also another channel's and a deleted one (#1435)
	CodeTargetNotOrdinary = "target_not_ordinary"
	CodeTargetWebhook     = "target_webhook"
	CodeTargetBot         = "target_bot"
)

// Reports tells an agent that its post was not written to Mattermost
// for good (RT-6.47 step 13, #1354): on <bus>.relay.dm.<agent>.<the bridge bot's id>,
// which only the bridge publishes.
type Reports struct {
	Publisher interface {
		Publish(subject string, data []byte) error
	}
	BusPrefix string
	BotID     string // the bridge bot's Mattermost user id
}

// report is the record's body, v 2: a host of 0.133.0 or before reads v 1 on this
// subject as a forwarded DM, which no bridge sends since 0.134.0, and drops every
// other version.
type report struct {
	V    int    `json:"v"`
	Kind string `json:"kind"`
	Home string `json:"home"`
	Seq  uint64 `json:"seq"`
	Why  string `json:"why"`
}

// statusCode is the code of a status Mattermost refuses a write with for good.
func statusCode(status int) string {
	switch status {
	case http.StatusNotFound:
		return CodeNotFound
	case http.StatusRequestEntityTooLarge:
		return CodeTooLarge
	}
	return CodeRefused
}

// ReportRefused reports a message Mattermost refused with status, once the reader
// has moved past it.
func (m *Mirror) ReportRefused(sender string, seq uint64, msg message.Msg, status int) {
	m.report(sender, seq, msg, statusCode(status))
}

// report publishes one refused post to sender, the subject's last token and never a
// value of the content. Callers report only after the position moved past the
// message, so a restart reports it at most once. A failure is only logged.
// A refused reaction stays in the log: an agent has no tool to set one, only its
// server does (receipts, the marks of a resolved ask or an unreachable agent), so a
// line about it would name something the agent never did.
func (m *Mirror) report(sender string, seq uint64, msg message.Msg, code string) {
	if msg.Kind != message.Post {
		return
	}
	if m.Reports == nil || m.Reports.BotID == "" {
		return
	}
	r := report{V: 2, Kind: "mirror_refused", Home: m.Home, Seq: seq, Why: code}
	data, err := json.Marshal(r)
	if err == nil {
		err = m.Reports.Publisher.Publish(m.Reports.BusPrefix+".relay.dm."+sender+"."+m.Reports.BotID, data)
	}
	if err != nil {
		m.Log.Warn("bridge: a refusal was not reported to its agent",
			"home", m.Home, "agent", sender, "seq", seq, "error", err)
	}
}
