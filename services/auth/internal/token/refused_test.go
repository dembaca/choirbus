package token

import (
	"errors"
	"fmt"
	"testing"
)

// ADR-044 point 1: every reason a token is refused matches ErrRefused, so the
// login service's metrics count it as `token`; its text and its own identity
// stay as they were, and ErrDirectory is no refusal of the token.
func TestEveryRefusalIsErrRefused(t *testing.T) {
	texts := map[error]string{
		ErrInvalid: "token invalid", ErrExpired: "token expired", ErrIssuer: "token from another issuer",
		ErrAudience: "token for another client", ErrTokenType: "not an access token", ErrIdentity: "token without an identity",
	}
	for err, text := range texts {
		if !errors.Is(err, ErrRefused) || !errors.Is(fmt.Errorf("wrapped: %w", err), ErrRefused) {
			t.Errorf("%v is not ErrRefused", err)
		}
		if err.Error() != text {
			t.Errorf("text %q, want %q", err.Error(), text)
		}
		for other := range texts {
			if other != err && errors.Is(err, other) {
				t.Errorf("%v matches %v", err, other)
			}
		}
	}
	if errors.Is(ErrDirectory, ErrRefused) || errors.Is(ErrRefused, ErrInvalid) {
		t.Error("ErrDirectory is a refusal, or ErrRefused one reason")
	}
}
