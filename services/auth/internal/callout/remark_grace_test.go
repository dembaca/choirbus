package callout

import (
	"slices"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// #1547, RISK-55: an operator's remark hangs on the answer right's homes, so it lasts as long: an
// hour past the trusting agent's expiry the credential still allows <bus>.remark.<home>.<anchor>,
// a day past it (AnswerGrace) no longer.
func TestAnOperatorsRemarkLastsTheAnswerGrace(t *testing.T) {
	c, dir := answerLab(t)
	remark := RemarkSubject("bus", "cathome", "ann~k")
	for _, tc := range []struct {
		past time.Duration
		want bool
	}{{time.Hour, true}, {directory.AnswerGrace + time.Second, false}} {
		if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-cat1", Owner: "cat.k", Trusted: []string{"ann.k"},
			Channels: []string{"cathome"}, Home: "cathome", Exp: time.Now().Add(-tc.past).Unix()}); err != nil {
			t.Fatal(err)
		}
		uc := c.personClaims(t, newHost())
		if got := slices.Contains(uc.Permissions.Pub.Allow, remark); got != tc.want {
			t.Fatalf("%v past expiry: remark allowed %v, want %v (%v)", tc.past, got, tc.want, uc.Permissions.Pub.Allow)
		}
	}
}
