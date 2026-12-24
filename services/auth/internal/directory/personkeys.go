package directory

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"slices"
	"unicode/utf8"

	"github.com/nats-io/nats.go/jetstream"
)

// A person's key list (ADR-024's amendment of 2026-12-15, RT-6.55): the passkeys the person
// registered with the console, and the credential ids they removed. The login service keeps it per
// `sub` and publishes it as the key list record that a host reads (callout.KeysRecord). Only the
// login service writes it: the routes of RT-6.55 check the person's own assertion before they put
// anything here, and the record names its own key (keyed) and refuses unknown fields (strictRecord),
// so a value that another credential pushed to the bucket's subjects (#247) is no key list.
//
// Key:
//
//	keys.<sub>  the person's key list
const personKeysPrefix = "keys."

// Bounds of the record (RT-6.55 step 2): the host reads at most this much.
const (
	MaxPersonKeys    = 8   // a person's keys at a time
	MaxRemovedKeys   = 256 // the removed credential ids kept; the oldest goes first (a list is one KV value of at most 256 KiB)
	MaxKeyLabelRunes = 64

	// Field bounds, so that a list's record has a largest size (RT-6.55 step 2, KEYS' message size):
	// a credential id of at most 255 bytes (WebAuthn allows 1023; authenticators make 16 to 128),
	// the SPKI of a key of at most 1024 bytes and an envelope of at most 8 KiB, each as base64url.
	MaxCredentialIDLen = 340
	MaxPublicKeyLen    = 1366
	MaxKeyAddedLen     = 10924
	MaxRPIDLen         = 253
	MaxOriginLen       = 256
)

var base64urlText = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)

// credentialOK says whether s is a credential id as the records hold it: base64url, 1 to 255 bytes.
func credentialOK(s string) bool { return len(s) <= MaxCredentialIDLen && base64urlText.MatchString(s) }

// PersonKey is one passkey of a person: what a host needs to check an assertion by it.
type PersonKey struct {
	// CredentialID is the passkey's credential id, base64url without padding.
	CredentialID string `json:"credential_id"`
	// Alg is ES256, EdDSA or RS256.
	Alg string `json:"alg"`
	// PublicKey is the key's SPKI, base64url without padding.
	PublicKey string `json:"public_key"`
	// Label is the person's own text for the device; every agent of the bus reads it.
	Label string `json:"label"`
	// Added is when the login service took the key in (Unix seconds).
	Added int64 `json:"added"`
	// KeyAdded is the envelope of the `key-added` object an older key signed for this one (RT-6.52
	// step 10), base64url of its canonical bytes; "" for the person's first key.
	KeyAdded string `json:"key_added,omitempty"`
}

// RemovedKey is a credential id the person removed, and when.
type RemovedKey struct {
	CredentialID string `json:"credential_id"`
	At           int64  `json:"at"`
}

// PersonKeys is a person's key list.
type PersonKeys struct {
	// Sub is the person's `sub`: the record's own key.
	Sub string `json:"sub"`
	// RPID and Origin are the relying party id and the origin the console's page made the
	// passkeys under (RT-6.52 step 3): fixed at the first key, never changed after it.
	RPID   string `json:"rp_id"`
	Origin string `json:"origin"`
	// Keys are zero to MaxPersonKeys keys, the oldest first.
	Keys []PersonKey `json:"keys"`
	// Removed are the credential ids the person removed, the oldest first, at most MaxRemovedKeys.
	Removed []RemovedKey `json:"removed"`
}

func (*PersonKeys) strict() {}

func (k *PersonKeys) ownKey(key string) bool { return k.Sub != "" && personKeysPrefix+k.Sub == key }

// ErrKeyList refuses a key list that breaks its bounds or holds one credential twice.
var ErrKeyList = errors.New("directory: not a valid key list")

// Check says whether the list keeps its bounds: at most MaxPersonKeys keys, at most MaxRemovedKeys
// notes, no credential twice, none both live and removed.
func (k PersonKeys) Check() error {
	if len(k.Keys) > MaxPersonKeys || len(k.Removed) > MaxRemovedKeys {
		return fmt.Errorf("%w: %d keys, %d removed", ErrKeyList, len(k.Keys), len(k.Removed))
	}
	if len(k.RPID) > MaxRPIDLen || len(k.Origin) > MaxOriginLen {
		return fmt.Errorf("%w: a relying party id or origin too long", ErrKeyList)
	}
	seen := map[string]bool{}
	for _, r := range k.Removed {
		if !credentialOK(r.CredentialID) || seen[r.CredentialID] {
			return fmt.Errorf("%w: a removed id twice, empty or no credential id", ErrKeyList)
		}
		seen[r.CredentialID] = true
	}
	for _, key := range k.Keys {
		if !credentialOK(key.CredentialID) || seen[key.CredentialID] {
			return fmt.Errorf("%w: a credential twice, no credential id, or both live and removed", ErrKeyList)
		}
		if err := key.check(); err != nil {
			return err
		}
		seen[key.CredentialID] = true
	}
	return nil
}

// check holds the key's fields to their bounds.
func (k PersonKey) check() error {
	switch {
	case !slices.Contains([]string{"ES256", "EdDSA", "RS256"}, k.Alg):
		return fmt.Errorf("%w: an algorithm that is none of ES256, EdDSA and RS256", ErrKeyList)
	case k.PublicKey == "" || len(k.PublicKey) > MaxPublicKeyLen || !base64urlText.MatchString(k.PublicKey):
		return fmt.Errorf("%w: a public key that is no base64url of at most 1024 bytes", ErrKeyList)
	case k.KeyAdded != "" && (len(k.KeyAdded) > MaxKeyAddedLen || !base64urlText.MatchString(k.KeyAdded)):
		return fmt.Errorf("%w: a key-added envelope that is no base64url of at most 8 KiB", ErrKeyList)
	case k.Label == "" || utf8.RuneCountInString(k.Label) > MaxKeyLabelRunes:
		return fmt.Errorf("%w: a label of 1 to %d characters is needed", ErrKeyList, MaxKeyLabelRunes)
	}
	return nil
}

// PersonKeys is the key list of `sub`, with its revision; ok false when the person has none yet.
func (s *Store) PersonKeys(ctx context.Context, sub string) (PersonKeys, uint64, bool, error) {
	var k PersonKeys
	if err := checkKey(sub); err != nil {
		return k, 0, false, err
	}
	rev, ok, err := s.get(ctx, personKeysPrefix+sub, &k)
	if err == nil && ok {
		if err = k.Check(); err != nil {
			return PersonKeys{}, 0, false, err
		}
	}
	return k, rev, ok, err
}

// ErrKeyListUnsure: whether a key list was ever kept for the identity cannot be said (KeyListKept).
var ErrKeyListUnsure = errors.New("directory: cannot say whether a key list was ever kept")

// KeyListKept says whether the directory keeps a key list for `who`, an identity by its Sub and
// Anchor: true also for a list whose keys were all removed, which stays (passkeys.Remove). false
// means that no list was ever written, since no code deletes one. Every doubt is an error, never
// false: a read that fails, a value that is no key list, an identity the directory does not know or
// knows by another anchor, and an entry that was deleted (by hand).
func (s *Store) KeyListKept(ctx context.Context, who Identity) (bool, error) {
	id, _, known, err := s.Identity(ctx, who.Sub)
	if err != nil {
		return false, err
	}
	if !known || id.Anchor != who.Anchor {
		return false, fmt.Errorf("%w: no identity with this anchor", ErrKeyListUnsure)
	}
	if _, _, ok, err := s.PersonKeys(ctx, who.Sub); err != nil || ok {
		return ok, err
	}
	return false, s.neverWritten(ctx, personKeysPrefix+who.Sub)
}

// neverWritten is nil when the bucket's stream holds nothing for key, not even a deletion's marker.
func (s *Store) neverWritten(ctx context.Context, key string) error {
	if s.stream == nil {
		return fmt.Errorf("%w: no stream to ask for a deleted entry", ErrKeyListUnsure)
	}
	_, err := s.stream.GetLastMsgForSubject(ctx, "$KV."+s.kv.Bucket()+"."+key)
	switch {
	case errors.Is(err, jetstream.ErrMsgNotFound):
		return nil
	case err != nil:
		return err
	}
	return fmt.Errorf("%w: the entry was deleted, or written just now", ErrKeyListUnsure)
}

// PutPersonKeys writes `sub`'s key list: created when rev is 0, else only over that revision
// (ErrConflict when someone was faster). The list is checked first.
func (s *Store) PutPersonKeys(ctx context.Context, k PersonKeys, rev uint64) (uint64, error) {
	if err := checkKey(k.Sub); err != nil {
		return 0, err
	}
	if err := k.Check(); err != nil {
		return 0, err
	}
	return s.put(ctx, personKeysPrefix+k.Sub, k, rev)
}

// PersonKeyOwners lists the `sub`s that hold a key list: whom the daily refresh of the record
// covers (RT-6.55 step 3).
func (s *Store) PersonKeyOwners(ctx context.Context) ([]string, error) {
	keys, err := s.keysWith(ctx, personKeysPrefix)
	if err != nil {
		return nil, err
	}
	subs := make([]string, 0, len(keys))
	for _, k := range keys {
		subs = append(subs, k[len(personKeysPrefix):])
	}
	slices.Sort(subs)
	return subs, nil
}
