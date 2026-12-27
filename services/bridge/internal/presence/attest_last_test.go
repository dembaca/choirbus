package presence

import (
	"testing"
	"time"
)

// RT-6.67 step 5: a later record that does not decode puts the last one in doubt:
// Last gives none until a readable later record comes.
func TestRT667LastRefusesAfterAnUnreadableRecord(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := &Attestations{Now: func() time.Time { return now }}
	s.Observed("a", Attestation{Owner: "alice", Exp: now.Add(time.Minute)}, 1)
	if _, ok := s.Last("a"); !ok {
		t.Fatal("no last record")
	}
	s.Unreadable("a", 2)
	if _, ok := s.Last("a"); ok {
		t.Fatal("the last record counts after an unreadable later one")
	}
	s.Unreadable("b", 3)
	if _, ok := s.Last("b"); ok {
		t.Fatal("an unreadable first record counts")
	}
	s.Observed("a", Attestation{Owner: "bob", Exp: now.Add(time.Minute)}, 4)
	if a, ok := s.Last("a"); !ok || a.Owner != "bob" {
		t.Fatalf("a readable later record: %v %v", a, ok)
	}
}
