package directory

import (
	"context"
	"errors"
	"fmt"
	"slices"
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
	MaxPersonKeys    = 8    // a person's keys at a time
	MaxRemovedKeys   = 1024 // the removed credential ids kept; the oldest goes first
	MaxKeyLabelRunes = 64
)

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
	seen := map[string]bool{}
	for _, r := range k.Removed {
		if r.CredentialID == "" || seen[r.CredentialID] {
			return fmt.Errorf("%w: a removed id twice or empty", ErrKeyList)
		}
		seen[r.CredentialID] = true
	}
	for _, key := range k.Keys {
		if key.CredentialID == "" || seen[key.CredentialID] {
			return fmt.Errorf("%w: a credential twice, or both live and removed", ErrKeyList)
		}
		seen[key.CredentialID] = true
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
