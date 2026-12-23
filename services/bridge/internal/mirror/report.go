package mirror

import (
	"encoding/json"
	"fmt"
	"net/http"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

// Refusal codes a report carries in `why`: a fixed short list, the host builds its
// text from it (mcp: refusals.REASONS) and says a general sentence for one it does
// not know. Never Mattermost's own words or an address.
const (
	CodeRefused            = "refused"   // Mattermost's 400
	CodeNotFound           = "not_found" // 404
	CodeTooLarge           = "too_large" // 413
	CodeTargetUnreadable   = "target_unreadable"
	CodeTargetOtherChannel = "target_other_channel"
	CodeTargetDeleted      = "target_deleted"
	CodeTargetNotOrdinary  = "target_not_ordinary"
	CodeTargetWebhook      = "target_webhook"
	CodeTargetBot          = "target_bot"
)

// Reports tells an agent that its post or reaction was not written to Mattermost
// for good (RT-6.47 step 13, #1354): on the subject of a forwarded direct message,
// <bus>.relay.dm.<agent>.<the bridge bot's id>, which only the bridge publishes.
type Reports struct {
	Publisher interface {
		Publish(subject string, data []byte) error
	}
	BusPrefix string
	BotID     string // the bridge bot's Mattermost user id
}

// report is the record's body, v 2: a host reads v 1 as a forwarded DM and drops
// every other version.
type report struct {
	V      int    `json:"v"`
	Kind   string `json:"kind"`
	Home   string `json:"home"`
	Seq    uint64 `json:"seq"`
	What   string `json:"what"`
	Why    string `json:"why"`
	Emoji  string `json:"emoji,omitempty"`
	Target string `json:"target,omitempty"`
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

// report publishes one refusal to sender, the subject's last token and never a
// value of the content. Callers report only after the position moved past the
// message, so a restart reports it at most once. A failure is only logged.
func (m *Mirror) report(sender string, seq uint64, msg message.Msg, code string) {
	if m.Reports == nil || m.Reports.BotID == "" {
		return
	}
	r := report{V: 2, Kind: "mirror_refused", Home: m.Home, Seq: seq, What: "post", Why: code}
	if msg.Kind != message.Post {
		r.What, r.Emoji, r.Target = "reaction", msg.Emoji, msg.MMRef
		if r.Target == "" && msg.Ref != nil {
			r.Target = fmt.Sprintf("n1:%s:%d", m.Home, *msg.Ref)
		}
	}
	data, err := json.Marshal(r)
	if err == nil {
		err = m.Reports.Publisher.Publish(m.Reports.BusPrefix+".relay.dm."+sender+"."+m.Reports.BotID, data)
	}
	if err != nil {
		m.Log.Warn("bridge: a refusal was not reported to its agent",
			"home", m.Home, "agent", sender, "seq", seq, "error", err)
	}
}
