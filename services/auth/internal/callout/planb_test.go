package callout

import (
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// RT-6.39 step 5, #1016: plan B's record for hosts before 0.118.0 is no longer
// written (0.122.0). With the real stream and the minimal JetStream user, which
// no longer may publish there: a credential writes no record, and no agent may
// write one either, not even one whose owner is called "planb" (the subject
// stays in every agent's presence consumer until 0.123.0).
func TestNoCredentialWritesAPlanBRecordAndNoAgentMay(t *testing.T) {
	l := newLabCfg(t, nil, 2800*time.Millisecond, nil)
	adm, js := l.admin()
	if r, err := adm.Request("$JS.API.STREAM.CREATE.PRESENCE", []byte(presenceStreamCfg), 3*time.Second); err != nil || strings.Contains(string(r.Data), `"error"`) {
		t.Fatalf("stream PRESENCE: %v", err)
	}
	l.chat.Channels["planb"] = []string{"home"}
	atk, err := l.connect("planb", l.realm.Token("planb", nil), Hello{Home: "home"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	l.settle()
	if m, err := js.GetLastMsg("PRESENCE", "presence.planb.home.v1"); err == nil {
		t.Fatalf("a plan B record was written: %s", m.Data)
	} else if err != nats.ErrMsgNotFound {
		t.Fatalf("reading the record: %v", err)
	}
	for subj, want := range map[string]bool{
		"presence.planb." + atk.name: false, // its own presence, three tokens
		"presence.planb.home.v1":     true,
		"presence.planb.other.v1":    true,
	} {
		if err := atk.nc.Publish(subj, []byte(`{"v":1,"channel":"home","pieces":[1,2,3,4,5,6,7,8,9,10,11,12,13]}`)); err != nil {
			t.Fatal(err)
		}
		if got := atk.denied(t); got != want {
			t.Errorf("publish %s: denied %v, want %v", subj, got, want)
		}
	}
	if m, err := js.GetLastMsg("PRESENCE", "presence.planb.home.v1"); err == nil {
		t.Errorf("a forged record was stored: %s", m.Data)
	}
}
