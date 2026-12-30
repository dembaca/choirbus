package callout

// The attestation (attested trust lists, RT-6.41): at every credential issue the
// service vouches, on a subject only it may publish on, for the agent's owner
// and the trust list the host named. Agents read it to resolve an owner's
// anchor and to decide on peers; they cannot write it (perms.go gives an agent
// a three-token presence subject and nothing with the fourth token ".v1").

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// MaxAttestation bounds the encoded body. The PRESENCE stream drops a message
// above its max_msg_size (4096, consumers.PresenceStreamJSON) without a word,
// so this is that limit, not more.
const MaxAttestation = 4096

// Attester publishes an attestation on a subject (NATSAttester). An error
// refuses the login: a credential without its attestation would look whole.
type Attester interface {
	Publish(ctx context.Context, subject string, body []byte) error
}

// Trust resolves the names of a host's trust list (directory.Trust). cut says
// that names were left out.
type Trust interface {
	Resolve(ctx context.Context, names []string) ([]directory.Trusted, bool, error)
}

// Attestation is the body published for an agent.
type Attestation struct {
	V     int               `json:"v"`
	Agent string            `json:"agent"`
	Home  string            `json:"home"`
	Alias string            `json:"alias,omitempty"`
	Owner directory.Trusted `json:"owner"`
	// HomeOwner is the anchor of the home's owner (ADR-030 part C), omitted when the hello's
	// home was not granted or its owner cannot be read: the home's word, read by every host.
	HomeOwner string `json:"home_owner,omitempty"`
	// HomePublic says whether that home is public (#1495), omitted when the record names no home or
	// the directory could not say: a host counts a missing value as public.
	HomePublic *bool `json:"home_public,omitempty"`
	// OwnerKeyList says whether a key list was ever kept for the owner (#1494): KeyListNever or
	// KeyListListed, omitted whenever that is not sure. A host counts a missing value as unsure.
	OwnerKeyList string `json:"owner_key_list,omitempty"`
	// Remarks says this login's people consumers carry people's remarks (#770, the hello's
	// `remarks`), omitted when not: the console sends none to an agent without it.
	Remarks bool                `json:"remarks,omitempty"`
	Trusted []directory.Trusted `json:"trusted"`
	Cut     bool                `json:"cut"`
	Iat     int64               `json:"iat"`
	Exp     int64               `json:"exp"`
}

// The values of Attestation.OwnerKeyList. Words and no bool, so that no reader takes a missing
// value for one of them.
const (
	KeyListNever  = "never"  // the directory never held a key list for the owner
	KeyListListed = "listed" // it holds one, also when every key on it was removed
)

// keyListBudget bounds the read behind OwnerKeyList: a slow directory costs the field, not the login.
const keyListBudget = 300 * time.Millisecond

// ownerKeyList is OwnerKeyList for the identity `sub` with `anchor`, "" for every doubt. It is read
// after the login's check time, from which the record's `exp` counts, so a "never" that a first key
// overtakes ends at most Lifetime after that key was stored. No lock is taken for it: lockSub is
// held while a key list record is written (up to keysWriteTimeout), and the login would wait.
func (s *Service) ownerKeyList(ctx context.Context, sub, anchor string) string {
	kl, _ := s.anchorHook().(KeyLister)
	if kl == nil {
		return ""
	}
	ctx, cancel := context.WithTimeout(ctx, keyListBudget)
	defer cancel()
	kept, err := kl.KeyListKept(ctx, directory.Identity{Sub: sub, Anchor: anchor})
	switch {
	case err != nil:
		s.log.Warn("auth callout", "event", "key list not read", "sub", sub, "reason", err.Error())
		return ""
	case kept:
		return KeyListListed
	}
	return KeyListNever
}

// encode is the compact JSON of a, with entries dropped from the end of
// Trusted (and Cut set) until it fits MaxAttestation.
func (a Attestation) encode() ([]byte, error) {
	b, _, err := a.fit()
	return b, err
}

// fit is encode that also returns the attestation as encoded.
func (a Attestation) fit() ([]byte, Attestation, error) {
	if a.Trusted == nil {
		a.Trusted = []directory.Trusted{}
	}
	for {
		b, err := json.Marshal(a)
		if err != nil || len(b) <= MaxAttestation || len(a.Trusted) == 0 {
			return b, a, err
		}
		a.Trusted, a.Cut = a.Trusted[:len(a.Trusted)-1], true
	}
}

// attestSubject is where the attestation of agent is published.
func (s *Service) attestSubject(agent string) string {
	return s.cfg.Subjects.Presence + ".attest." + agent + ".v1"
}

// SetAttester sets the attestation publisher. nil (the default) makes none and
// is for unit tests of this package only: the service's wiring
// (app.RunCallout) always sets it.
func (s *Service) SetAttester(a Attester) {
	s.cmu.Lock()
	defer s.cmu.Unlock()
	s.attester = a
}

// SetTrust sets where a host's trust list is resolved. nil (the default)
// takes each name as the anchor, which is what the directory gives every
// identity before the import.
func (s *Service) SetTrust(t Trust) {
	s.cmu.Lock()
	defer s.cmu.Unlock()
	s.trust = t
}

// SetKeysPublisher sets where the key list records are written (RT-6.55): a NATSAttester on the
// KEYS stream. nil (the default) writes none.
func (s *Service) SetKeysPublisher(a Attester) {
	s.cmu.Lock()
	defer s.cmu.Unlock()
	s.keysPub = a
}

func (s *Service) keysPublisher() Attester {
	s.cmu.RLock()
	defer s.cmu.RUnlock()
	return s.keysPub
}

func (s *Service) attestHooks() (Attester, Trust) {
	s.cmu.RLock()
	defer s.cmu.RUnlock()
	return s.attester, s.trust
}

// TrustIndex keeps the login service's trust index (directory.TrustIndex,
// RT-6.43 step 3): per agent, from this issue's own checks only, the owner's
// anchor, the anchors its attestation names as trusted and the channels
// granted. An operator's credential reads it (Persons.Visible).
type TrustIndex interface {
	Index(ctx context.Context, r directory.AgentTrust) error
}

// SetTrustIndex sets the trust index. nil (the default) writes none, and an
// operator then sees no channel through trust.
func (s *Service) SetTrustIndex(ix TrustIndex) {
	s.cmu.Lock()
	defer s.cmu.Unlock()
	s.trustIndex = ix
}

func (s *Service) trustIndexHook() TrustIndex {
	s.cmu.RLock()
	defer s.cmu.RUnlock()
	return s.trustIndex
}

// indexTrust writes the agent's record from its published attestation and
// the granted channels without the lobby. An error refuses the login: the
// record before, possibly with a trust the host has dropped, would stay.
func (s *Service) indexTrust(ctx context.Context, ix TrustIndex, a Attestation, channels []string) error {
	// The home as attested (granted in this credential, RT-6.41): only it
	// takes the console's answers to this agent's asks (AnswerHomes).
	r := directory.AgentTrust{Agent: a.Agent, Owner: a.Owner.Anchor, Trusted: []string{}, Home: a.Home, Exp: a.Exp, Iat: a.Iat, Alias: a.Alias}
	for _, t := range a.Trusted {
		if t.Anchor != "" {
			r.Trusted = append(r.Trusted, t.Anchor)
		}
	}
	for _, ch := range channels {
		if ch != s.cfg.Lobby {
			r.Channels = append(r.Channels, ch)
		}
	}
	if err := ix.Index(ctx, r); err != nil {
		return err
	}
	s.agentIndexed(r)
	return nil
}

// attest resolves the host's names into att's trusted list and publishes the attestation; it
// returns it as published (Trusted cut to fit).
func (s *Service) attest(ctx context.Context, a Attester, t Trust, att Attestation, names []string, hostCut bool) (Attestation, error) {
	var (
		list []directory.Trusted
		cut  bool
		err  error
	)
	if t != nil {
		list, cut, err = t.Resolve(ctx, names)
	} else {
		// Before the import no store is read: the name is the anchor.
		list, cut, err = (*directory.Store)(nil).ResolveTrusted(ctx, names, false)
	}
	if err != nil {
		return Attestation{}, err
	}
	att.V, att.Trusted, att.Cut = 1, list, cut || hostCut
	body, att, err := att.fit()
	if err != nil {
		return Attestation{}, err
	}
	return att, a.Publish(ctx, s.attestSubject(att.Agent), body)
}

// NATSAttester publishes on the service's JetStream connection in the tenant
// account. The PRESENCE stream does not acknowledge (no_ack), so there is no
// PubAck to wait for: the publish is flushed within ctx's deadline, which
// confirms the server read it.
type NATSAttester struct {
	NC     *nats.Conn
	Stream string // the stream that stores it (consumers.PresenceStream)
}

// Publish implements Attester. The PRESENCE stream acknowledges nothing
// (no_ack), and a refused publish shows only asynchronously; so the
// attestation counts as written only once the stream returns exactly these
// bytes as the last message on its subject. Until then, or past ctx, the
// login is refused: a credential without its attestation would look whole.
func (n NATSAttester) Publish(ctx context.Context, subject string, body []byte) error {
	return n.publish(ctx, subject, body, func(stored []byte) bool { return bytes.Equal(stored, body) })
}

// PublishRecord is Publish for a subject several logins may write (an account
// record: one per account, not per agent): it counts as written once the
// stream's last message on the subject is these bytes or one accept takes as
// at least as good, so a second login's record landing first does not make
// this one wait out its deadline (RecordPublisher).
func (n NATSAttester) PublishRecord(ctx context.Context, subject string, body []byte, accept func(stored []byte) bool) error {
	return n.publish(ctx, subject, body, func(stored []byte) bool { return bytes.Equal(stored, body) || accept(stored) })
}

func (n NATSAttester) publish(ctx context.Context, subject string, body []byte, ok func(stored []byte) bool) error {
	if err := n.NC.Publish(subject, body); err != nil {
		return err
	}
	if err := n.NC.FlushWithContext(ctx); err != nil {
		return err
	}
	req, _ := json.Marshal(map[string]string{"last_by_subj": subject})
	for {
		m, err := n.NC.RequestWithContext(ctx, "$JS.API.STREAM.MSG.GET."+n.Stream, req)
		if err != nil {
			return fmt.Errorf("reading it back: %w", err)
		}
		var got struct {
			Message *struct {
				Data []byte `json:"data"`
			} `json:"message"`
			Error *struct {
				Code        int    `json:"code"`
				Description string `json:"description"`
			} `json:"error"`
		}
		if err := json.Unmarshal(m.Data, &got); err != nil {
			return fmt.Errorf("reading it back: %w", err)
		}
		if got.Message != nil && ok(got.Message.Data) {
			return nil
		}
		if got.Error != nil && got.Error.Code != 404 {
			return fmt.Errorf("reading it back: %s", got.Error.Description)
		}
		select { // not stored yet (or an older one): look again shortly
		case <-ctx.Done():
			return fmt.Errorf("not stored: %w", ctx.Err())
		case <-time.After(10 * time.Millisecond):
		}
	}
}
