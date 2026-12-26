package directory

import (
	"context"
	"errors"
	"fmt"
)

// ErrFailed marks an error of the directory that reaches the login callout as
// it is, without the callout's own token.ErrDirectory: the guard of the
// account record (Anchors.NewestToken, Anchors.TokenApprover), which the
// identity record reads after the credential is built. The login service's
// metrics count both as the reason `directory` (ADR-044 point 1). The
// directory's own error stays inside for errors.Is.
var ErrFailed = errors.New("directory: not read or written")

// failed wraps a directory error in ErrFailed; nil stays nil.
func failed(err error) error {
	if err == nil {
		return nil
	}
	return fmt.Errorf("%w: %w", ErrFailed, err)
}

// tokenIatPrefix keys, per identity (by `sub`), the issue time of the newest
// Keycloak token whose account record the login service wrote (RT-6.42,
// ADR-016 step 2, point 8).
const tokenIatPrefix = "tokiat."

// tokenIat is the value of a tokiat.<sub> key.
type tokenIat struct {
	Iat      int64 `json:"iat"`
	Approver bool  `json:"approver"`
}

// ownKey: a record has a positive issue time; an empty value would reset the replay guard (#247).
func (*tokenIat) strict() {}

func (t *tokenIat) ownKey(string) bool { return t.Iat > 0 }

// maxTokenIatTries bounds the compare-and-set loop against a writer that is
// faster every time.
const maxTokenIatTries = 8

// NewestToken says whether a token issued at iat (Unix seconds), with or
// without the approvers' group, may write the identity's account record: true
// when no token of the identity was kept or when iat is not older than the
// newest kept; it then keeps iat if it is newer. Two tokens of the same second
// are ordered by a tie-break that fails closed: the one without the group
// wins, so the stored flag can go from true to false at an equal iat and never
// back (an equal iat with the same flag renews the record). false: an older
// token, or one of the same second that would raise the flag, whose record must not replace the newer one,
// so an older but still valid token replayed from another host cannot flip
// the approver flag back after a removal from the group. The guard lives in
// the directory, not in the record on NATS, so a record erased on NATS does
// not reset it (RT-6.42 step 3).
func (s *Store) NewestToken(ctx context.Context, sub string, iat int64, approver bool) (bool, error) {
	if err := checkKey(sub); err != nil {
		return false, err
	}
	key := tokenIatPrefix + sub
	for range maxTokenIatTries {
		var have tokenIat
		rev, found, err := s.get(ctx, key, &have)
		if err != nil {
			return false, err
		}
		switch {
		case found && iat < have.Iat:
			return false, nil
		case found && iat == have.Iat && approver && !have.Approver:
			return false, nil
		case found && iat == have.Iat && approver == have.Approver:
			return true, nil
		}
		if _, err := s.put(ctx, key, tokenIat{Iat: iat, Approver: approver}, rev); err == nil {
			return true, nil
		} else if !errors.Is(err, ErrConflict) {
			return false, err
		}
	}
	return false, ErrConflict
}

// NewestToken makes Anchors the callout's guard of the account record
// (callout.TokenGuard).
func (a Anchors) NewestToken(ctx context.Context, sub string, iat int64, approver bool) (bool, error) {
	ok, err := a.Store.NewestToken(ctx, sub, iat, approver)
	return ok, failed(err)
}

// TokenApprover is the approver flag kept with the newest token of the
// identity, false when none is kept: what a login whose token says nothing
// about the approvers' group writes again, so it never lowers the flag.
func (s *Store) TokenApprover(ctx context.Context, sub string) (bool, error) {
	if err := checkKey(sub); err != nil {
		return false, err
	}
	var have tokenIat
	_, found, err := s.get(ctx, tokenIatPrefix+sub, &have)
	return found && have.Approver, err
}

// TokenApprover makes Anchors the callout's guard (callout.TokenGuard).
func (a Anchors) TokenApprover(ctx context.Context, sub string) (bool, error) {
	ok, err := a.Store.TokenApprover(ctx, sub)
	return ok, failed(err)
}
