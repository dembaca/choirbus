package presence

import (
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// RT-6.67 step 9: a presence's `person_dm: true` says the host takes a person's DM;
// anything else, or none (a host before 0.133.0), says it does not.
func TestRT667PresenceStatesPersonDM(t *testing.T) {
	for body, want := range map[string]bool{
		`{"v":1,"status":"online","person_dm":true}`:   true,
		`{"v":1,"status":"online","person_dm":false}`:  false,
		`{"v":1,"status":"online","person_dm":"true"}`: false,
		`{"v":1,"status":"online"}`:                    false,
		`not json`:                                     false,
	} {
		if got := DecodePersonDM([]byte(body)); got != want {
			t.Fatalf("%s: %v", body, got)
		}
	}
	s := New()
	at := time.Unix(1_700_000_000, 0)
	s.ObservedInfo("agent-a", Info{Owner: "alice", Status: Online, At: at, PersonDM: true})
	if i, ok := s.Get("agent-a"); !ok || !i.PersonDM || s.Newest() != at {
		t.Fatalf("%+v %v", i, ok)
	}
	s.Observed("agent-a", "alice", "", Online, at.Add(time.Second))
	if i, _ := s.Get("agent-a"); i.PersonDM {
		t.Fatal("a later presence without the flag kept it")
	}
}

// RT-6.67 step 9: the presence reader keeps the flag in the snapshot.
func TestRT667TheReaderKeepsPersonDM(t *testing.T) {
	snap := New()
	r := &Reader{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Into: snap}
	r.one(&nats.Msg{Subject: "presence.alice.agent-a", Data: []byte(`{"v":1,"status":"online","person_dm":true}`)})
	r.one(&nats.Msg{Subject: "presence.alice.agent-b", Data: []byte(`{"v":1,"status":"online"}`)})
	if i, _ := snap.Get("agent-a"); !i.PersonDM || i.Owner != "alice" || i.Status != Online {
		t.Fatalf("agent-a %+v", i)
	}
	if i, ok := snap.Get("agent-b"); !ok || i.PersonDM {
		t.Fatalf("agent-b %+v", i)
	}
}
