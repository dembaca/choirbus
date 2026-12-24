package callout

// #1547, RISK-56: the login's own record names how long past an agent's last credential the person
// may still answer that agent's asks (answer_grace, directory.AnswerGrace in seconds), when the
// credential carries an answer right in at least one home, else 0. A console before 0.133.0
// refuses the record for the new field, so it rolls out after the console.

import (
	"encoding/json"
	"math"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

const graceSec = int64(directory.AnswerGrace / time.Second)

func TestTheOwnRecordNamesTheAnswerGraceWithAnAnswerRightOnly(t *testing.T) {
	c, dir := answerLab(t)
	key := newHost()
	if _, err := c.operator(c.consoleToken("ann", nil), key); err != nil {
		t.Fatal(err)
	}
	if r := c.ownRecord(t, key); r.AnswerGrace != graceSec || graceSec != 86400 {
		t.Fatalf("with an answer right: answer_grace %d, want %d", r.AnswerGrace, graceSec)
	}
	// bob's host drops ann: her next credential has no home to answer in
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-bob1", Owner: "bob.k",
		Channels: []string{"bobhome"}, Home: "bobhome", Exp: time.Now().Add(Lifetime).Unix()}); err != nil {
		t.Fatal(err)
	}
	if _, err := c.operator(c.consoleToken("ann", nil), key); err != nil {
		t.Fatal(err)
	}
	if r := c.ownRecord(t, key); r.AnswerUntil != 0 || r.AnswerGrace != 0 {
		t.Fatalf("without an answer right: answer_until %d, answer_grace %d", r.AnswerUntil, r.AnswerGrace)
	}
}

func TestAMembersOwnRecordNamesTheAnswerGrace(t *testing.T) {
	c, _ := memberAnswerLab(t)
	key := newHost()
	if _, err := c.reader(c.memberTok(nil), MemberReadKind, key); err != nil {
		t.Fatal(err)
	}
	if r := c.ownRecord(t, key); r.AnswerGrace != graceSec {
		t.Fatalf("a member with an answer right: answer_grace %d, want %d", r.AnswerGrace, graceSec)
	}
}

// The largest own record (a name and an anchor of the console's 128 characters each, every number
// at its widest) stays within PRESENCE's 4096 bytes a message and the console's RECORD_MAX.
func TestTheLargestOwnRecordFitsPresence(t *testing.T) {
	long := strings.Repeat("a", 128)
	body, err := json.Marshal(PersonRecord{V: 1, Name: long, Anchor: long, IAT: math.MaxInt64, Exp: math.MaxInt64,
		AnswerUntil: math.MaxInt64, AnswerGrace: math.MaxInt64})
	if err != nil {
		t.Fatal(err)
	}
	if len(body) > 4096 {
		t.Fatalf("%d bytes: %s", len(body), body)
	}
	if !strings.Contains(string(body), `"answer_grace":`) {
		t.Fatalf("no answer_grace in %s", body)
	}
}
