package directory

import (
	"cmp"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"time"

	"github.com/nats-io/nats.go/jetstream"
)

// The trust index (RT-6.43 step 3, ADR-016 point 4): which operators may see
// an agent's channels because the agent trusts them directly or is theirs.
// The login service writes one record per agent at each credential it issues,
// from what it verified and attested itself in that same issue: the owner's
// anchor from the directory, the host's trust list resolved to anchors as the
// attestation names them (RT-6.41), and the channels it granted, each one the
// owner is a member of. Nothing an agent publishes about itself goes in. A
// record counts until the credential it was written with expires; the next
// issue for the same agent replaces it, so a trust the host dropped is gone
// with the next credential at the latest. Only the answers to the agent's asks
// in its home count for AnswerGrace longer (AgentTrust.answers, #1547), so a
// person may answer an agent that went offline; the record is kept that long.
//
// Key:
//
//	agenttrust.<hex>  the record of the agent named <hex> (hex-encoded)
const agentTrustPrefix = "agenttrust."

// AgentTrust is an agent's record in the trust index.
type AgentTrust struct {
	// Agent is the agent's name, as in its credential.
	Agent string `json:"agent"`
	// Owner is the anchor of the agent's owner.
	Owner string `json:"owner"`
	// Trusted are the anchors the attestation names as trusted.
	Trusted []string `json:"trusted"`
	// Channels are the channels granted in that credential: the home and
	// the guest channels, never the lobby.
	Channels []string `json:"channels"`
	// Home is the credential's home as granted and attested (one of
	// Channels), "" when the hello named none. Only the home takes answers to
	// the agent's asks from the console (AnswerHomes, RT-6.43): its asks live
	// there alone. A record written before this field opens no home.
	Home string `json:"home,omitempty"`
	// Exp is the credential's expiry (Unix seconds): after it the record counts, until
	// AnswerGrace later, for the answer right and a member's sphere alone.
	Exp int64 `json:"exp"`
	// Iat is when that credential was issued (Unix seconds), 0 for a record written before
	// this field (#927): the person's own list of agents shows it as the last credential.
	Iat int64 `json:"iat,omitempty"`
	// Alias is the agent's readable name as that credential's attestation states it (the
	// login service's own, ADR-018): the person's list of agents shows it beside the name,
	// which on NATS is a hash. "" for a record written before this field or for an agent that
	// got none; the next credential brings it. No reader needs it to read the record.
	Alias string `json:"alias,omitempty"`
}

// AnswerGrace is how long past its expiry a record still takes the answers to the agent's asks in
// its home (Store.AnswerHomes, RT-6.43, #1547): as long as ASKCARDS keeps a card. An operator's
// remark (<bus>.remark.<home>.<anchor>, #770) hangs on the same homes and lasts as long (RISK-56);
// nothing else opens longer, and the prune keeps the record until then.
const AnswerGrace = 24 * time.Hour

func agentTrustKey(agent string) string {
	return agentTrustPrefix + hex.EncodeToString([]byte(agent))
}

// opens says whether the record, unexpired at now, opens its channels to the
// person with anchor: the agent is theirs or trusts them directly.
func (r AgentTrust) opens(anchor string, now time.Time) bool {
	return r.running(now) && r.names(anchor)
}

// answers is opens for the answers to the agent's asks: it counts AnswerGrace past the record's
// expiry (#1547).
func (r AgentTrust) answers(anchor string, now time.Time) bool {
	return r.inGrace(now) && r.names(anchor)
}

// names: the agent is the person's with anchor or trusts them directly.
func (r AgentTrust) names(anchor string) bool {
	return anchor != "" && (r.Owner == anchor || slices.Contains(r.Trusted, anchor))
}

// running: the credential the record was written with has not expired at now.
func (r AgentTrust) running(now time.Time) bool { return r.Exp > now.Unix() }

// inGrace: now is before the record's expiry plus AnswerGrace.
func (r AgentTrust) inGrace(now time.Time) bool {
	return r.Exp+int64(AnswerGrace/time.Second) > now.Unix()
}

// ended: the credential expired, but within AnswerGrace.
func (r AgentTrust) ended(now time.Time) bool { return !r.running(now) && r.inGrace(now) }

// PutAgentTrust writes an agent's record, replacing the one before. An owner
// or a trusted anchor that is no anchor (anchorRE) refuses the record; channels
// that are no channel token are left out.
func (s *Store) PutAgentTrust(ctx context.Context, r AgentTrust) error {
	if r.Agent == "" || len(r.Agent) > 128 || !anchorRE.MatchString(r.Owner) {
		return fmt.Errorf("%w: agent %.64q owner %.64q", ErrBadKey, r.Agent, r.Owner)
	}
	for _, a := range r.Trusted {
		if !anchorRE.MatchString(a) {
			return fmt.Errorf("%w: trusted anchor %.64q", ErrBadKey, a)
		}
	}
	var chs []string
	for _, c := range r.Channels {
		if checkChannel(c) == nil {
			chs = append(chs, c)
		}
	}
	r.Channels = chs
	// A home that is no channel token or not granted in this credential is
	// left out: the record opens no home then, never another channel.
	if r.Home != "" && !slices.Contains(chs, r.Home) {
		r.Home = ""
	}
	if r.Trusted == nil {
		r.Trusted = []string{}
	}
	// The later issue's record wins; there is nothing to merge.
	b, err := json.Marshal(r)
	if err != nil {
		return err
	}
	_, err = s.kv.Put(ctx, agentTrustKey(r.Agent), b)
	return err
}

// errUnreadable: a trust record is there but is no record. It opens
// nothing, and the sweep purges it.
var errUnreadable = errors.New("directory: unreadable trust record")

// agentTrust reads the record at key with its revision; false when there is
// none. A value that is no record is errUnreadable, with its revision; any
// other error is the bucket's.
func (s *Store) agentTrust(ctx context.Context, key string) (AgentTrust, uint64, bool, error) {
	var r AgentTrust
	e, err := s.kv.Get(ctx, key)
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return r, 0, false, nil
	}
	if err != nil {
		return r, 0, false, err
	}
	r, err = parseAgentTrust(key, e.Value())
	return r, e.Revision(), true, err
}

// parseAgentTrust reads the record stored at key; errUnreadable for a value that is no record or
// names another agent.
func parseAgentTrust(key string, value []byte) (AgentTrust, error) {
	var r AgentTrust
	if err := json.Unmarshal(value, &r); err != nil || r.Agent == "" || agentTrustKey(r.Agent) != key {
		return AgentTrust{}, errUnreadable
	}
	return r, nil
}

// TrustOpened lists the channels of the unexpired records that open to the
// person with anchor (AgentTrust.opens). A record that cannot be read opens
// nothing: its key is in unreadable, never its content. A failed listing or
// read of the bucket is an error: no partial answer.
func (s *Store) TrustOpened(ctx context.Context, anchor string, now time.Time) (channels, unreadable []string, err error) {
	return s.trustScan(ctx, anchor, func(r AgentTrust) bool { return r.opens(anchor, now) }, func(r AgentTrust) []string { return r.Channels })
}

// TrustHomes lists the homes of the unexpired records that open to the person
// with anchor: the homes where an agent that is the person's or trusts the
// person directly may ask them, and so the only channels where the person's
// answer from the console can count (RT-6.43, issue 285). Unlike TrustOpened
// no guest channel, and unlike Persons.Visible no public channel and no
// membership: a channel the person may only read takes no answer. Read like
// TrustOpened, fail closed.
func (s *Store) TrustHomes(ctx context.Context, anchor string, now time.Time) (homes, unreadable []string, err error) {
	return s.trustScan(ctx, anchor, func(r AgentTrust) bool { return r.opens(anchor, now) }, homeOf)
}

// AnswerHomes is TrustHomes for the answers to the agents' asks alone (RT-6.43, #1547): a record
// counts AnswerGrace past its expiry (AgentTrust.answers), so a person may answer an agent that
// went offline while its ask card stands. Only Persons.Answerable reads it; nothing else opens
// longer. Read like TrustOpened, fail closed.
func (s *Store) AnswerHomes(ctx context.Context, anchor string, now time.Time) (homes, unreadable []string, err error) {
	return s.trustScan(ctx, anchor, func(r AgentTrust) bool { return r.answers(anchor, now) }, homeOf)
}

// homeOf is a record's home as a list: none when it names none.
func homeOf(r AgentTrust) []string {
	if r.Home == "" {
		return nil
	}
	return []string{r.Home}
}

// trustScan collects pick of every record keep takes, sorted, each a channel token; none for an
// empty anchor.
func (s *Store) trustScan(ctx context.Context, anchor string, keep func(AgentTrust) bool, pick func(AgentTrust) []string) (out, unreadable []string, err error) {
	if anchor == "" {
		return nil, nil, nil
	}
	recs, unreadable, err := s.trustRecords(ctx)
	if err != nil {
		return nil, nil, err
	}
	for _, r := range recs {
		if keep(r) {
			for _, c := range pick(r) {
				if checkChannel(c) == nil {
					out = append(out, c)
				}
			}
		}
	}
	slices.Sort(out)
	return slices.Compact(out), unreadable, nil
}

// AgentsOf lists the unexpired records whose owner is the person with anchor, newest credential
// first (#927): her own agents that hold a credential now. Unlike TrustOpened a record that only
// trusts her counts for nothing here, and nothing of it but the agent's name, home and issue time
// is for her to read. A record that cannot be read is left out; a failed read of the bucket is an
// error, no partial answer.
func (s *Store) AgentsOf(ctx context.Context, anchor string, now time.Time) ([]AgentTrust, error) {
	if anchor == "" {
		return nil, nil
	}
	return s.agentsWhere(ctx, func(r AgentTrust) bool { return r.Owner == anchor && r.running(now) })
}

// AgentsIn lists the unexpired records whose attested home is one of homes, newest credential
// first (ADR-035 point 2): the agents of a member's homes, whoever owns them. A guest channel
// counts for nothing here, only the record's home. Read like AgentsOf: a record that cannot be
// read is left out, a failed read of the bucket is an error.
func (s *Store) AgentsIn(ctx context.Context, homes []string, now time.Time) ([]AgentTrust, error) {
	if len(homes) == 0 {
		return nil, nil
	}
	return s.agentsWhere(ctx, func(r AgentTrust) bool { return r.running(now) && inHomes(r, homes) })
}

// EndedAgents lists the records whose credential expired within AnswerGrace (#1547) and whose
// owner is anchor or whose attested home is one of homes, newest credential first: the agents of a
// member's sphere that went offline but whose asks may still be answered. Read like AgentsOf.
func (s *Store) EndedAgents(ctx context.Context, anchor string, homes []string, now time.Time) ([]AgentTrust, error) {
	return s.agentsWhere(ctx, func(r AgentTrust) bool {
		return r.ended(now) && (r.ownedBy(anchor) || inHomes(r, homes))
	})
}

// ownedBy: the agent is the person's with anchor, never for an empty one.
func (r AgentTrust) ownedBy(anchor string) bool { return anchor != "" && r.Owner == anchor }

// inHomes: the record's attested home is one of homes.
func inHomes(r AgentTrust, homes []string) bool {
	return r.Home != "" && slices.Contains(homes, r.Home)
}

// agentsWhere lists the readable records keep takes, newest credential first. A record that cannot
// be read is left out; a failed read of the bucket is an error.
func (s *Store) agentsWhere(ctx context.Context, keep func(AgentTrust) bool) ([]AgentTrust, error) {
	recs, _, err := s.trustRecords(ctx)
	if err != nil {
		return nil, err
	}
	var out []AgentTrust
	for _, r := range recs {
		if keep(r) {
			out = append(out, r)
		}
	}
	slices.SortFunc(out, newestFirst)
	return out, nil
}

// newestFirst orders trust records by their credential's issue time, newest first, then by name.
func newestFirst(a, b AgentTrust) int {
	if a.Iat != b.Iat {
		return cmp.Compare(b.Iat, a.Iat)
	}
	return strings.Compare(a.Agent, b.Agent)
}

// PruneAgentTrust purges the records expired AnswerGrace before now (#1547)
// and those that cannot be read, their history with them, so the names of ended agents
// leave one marker each, not their records; a record written again
// meanwhile stays (the purge names the revision it read).
func (s *Store) PruneAgentTrust(ctx context.Context, now time.Time) error {
	keys, err := s.keysWith(ctx, agentTrustPrefix)
	if err != nil {
		return err
	}
	for _, k := range keys {
		r, rev, ok, err := s.agentTrust(ctx, k)
		if err != nil && !errors.Is(err, errUnreadable) {
			return err
		}
		if !ok || (err == nil && r.inGrace(now)) {
			continue
		}
		if err := s.purgeAt(ctx, k, rev); err != nil {
			return err
		}
	}
	return nil
}

// purgeAt purges key if it is still at revision rev; a key written since
// stays, and that is no error.
func (s *Store) purgeAt(ctx context.Context, key string, rev uint64) error {
	err := s.kv.Purge(ctx, key, jetstream.LastRevision(rev))
	if err != nil && !isWrongSequence(err) {
		return err
	}
	return nil
}

// SweepEvery is how often TrustIndex.Sweep runs; sweepTimeout bounds one
// round.
const (
	SweepEvery   = 5 * time.Minute
	sweepTimeout = time.Minute
)

// TrustIndex is callout.TrustIndex over the directory: Index writes an
// agent's record at each issue, and nothing else, within the login; Sweep,
// in the background, purges the records past AnswerGrace so the names of
// ended agents do not fill the bucket.
type TrustIndex struct {
	Store *Store
	// Now is the clock; nil is time.Now.
	Now func() time.Time
	// Every is the sweep's interval; 0 is SweepEvery.
	Every time.Duration
	// Log gets a failed sweep; nil is slog.Default().
	Log *slog.Logger
}

// Index implements callout.TrustIndex.
func (t *TrustIndex) Index(ctx context.Context, r AgentTrust) error {
	return t.Store.PutAgentTrust(ctx, r)
}

// Sweep purges the records past AnswerGrace every Every until ctx ends; each round has its own timeout. A failed round
// only leaves records past AnswerGrace, which count for nothing; the next takes them.
func (t *TrustIndex) Sweep(ctx context.Context) {
	every := t.Every
	if every <= 0 {
		every = SweepEvery
	}
	log := t.Log
	if log == nil {
		log = slog.Default()
	}
	tick := time.NewTicker(every)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
		if err := t.sweepOnce(ctx); err != nil && ctx.Err() == nil {
			log.Warn("trust index sweep failed", "reason", err.Error())
		}
	}
}

func (t *TrustIndex) sweepOnce(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, sweepTimeout)
	defer cancel()
	now := time.Now()
	if t.Now != nil {
		now = t.Now()
	}
	return t.Store.PruneAgentTrust(ctx, now)
}
