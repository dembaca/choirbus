package callout

// The key list record (RT-6.55 step 2, ADR-024's amendment of 2026-12-15): the passkeys a person
// registered with the console, on `<presence>_keys.<anchor token>.v1`, a subject only this service
// may publish on (perms.go gives no agent and no console login a right there; the KEYS
// stream, one of its own, keeps the newest message per subject). A host's MCP server reads the newest record for its
// owner's anchor and judges the keys by its own rules (ADR-024): this service states what it was
// told by a console login of at most ten minutes (the routes of RT-6.55 step 4 check the person's
// own assertion first), never what a host should trust.
//
// The body is the canonical bytes of ADR-022 point 3 (sorted keys, no spaces, UTF-8 not escaped,
// integers only), so a host reads it with the parser it has for the signed objects. The structs
// below list their fields in the order of the sorted keys; keysBody checks the text rules.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"
	"unicode"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// KeysRecordLife is how long a record counts at a host: `exp` is `iat` plus this, so a withheld
// removal is bounded by it (RT-6.55 step 2). The record is written anew at the latest every
// KeysRefreshEvery.
const (
	KeysRecordLife   = 7 * 24 * time.Hour
	KeysRefreshEvery = 6 * time.Hour
)

// KeysRecordKey is one key of the record (format v1).
type KeysRecordKey struct {
	Added        int64  `json:"added"`
	Alg          string `json:"alg"`
	CredentialID string `json:"credential_id"`
	KeyAdded     string `json:"key_added,omitempty"`
	Label        string `json:"label"`
	PublicKey    string `json:"public_key"`
}

// KeysRecordRemoved is a removed credential id and the time of its removal.
type KeysRecordRemoved struct {
	At           int64  `json:"at"`
	CredentialID string `json:"credential_id"`
}

// KeysRecord is the body published for a person's keys (format v1). A record with no keys is a
// record: the person removed every key (the host counts nothing from it).
type KeysRecord struct {
	Anchor  string              `json:"anchor"`
	Exp     int64               `json:"exp"`
	Iat     int64               `json:"iat"`
	Keys    []KeysRecordKey     `json:"keys"`
	Origin  string              `json:"origin"`
	Removed []KeysRecordRemoved `json:"removed"`
	RPID    string              `json:"rp_id"`
	V       int                 `json:"v"`
}

// KeyLister is an optional part of what SetAnchors is given (directory.Anchors has it): the
// person's key list, read without writing.
type KeyLister interface {
	PersonKeys(ctx context.Context, sub string) (directory.PersonKeys, uint64, bool, error)
	PersonKeyOwners(ctx context.Context) ([]string, error)
	// KeyListKept says whether a list is kept for the identity with that Sub and Anchor, also one
	// without keys; false only when none ever was, every doubt an error.
	KeyListKept(ctx context.Context, who directory.Identity) (bool, error)
}

// errKeysText refuses a text a host's strict reader would refuse (RT-6.52 step 2: a control,
// format, line-separator or surrogate character, or one that JSON would escape).
var errKeysText = errors.New("key list: a text with a character the canonical bytes do not carry")

func cleanText(s string) error {
	for _, r := range s {
		if unicode.IsControl(r) || unicode.Is(unicode.Cf, r) || unicode.Is(unicode.Zl, r) ||
			unicode.Is(unicode.Zp, r) || unicode.Is(unicode.Cs, r) || r == unicode.ReplacementChar {
			return errKeysText
		}
	}
	return nil
}

// keysRecord builds the record of a person's key list at now.
func keysRecord(anchor string, k directory.PersonKeys, now time.Time) KeysRecord {
	rec := KeysRecord{V: 1, Anchor: anchor, RPID: k.RPID, Origin: k.Origin,
		Iat: now.Unix(), Exp: now.Add(KeysRecordLife).Unix(),
		Keys: make([]KeysRecordKey, 0, len(k.Keys)), Removed: make([]KeysRecordRemoved, 0, len(k.Removed))}
	for _, key := range k.Keys {
		rec.Keys = append(rec.Keys, KeysRecordKey{Added: key.Added, Alg: key.Alg, CredentialID: key.CredentialID,
			KeyAdded: key.KeyAdded, Label: key.Label, PublicKey: key.PublicKey})
	}
	for _, r := range k.Removed {
		rec.Removed = append(rec.Removed, KeysRecordRemoved{At: r.At, CredentialID: r.CredentialID})
	}
	return rec
}

// keysBody is the canonical bytes of a record: sorted keys (the structs' order), no spaces, no
// HTML escaping, and a text that JSON would escape is refused instead.
func keysBody(rec KeysRecord) ([]byte, error) {
	for _, t := range []string{rec.Anchor, rec.RPID, rec.Origin} {
		if err := cleanText(t); err != nil {
			return nil, err
		}
	}
	for _, k := range rec.Keys {
		if err := cleanText(k.Label); err != nil {
			return nil, err
		}
	}
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(rec); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(b.Bytes(), []byte("\n")), nil
}

// keysSubject is where the record of anchor is published; "" for an anchor that is no token.
func (s *Service) keysSubject(anchor string) string {
	tok := ownerToken(anchor)
	if tok == "-" {
		return ""
	}
	return consumers.KeysPrefix(s.cfg.Subjects.Presence) + "." + tok + ".v1"
}

// publishKeys writes the key list record of the person `sub` with anchor, from the list the
// directory holds. A person with no list has no record: nothing is said of a person who never
// registered a key, so a host that starts before the first key reads no record and counts nothing
// (RT-6.55 step 2). Called under the person's lock (lockSub) so two writes do not cross.
func (s *Service) publishKeys(ctx context.Context, a Attester, sub, anchor string, now time.Time) (skipped string, err error) {
	kl, _ := s.anchorHook().(KeyLister)
	subject := s.keysSubject(anchor)
	switch {
	case a == nil || kl == nil:
		return "no directory or no stream for the key list records", nil
	case subject == "":
		return "the anchor is no subject token", nil
	}
	k, _, ok, err := kl.PersonKeys(ctx, sub)
	if err != nil {
		return "", err
	}
	if !ok {
		return "no key list", nil
	}
	body, err := keysBody(keysRecord(anchor, k, now))
	if err != nil {
		return "", fmt.Errorf("key list record: %w", err)
	}
	return "", a.Publish(ctx, subject, body)
}

// KeysRecordFor writes the record of `sub` now (the routes of RT-6.55 step 4 call it after a
// change, so a host reads it at once). skipped says why none was written.
func (s *Service) KeysRecordFor(ctx context.Context, sub, anchor string) (skipped string, err error) {
	defer s.lockSub(sub)()
	return s.publishKeys(ctx, s.keysPublisher(), sub, anchor, time.Now())
}

// keysWriteTimeout is how long the write of a record after a login may take.
const keysWriteTimeout = 10 * time.Second

// keysRecordAtLogin writes the record at a console login and at each credential issue (RT-6.55
// step 3), after the answer's work and on its own, so a slow JetStream never lengthens the
// callout's answer against the server's authorization timeout. A failed write only logs: the older
// record counts until its `exp`, and the login is no reason to refuse.
func (s *Service) keysRecordAtLogin(sub, anchor string) {
	s.bg.add()
	go func() {
		defer s.bg.done()
		ctx, cancel := context.WithTimeout(context.Background(), keysWriteTimeout)
		defer cancel()
		if skipped, err := s.KeysRecordFor(ctx, sub, anchor); err != nil {
			s.log.Warn("auth callout", "event", "key list record failed", "sub", sub, "reason", err.Error())
		} else if skipped != "" {
			s.log.Debug("auth callout", "event", "key list record skipped", "sub", sub, "reason", skipped)
		}
	}()
}

// RefreshKeys writes the record of every person that holds a key list, with a new `iat`: the
// refresh every KeysRefreshEvery (RT-6.55 step 3). An identity whose anchor cannot be read is skipped and
// counted; an error of the first kind stops nothing, the next round takes it.
func (s *Service) RefreshKeys(ctx context.Context) (written, failed int) {
	kl, _ := s.anchorHook().(KeyLister)
	ar, _ := s.anchorHook().(AnchorReader)
	if kl == nil || ar == nil {
		return 0, 0
	}
	subs, err := kl.PersonKeyOwners(ctx)
	if err != nil {
		s.log.Warn("auth callout", "event", "key list refresh", "reason", err.Error())
		return 0, 1
	}
	for _, sub := range subs {
		anchor, ok, err := ar.Known(ctx, sub)
		if err != nil || !ok || strings.TrimSpace(anchor) == "" {
			failed++
			continue
		}
		if skipped, err := s.KeysRecordFor(ctx, sub, anchor); err != nil {
			s.log.Warn("auth callout", "event", "key list refresh", "sub", sub, "reason", err.Error())
			failed++
		} else if skipped == "" {
			written++
		}
	}
	return written, failed
}

// RunKeysRefresh writes the records at its start and then every KeysRefreshEvery until ctx ends (RT-6.55 step 3): each
// round is its own, a failed one only leaves the older record, which counts until its `exp`.
func (s *Service) RunKeysRefresh(ctx context.Context) {
	tick := time.NewTicker(KeysRefreshEvery)
	defer tick.Stop()
	for { // the first round at the start: a restart after an outage renews at once
		rc, cancel := context.WithTimeout(ctx, time.Minute)
		s.RefreshKeys(rc)
		cancel()
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
	}
}
