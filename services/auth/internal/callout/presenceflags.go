package callout

import (
	"context"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// PresenceFresh is how young an agent's presence must be to count as its word now: the
// hosts' own bound (natsbus.PRESENCE_FRESH_SEC), three heartbeats.
const PresenceFresh = 90 * time.Second

// approvalsMax bounds a presence's `approvals` (and its `foreign_requests`), room for a list beside the level (RT-6.52 step 13);
// maxSafeInt is the largest number a signed object may hold (signedobj.INT_MAX), approvalAsksMax the
// most open asks a host states (approvallevel.ASKS_MAX); that many of the longest ids fit approvalsMax.
const (
	approvalsMax    = 2048
	approvalAsksMax = 16
	maxSafeInt      = 1<<53 - 1
)

// approvalLevels are the levels of signed approvals (signedobj.APPROVAL_LEVELS), the strictest first.
var approvalLevels = []string{"all", "most", "host", "none"}

// postIDRE is the id of a post on the bus (ids.NATS_POST).
var postIDRE = regexp.MustCompile(`^n1:[a-z0-9][a-z0-9_-]{0,63}:[1-9][0-9]{0,17}$`)

// PresenceFlags reads the two follow flags of agents' presences (RT-6.54 step 8), their level of
// signed approvals (RT-6.52 step 13) and the number of the foreign-requests record (#1495) for the admin API's `GET /v1/my-agents`: one stored message by
// subject, `<presence>.<owner's token>.<agent>`, the subject only that agent's credential may
// publish on. It reads nothing else of the body.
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
func (p PresenceFlags) TrustFlags(ctx context.Context, anchor, agent string) (said directory.AgentPresence, ok bool, err error) {
	// the owner's token as the callout pins it in an agent's presence subject (perms.go); an
	// anchor of another form has "-", which names nobody's presence and is never read
	owner := ownerToken(anchor)
	if owner == "-" || !oneToken(owner) || !oneToken(agent) {
		return said, false, nil
	}
	msgs, err := p.Reads.directGet(ctx, map[string]any{"last_by_subj": p.Presence + "." + owner + "." + agent})
	if err != nil || len(msgs) == 0 {
		return said, false, err
	}
	now := time.Now
	if p.Now != nil {
		now = p.Now
	}
	said, ok = presenceFlags(msgs[0], now())
	return said, ok, nil
}

// presenceFlags is the reading of one stored presence at `now`.
func presenceFlags(m directMsg, now time.Time) (said directory.AgentPresence, ok bool) {
	at, err := time.Parse(time.RFC3339Nano, m.Time)
	if err != nil || now.Sub(at) >= PresenceFresh {
		return said, false
	}
	var body struct {
		Status    string          `json:"status"`
		Follows   json.RawMessage `json:"follows"`
		Pinned    json.RawMessage `json:"pinned"`
		Approvals json.RawMessage `json:"approvals"`
		Foreign   json.RawMessage `json:"foreign_requests"`
	}
	if json.Unmarshal(m.Data, &body) != nil || (body.Status != "online" && body.Status != "away") {
		return said, false
	}
	return directory.AgentPresence{Follows: string(body.Follows) == "true", Pinned: string(body.Pinned) == "true",
		Approvals: presenceApprovals(body.Approvals), ForeignRequests: presenceForeignRequests(body.Foreign)}, true
}

// presenceApprovals reads a presence's `approvals`, nil unless every part is of its form, but for
// `asks`, which costs only itself: the level and the number protect a page that is behind (RT-6.52 step
// 13). A key it does not know is left out, so a later host may state more.
func presenceApprovals(raw json.RawMessage) *directory.AgentApprovals {
	var parts map[string]json.RawMessage
	if len(raw) > approvalsMax || json.Unmarshal(raw, &parts) != nil {
		return nil
	}
	level := presenceLevel(parts["level"])
	until, untilOK := presenceNumber(parts["until"])
	iat, iatOK := presenceNumber(parts["iat"])
	if !untilOK || !iatOK {
		return nil
	}
	if level == "" || !oneRecord(level, until, iat) {
		return nil
	}
	return &directory.AgentApprovals{Level: level, Until: until, Iat: iat, Asks: presenceAsks(parts["asks"])}
}

// presenceForeignRequests reads a presence's `foreign_requests` (RT-6.52 step 13, #1495), nil unless its `iat`
// is a number of a signed object. A key it does not know is left out, as in `approvals`.
func presenceForeignRequests(raw json.RawMessage) *directory.AgentForeignRequests {
	var parts map[string]json.RawMessage
	if len(raw) > approvalsMax || json.Unmarshal(raw, &parts) != nil {
		return nil
	}
	iat, ok := presenceNumber(parts["iat"])
	if !ok || iat == 0 {
		return nil
	}
	return &directory.AgentForeignRequests{Iat: iat}
}

// presenceAsks is the list of post ids in a presence's `approvals`, nil unless it is whole: at most
// approvalAsksMax ids of a post on the bus, none twice. An empty one is left out as it is handed out.
func presenceAsks(raw json.RawMessage) []string {
	var ids []string
	if json.Unmarshal(raw, &ids) != nil || len(ids) > approvalAsksMax {
		return nil
	}
	seen := map[string]bool{}
	for _, id := range ids {
		if seen[id] || !postIDRE.MatchString(id) {
			return nil
		}
		seen[id] = true
	}
	return ids
}

// presenceLevel is the level of signed approvals this service knows by that name, "" for none.
func presenceLevel(raw json.RawMessage) string {
	for _, l := range approvalLevels {
		if string(raw) == strconv.Quote(l) {
			return l
		}
	}
	return ""
}

// oneRecord says whether the three fit one record: one in force has an end and a number, and
// without one the level is `all`.
func oneRecord(level string, until, iat int64) bool {
	if until > 0 {
		return iat > 0
	}
	return level == approvalLevels[0]
}

// presenceNumber is a whole number of at least 1 in plain digits, 0 for none; ok is false for
// anything else.
func presenceNumber(raw json.RawMessage) (n int64, ok bool) {
	if raw == nil {
		return 0, true
	}
	n, err := strconv.ParseInt(string(raw), 10, 64)
	return n, err == nil && n >= 1 && n <= maxSafeInt
}
