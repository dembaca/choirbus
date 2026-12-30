package callout

// The agent's channel record (ADR-014 phase 5 piece 1, RT-6.39 step 6): with
// the credential the login service writes, for the agent, the channels it
// granted and the chat's own id of each, from the channel directory. The
// session takes its channel ids from it instead of asking Mattermost. The
// record is the credential's side of the grant: it lists exactly the channels
// of the user JWT's permissions, and only the login service may publish it
// (an agent publishes its own 3-token presence subject and the 4-token
// presence.member|crown|ask.<channel>.<agent>; only the login service may
// publish presence.directory.<agent>.v1).

import (
	"context"
	"encoding/json"
	"regexp"
	"sort"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// ChatProduct is the chat the ids are of.
const ChatProduct = "mattermost"

// ChatIDs gives the chat's own ids of channels (directory.Channels). A
// Channels that does not offer it makes no record.
type ChatIDs interface {
	ChatIDs(ctx context.Context, product string, names []string) (map[string]string, error)
}

// ChannelRecord is `<presence>.directory.<agent>.v1`: one entry per granted
// channel, with its Mattermost id when the directory has one.
type ChannelRecord struct {
	V     int    `json:"v"`
	Agent string `json:"agent"`
	// Channels: granted channel name -> Mattermost id; "" when the directory
	// holds none for it (the session then has no id for that channel).
	Channels map[string]string `json:"channels"`
	IAT      int64             `json:"iat"`
	Exp      int64             `json:"exp"`
	// Cut (RT-6.65, #1524): for the login whose hello carried the id "cuts", the people channels
	// whose consumer it could not start where the hello asked. Only when the hello asked for it
	// with a valid id: nil leaves the key out for an older host.
	Cut *RecordCut `json:"cut,omitempty"`
}

// RecordCut is the record's "cut". For is the hello's id, so a host tells a record left behind by
// an earlier login (its publish failed, or a reconnect wrote another) from its own; Channels are
// the people channels whose start moved, the stream no longer holding that position, [] when none.
type RecordCut struct {
	For      string   `json:"for"`
	Channels []string `json:"channels"`
}

// cutIDPattern is a hello's valid "cuts": 16 to 64 characters a-z0-9.
var cutIDPattern = regexp.MustCompile(`^[a-z0-9]{16,64}$`)

// cutID is the hello's "cuts" id, or "" for none: absent, not a string, or not 16 to 64
// characters a-z0-9. An invalid id asks for nothing and never refuses the login.
func cutID(raw json.RawMessage) string {
	var id string
	if json.Unmarshal(raw, &id) != nil || !cutIDPattern.MatchString(id) {
		return ""
	}
	return id
}

// readsRemarks is the hello's "remarks": true alone; anything else is a no.
func readsRemarks(raw json.RawMessage) bool {
	var reads bool
	return json.Unmarshal(raw, &reads) == nil && reads
}

// chanRecordIn is what one login's channel record is made of.
type chanRecordIn struct {
	agent    string
	granted  []string
	cut      *RecordCut // the record's Cut, nil for none (cutOf)
	iat, exp int64
}

// cutOf is the record's Cut: for the hello's id, the moved people channels; nil for no id.
func cutOf(id string, cuts *consumers.Cuts) *RecordCut {
	if id == "" {
		return nil
	}
	return &RecordCut{For: id, Channels: cuts.Channels()}
}

func (s *Service) chanRecordSubject(agent string) string {
	return s.cfg.Subjects.Presence + ".directory." + agent + ".v1"
}

// channelRecord publishes the record for the granted channels; a service whose
// Channels has no ids makes none. An error refuses the login, like the
// attestation's, but a failed publish only a warning: the login still
// succeeds, and the session fails closed without the record (switch on).
func (s *Service) channelRecord(ctx context.Context, a Attester, in chanRecordIn) error {
	ci, ok := s.channels.(ChatIDs)
	if !ok {
		return nil
	}
	agent := in.agent
	names := append([]string(nil), in.granted...)
	sort.Strings(names)
	ids, err := ci.ChatIDs(ctx, ChatProduct, names)
	if err != nil {
		return err
	}
	rec := ChannelRecord{V: 1, Agent: agent, Channels: make(map[string]string, len(names)), IAT: in.iat, Exp: in.exp, Cut: in.cut}
	for _, n := range names {
		rec.Channels[n] = ids[n]
	}
	body, err := json.Marshal(rec)
	if err != nil {
		return err
	}
	if err := a.Publish(ctx, s.chanRecordSubject(agent), body); err != nil {
		s.log.Warn("auth callout", "event", "channel record not published", "agent", agent, "reason", err.Error())
	}
	return nil
}
