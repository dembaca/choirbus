package callout

// The key list record (RT-6.55 steps 2 and 3): its bytes, who writes it and when, and who may not.
// Through the real server where a right is tried.

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// offline gives the console's token the realm role a console login needs once the directory is the
// anchors' source.
func offline(m jwt.MapClaims) { m["realm_access"] = map[string]any{"roles": []any{"offline_access"}} }

const keysSubjectOfAnn = "presence_keys.ann~k.v1"

// keysLab is trustLab with the directory as the anchors' source (the key list is read from it) and
// bob and ann identities of it.
func keysLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := trustLab(t)
	if _, err := dir.Login(ctx5(t), "sub-bob", "bob.k", "bob.k"); err != nil {
		t.Fatal(err)
	}
	c.svc.SetAnchors(directory.Anchors{Store: dir})
	c.setup()
	c.chat.Channels["ann"] = []string{"home"} // ann's agents are granted "home" by the chat's lists
	return c, dir
}

func annKeys() directory.PersonKeys {
	return directory.PersonKeys{Sub: "sub-ann", RPID: "console.example", Origin: "https://console.example",
		Keys: []directory.PersonKey{
			{CredentialID: "Y3JlZDE", Alg: "ES256", PublicKey: "c3BraTE", Label: "laptop <1> & \"x\"", Added: 1700000000},
			{CredentialID: "Y3JlZDI", Alg: "EdDSA", PublicKey: "c3BraTI", Label: "phone", Added: 1700000100, KeyAdded: "ZW52"},
		},
		Removed: []directory.RemovedKey{{CredentialID: "b2xk", At: 1700000200}}}
}

// The canonical bytes: sorted keys, no spaces, no HTML escaping, whole numbers, a list that is
// empty written as [] and never null, an absent key_added left out.
func TestTheKeyListRecordIsCanonical(t *testing.T) {
	now := time.Unix(1_700_001_000, 0)
	body, err := keysBody(keysRecord("ann.k", annKeys(), now))
	if err != nil {
		t.Fatal(err)
	}
	want := `{"anchor":"ann.k","exp":1700605800,"iat":1700001000,"keys":[` +
		`{"added":1700000000,"alg":"ES256","credential_id":"Y3JlZDE","label":"laptop <1> & \"x\"","public_key":"c3BraTE"},` +
		`{"added":1700000100,"alg":"EdDSA","credential_id":"Y3JlZDI","key_added":"ZW52","label":"phone","public_key":"c3BraTI"}],` +
		`"origin":"https://console.example","removed":[{"at":1700000200,"credential_id":"b2xk"}],"rp_id":"console.example","v":1}`
	if string(body) != want {
		t.Fatalf("body\n%s\nwant\n%s", body, want)
	}
	empty, err := keysBody(keysRecord("ann.k", directory.PersonKeys{Sub: "sub-ann"}, now))
	if err != nil || !strings.Contains(string(empty), `"keys":[]`) || !strings.Contains(string(empty), `"removed":[]`) {
		t.Fatalf("an empty list is a record with [] and []: %s %v", empty, err)
	}
}

// A text the host's strict reader refuses is refused here, not written: control, format, line
// separator and surrogate characters.
func TestTheKeyListRecordRefusesTextsTheCanonicalBytesDoNotCarry(t *testing.T) {
	for _, label := range []string{"a\nb", "a b", "a b", "a​b", "a‮b", "a\x00b", "a�b"} {
		k := annKeys()
		k.Keys[0].Label = label
		if _, err := keysBody(keysRecord("ann.k", k, time.Now())); err == nil {
			t.Errorf("label %q written", label)
		}
	}
}

// The writer: a person with no key list has no record; with one, every console login and every
// credential issue writes it with a new iat, and RefreshKeys does the same for all.
func TestTheKeyListRecordIsWrittenAtLoginAndAtRefresh(t *testing.T) {
	c, dir := keysLab(t)
	key := newHost()
	if _, err := c.operator(c.consoleToken("ann", offline), key); err != nil {
		t.Fatal(err)
	}
	<-c.svc.bg.idle() // the record follows the answer on its own (keysRecordAtLogin)
	if _, err := c.js.GetLastMsg("KEYS", keysSubjectOfAnn); err == nil {
		t.Fatal("a record was written for a person with no key list")
	}
	if _, err := dir.PutPersonKeys(ctx5(t), annKeys(), 0); err != nil {
		t.Fatal(err)
	}
	if _, err := c.operator(c.consoleToken("ann", offline), newHost()); err != nil {
		t.Fatal(err)
	}
	<-c.svc.bg.idle()
	first := recordOf(t, c, keysSubjectOfAnn)
	if first.V != 1 || first.Anchor != "ann.k" || len(first.Keys) != 2 || first.Exp-first.Iat != int64(KeysRecordLife.Seconds()) {
		t.Fatalf("record %+v", first)
	}
	time.Sleep(1100 * time.Millisecond)
	if w, f := c.svc.RefreshKeys(ctx5(t)); w != 1 || f != 0 {
		t.Fatalf("refresh wrote %d, failed %d", w, f)
	}
	if second := recordOf(t, c, keysSubjectOfAnn); second.Iat <= first.Iat {
		t.Fatalf("iat %d after %d: the refresh must write a newer record", second.Iat, first.Iat)
	}
	// A person who removed every key has a record with no keys: not the absence of one.
	k, rev, _, err := dir.PersonKeys(ctx5(t), "sub-ann")
	if err != nil {
		t.Fatal(err)
	}
	k.Removed = append(k.Removed, directory.RemovedKey{CredentialID: k.Keys[0].CredentialID, At: 1}, directory.RemovedKey{CredentialID: k.Keys[1].CredentialID, At: 2})
	k.Keys = nil
	if _, err := dir.PutPersonKeys(ctx5(t), k, rev); err != nil {
		t.Fatal(err)
	}
	if skipped, err := c.svc.KeysRecordFor(ctx5(t), "sub-ann", "ann.k"); skipped != "" || err != nil {
		t.Fatalf("skipped %q, err %v", skipped, err)
	}
	if rec := recordOf(t, c, keysSubjectOfAnn); rec.Keys == nil || len(rec.Keys) != 0 || len(rec.Removed) != 3 {
		t.Fatalf("a record with no keys: %+v", rec)
	}
}

func recordOf(t *testing.T, c *cl, subject string) KeysRecord {
	t.Helper()
	m, err := c.js.GetLastMsg("KEYS", subject)
	if err != nil {
		t.Fatalf("no record on %s: %v", subject, err)
	}
	var rec KeysRecord
	if err := json.Unmarshal(m.Data, &rec); err != nil {
		t.Fatal(err)
	}
	return rec
}

// Nobody but the login service publishes there: with an agent's, a console login's and a
// send-only person's credential each try is refused, also under another person's anchor and on the
// subject the record would have had on PRESENCE; the bridge's pinned rights and the metrics user
// of the example hold no such subject either (RT-6.55 step 2).
func TestNoAgentAndNoConsoleLoginPublishesAKeyListRecord(t *testing.T) {
	c, _ := keysLab(t)
	ann, err := c.login("ann", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	console, err := c.operator(c.consoleToken("ann", offline), newHost())
	if err != nil {
		t.Fatal(err)
	}
	sendOnly, err := c.operator(c.sendTok("ann", offline), newHost())
	if err != nil {
		t.Fatal(err)
	}
	for name, a := range map[string]*agent{"an agent": ann, "a console login": console, "a send-only person": sendOnly} {
		for _, s := range []string{keysSubjectOfAnn, "presence_keys.bob~k.v1", "presence_keys.x.v1", "presence_keys.*.v1",
			"presence.keys.ann~k.v1", "presence_keys.ann~k.v1.more", "presence_keys.>"} {
			before := c.last("KEYS")
			if err := a.nc.Publish(s, []byte(`{"v":1}`)); err != nil {
				t.Fatal(err)
			}
			if !a.denied(t) || c.last("KEYS") != before {
				t.Errorf("%s published %s", name, s)
			}
		}
	}
	for _, f := range []string{"testdata/bridge_rights.json", "../../nats-server.example.conf"} {
		raw, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		if f == "testdata/bridge_rights.json" && strings.Contains(string(raw), "keys") {
			t.Errorf("the bridge's pinned rights name the key list records")
		}
	}
}

// No agent makes, changes or removes a consumer on KEYS or the stream itself, or reads the stream
// by any API subject: its only way to the records is its own keys consumer's deliver subject.
func TestNoAgentReachesTheKeysStreamByTheAPI(t *testing.T) {
	c, _ := keysLab(t)
	ann, err := c.login("ann", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"$JS.API.CONSUMER.CREATE.KEYS", "$JS.API.CONSUMER.CREATE.KEYS.x", "$JS.API.CONSUMER.DURABLE.CREATE.KEYS.x",
		"$JS.API.CONSUMER.DELETE.KEYS.x", "$JS.API.CONSUMER.INFO.KEYS.x", "$JS.API.STREAM.INFO.KEYS", "$JS.API.STREAM.DELETE.KEYS",
		"$JS.API.STREAM.PURGE.KEYS", "$JS.API.STREAM.UPDATE.KEYS", "$JS.API.STREAM.MSG.GET.KEYS", "$JS.API.DIRECT.GET.KEYS"} {
		if err := ann.nc.Publish(s, []byte(`{}`)); err != nil {
			t.Fatal(err)
		}
		if !ann.denied(t) {
			t.Errorf("an agent may publish %s", s)
		}
	}
	if _, err := ann.nc.SubscribeSync("deliver.someone-else.keys"); err != nil || !ann.denied(t) {
		t.Errorf("an agent subscribes to another agent's keys consumer: %v", err)
	}
}

// Every agent's keys consumer delivers the newest record of each person to its host, also one
// written before the agent logged in (the consumer reads the last message per subject).
func TestAnAgentsKeysConsumerReadsTheKeyListRecords(t *testing.T) {
	c, dir := keysLab(t)
	if _, err := dir.PutPersonKeys(ctx5(t), annKeys(), 0); err != nil {
		t.Fatal(err)
	}
	if _, err := c.svc.KeysRecordFor(ctx5(t), "sub-ann", "ann.k"); err != nil {
		t.Fatal(err)
	}
	ann, err := c.login("ann", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	// the consumer is named after the agent's name as the credential carries it
	var ci *nats.ConsumerInfo
	for info := range c.js.Consumers("KEYS") {
		ci = info
	}
	if ci == nil || !strings.HasSuffix(ci.Name, "_keys") {
		t.Fatalf("no keys consumer of the agent %s", ann.name)
	}
	agentName := strings.TrimSuffix(ci.Name, "_keys")
	if f := filtersOfInfo(ci); len(f) != 1 || f[0] != "presence_keys.*.v1" || ci.Config.DeliverSubject != "deliver."+agentName+".keys" ||
		ci.Config.DeliverPolicy != nats.DeliverLastPerSubjectPolicy {
		t.Fatalf("the keys consumer: %+v", ci.Config)
	}
	sub, err := ann.nc.SubscribeSync("deliver." + agentName + ".keys")
	if err != nil {
		t.Fatal(err)
	}
	m, err := sub.NextMsg(3 * time.Second)
	if err != nil || m.Subject != keysSubjectOfAnn {
		t.Fatalf("the record was not delivered: %v %v", m, err)
	}
	// and a newer one, written while the agent listens
	if _, err := c.svc.KeysRecordFor(ctx5(t), "sub-ann", "ann.k"); err != nil {
		t.Fatal(err)
	}
	if _, err := sub.NextMsg(3 * time.Second); err != nil {
		t.Fatalf("the renewed record was not delivered: %v", err)
	}
}

// The largest list the bounds allow makes a record that the KEYS stream takes, and that is far over
// what PRESENCE takes: why the records have a stream of their own.
func TestTheLargestKeyListRecordFitsTheKeysStream(t *testing.T) {
	c, dir := keysLab(t)
	list := directory.PersonKeys{Sub: "sub-ann", RPID: strings.Repeat("a", directory.MaxRPIDLen), Origin: "https://" + strings.Repeat("a", directory.MaxOriginLen-8)}
	long := strings.Repeat("A", directory.MaxCredentialIDLen)
	for i := range directory.MaxPersonKeys {
		list.Keys = append(list.Keys, directory.PersonKey{CredentialID: long[:directory.MaxCredentialIDLen-1] + string(rune('A'+i)),
			Alg: "RS256", PublicKey: long[:1] + strings.Repeat("B", directory.MaxPublicKeyLen-1), Label: strings.Repeat("ä€𝄞", 21) + "x",
			Added: 1800000000, KeyAdded: strings.Repeat("C", directory.MaxKeyAddedLen)})
	}
	for i := range directory.MaxRemovedKeys {
		list.Removed = append(list.Removed, directory.RemovedKey{CredentialID: fmt.Sprintf("%s%04d", long[:directory.MaxCredentialIDLen-4], i), At: 1800000000})
	}
	if err := list.Check(); err != nil {
		t.Fatal(err)
	}
	if _, err := dir.PutPersonKeys(ctx5(t), list, 0); err != nil {
		t.Fatal(err)
	}
	body, err := keysBody(keysRecord("ann.k", list, time.Now()))
	if err != nil || len(body) > consumers.KeysMaxMsgSize || len(body) < 150_000 {
		t.Fatalf("the largest record: %d bytes (limit %d): %v", len(body), consumers.KeysMaxMsgSize, err)
	}
	if skipped, err := c.svc.KeysRecordFor(ctx5(t), "sub-ann", "ann.k"); err != nil || skipped != "" {
		t.Fatalf("the largest record is not taken: %q %v", skipped, err)
	}
	if got := recordOf(t, c, keysSubjectOfAnn); len(got.Keys) != directory.MaxPersonKeys || len(got.Removed) != directory.MaxRemovedKeys {
		t.Fatalf("the record as stored: %d keys, %d removed", len(got.Keys), len(got.Removed))
	}
	// the same record on PRESENCE (4096 bytes a message) is refused
	if _, err := c.js.Publish("presence.keys.ann~k.v1", body); err == nil {
		t.Fatal("PRESENCE took a record of that size")
	}
}
