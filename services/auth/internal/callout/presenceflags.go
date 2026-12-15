package callout

import (
	"context"
	"encoding/json"
	"strings"
	"time"
)

// PresenceFresh is how young an agent's presence must be to count as its word now: the
// hosts' own bound (natsbus.PRESENCE_FRESH_SEC), three heartbeats.
const PresenceFresh = 90 * time.Second

// PresenceFlags reads the two follow flags of agents' presences (RT-6.54 step 8) for the admin
// API's `GET /v1/my-agents`: one stored message by subject, `<presence>.<owner's token>.<agent>`, the
// subject only that agent's credential may publish on. It reads nothing else of the body.
type PresenceFlags struct {
	Reads    NATSAttester
	Presence string           // the presence prefix (Subjects.Presence)
	Now      func() time.Time // nil: time.Now
}

// oneToken says whether s is one subject token without a wildcard.
func oneToken(s string) bool {
	return s != "" && !strings.ContainsAny(s, ".*> \t\r\n")
}

// TrustFlags implements admin.PresenceReads. ok is false for no presence, one stored (the
// stream's time) PresenceFresh or longer before this service's clock, a "bye" and a body that
// does not decode. The two clocks are the NATS server's and the login service's: a skew
// between them moves the bound by as much, which costs or keeps a label for that long; a flag is
// true only for a literal true, so an older host's presence says no to both.
func (p PresenceFlags) TrustFlags(ctx context.Context, anchor, agent string) (follows, pinned, ok bool, err error) {
	// the owner's token as the callout pins it in an agent's presence subject (perms.go); an
	// anchor of another form has "-", which names nobody's presence and is never read
	owner := ownerToken(anchor)
	if owner == "-" || !oneToken(owner) || !oneToken(agent) {
		return false, false, false, nil
	}
	msgs, err := p.Reads.directGet(ctx, map[string]any{"last_by_subj": p.Presence + "." + owner + "." + agent})
	if err != nil || len(msgs) == 0 {
		return false, false, false, err
	}
	now := time.Now
	if p.Now != nil {
		now = p.Now
	}
	follows, pinned, ok = presenceFlags(msgs[0], now())
	return follows, pinned, ok, nil
}

// presenceFlags is the reading of one stored presence at `now`.
func presenceFlags(m directMsg, now time.Time) (follows, pinned, ok bool) {
	at, err := time.Parse(time.RFC3339Nano, m.Time)
	if err != nil || now.Sub(at) >= PresenceFresh {
		return false, false, false
	}
	var body struct {
		Status  string          `json:"status"`
		Follows json.RawMessage `json:"follows"`
		Pinned  json.RawMessage `json:"pinned"`
	}
	if json.Unmarshal(m.Data, &body) != nil || (body.Status != "online" && body.Status != "away") {
		return false, false, false
	}
	return string(body.Follows) == "true", string(body.Pinned) == "true", true
}
