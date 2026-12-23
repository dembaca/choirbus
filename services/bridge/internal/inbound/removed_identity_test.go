package inbound

import "testing"

// #1429: a person whose identity is removed entirely (their identity record deleted from the
// stream by the operator, RISK-46, or aged out after its 24 h) is bound to no one once the bridge
// reads the records afresh (a new consumer, as at a start): Bound answers "", so the home keeper
// counts their account in a home's channel as unbound, never drops it. A record that no longer
// decodes unbinds at once.
func TestARemovedIdentityRecordUnbindsTheAccount(t *testing.T) {
	acc := newAccounts()
	acc.one(identitySubjectOf("zed"), []byte(identityBody("sub-zed", "zed", "", false)))
	acc.caught()
	if got := acc.Bound("u-zed", "openid", "sub-zed"); got != "zed" {
		t.Fatalf("bound before the removal: %q", got)
	}
	acc.staging = map[string]Identity{} // a fresh read: the record is no longer in the stream
	acc.caught()
	if got := acc.Bound("u-zed", "openid", "sub-zed"); got != "" {
		t.Fatalf("bound after the removal: %q", got)
	}
	acc.one(identitySubjectOf("zed"), []byte(identityBody("sub-zed", "zed", "", false)))
	acc.one(identitySubjectOf("zed"), []byte(`{}`))
	if got := acc.Bound("u-zed", "openid", "sub-zed"); got != "" {
		t.Fatalf("bound after a record that does not decode: %q", got)
	}
}
