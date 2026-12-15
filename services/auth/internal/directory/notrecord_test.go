package directory

import (
	"encoding/hex"
	"errors"
	"testing"
	"time"
)

// forged is what the server writes onto a subject when a requester names it as the reply
// of a stream message get (#247): an API answer. It decodes as a record with no fields.
const forged = `{"type":"io.nats.jetstream.api.v1.stream_msg_get_response","message":{"subject":"$KV.BUS_BRIDGE.k","seq":1,"data":"dg==","time":"2026-12-14T21:38:29Z"}}`

// #247: a value that names another key than its own, or none, is no record: the bridge's
// credential can make the server write an API answer (or a pushed record) onto any subject
// of the account, a directory key included.
func TestAValueThatIsNoRecordOfItsKeyIsRefused(t *testing.T) {
	s, _ := open(t)
	put := func(key, val string) {
		t.Helper()
		if _, err := s.kv.Put(ctx(t), key, []byte(val)); err != nil {
			t.Fatal(err)
		}
	}
	// a real channel, overwritten by the forged answer: refused, never an empty channel
	if _, err := s.PutChannel(ctx(t), Channel{Name: "real", Owner: "sub-x", Members: []string{"sub-x"}}, 0); err != nil {
		t.Fatal(err)
	}
	put(channelPrefix+"real", forged)
	if _, _, ok, err := s.Channel(ctx(t), "real"); !errors.Is(err, ErrNotRecord) || ok {
		t.Fatalf("an overwritten channel: ok %v, %v", ok, err)
	}
	// a record that sits at another channel's key
	put(channelPrefix+"other", `{"name":"real","owner":"sub-x","public":true}`)
	if _, _, _, err := s.Channel(ctx(t), "other"); !errors.Is(err, ErrNotRecord) {
		t.Fatalf("a channel record at another key: %v", err)
	}
	// an identity, a pending claim and the token replay guard
	put(identityPrefix+"sub-a", forged)
	if _, _, _, err := s.Identity(ctx(t), "sub-a"); err == nil { // refused by its unknown fields
		t.Fatalf("an identity: %v", err)
	}
	put(pendingKey("ann"), forged)
	if got, err := s.ListPending(ctx(t)); err != nil || len(got) != 0 { // a listing skips it
		t.Fatalf("a pending claim: %v, %v", got, err)
	}
	put(tokenIatPrefix+"sub-b", forged)
	if _, err := s.NewestToken(ctx(t), "sub-b", 1_800_000_000, false); err == nil {
		t.Fatalf("the token replay guard: %v", err)
	}
	// a trust record at the key of another agent, and the forged answer: unreadable, they open nothing
	if err := s.PutAgentTrust(ctx(t), AgentTrust{Agent: "bob", Owner: "o", Channels: []string{"c"}, Exp: time.Now().Add(time.Hour).Unix()}); err != nil {
		t.Fatal(err)
	}
	put(agentTrustPrefix+hex.EncodeToString([]byte("bob")), forged)
	if _, _, ok, err := s.agentTrust(ctx(t), agentTrustPrefix+hex.EncodeToString([]byte("bob"))); !errors.Is(err, errUnreadable) || !ok {
		t.Fatalf("an overwritten trust record: ok %v, %v", ok, err)
	}
}

// #247: one forged key must not stop a listing (it would stop every console login and the
// homes watcher); a real record of another kind, pushed by a consumer the bridge creates,
// is refused for the records whose fields are all known (the identity, the replay guard).
func TestAForgedKeyDoesNotStopAListingAndAPushedRecordIsRefused(t *testing.T) {
	s, _ := open(t)
	put := func(key, val string) {
		t.Helper()
		if _, err := s.kv.Put(ctx(t), key, []byte(val)); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := s.PutChannel(ctx(t), Channel{Name: "real", Owner: "sub-x", Members: []string{"sub-x"}}, 0); err != nil {
		t.Fatal(err)
	}
	put(channelPrefix+"zzz", forged)
	put(pendingKey("ann"), forged)
	got, err := s.ListChannels(ctx(t))
	if err != nil || len(got) != 1 || got[0].Name != "real" {
		t.Fatalf("channels: %v, %v", got, err)
	}
	if pend, err := s.PendingEntries(ctx(t)); err != nil || len(pend) != 0 {
		t.Fatalf("pending: %v, %v", pend, err)
	}
	pushed := `{"v":1,"sub":"sub-a","anchor":"anc","approver":true,"token_iat":1,"iat":2,"exp":3}`
	put(identityPrefix+"sub-a", pushed)
	if _, _, _, err := s.Identity(ctx(t), "sub-a"); err == nil {
		t.Fatal("a pushed identity record was read as an identity")
	}
	put(tokenIatPrefix+"sub-b", pushed)
	if _, err := s.NewestToken(ctx(t), "sub-b", 1_800_000_000, false); err == nil {
		t.Fatal("a pushed identity record was read as the replay guard")
	}
}
