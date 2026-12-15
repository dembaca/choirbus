package callout

// The key list record (RT-6.55 steps 2 and 3): its bytes, who writes it and when, and who may not.
// Through the real server where a right is tried.

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// offline gives the console's token the realm role a console login needs once the directory is the
// anchors' source.
func offline(m jwt.MapClaims) { m["realm_access"] = map[string]any{"roles": []any{"offline_access"}} }

const keysSubjectOfAnn = "presence.keys.ann~k.v1"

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
	if _, err := c.js.GetLastMsg("PRESENCE", keysSubjectOfAnn); err == nil {
		t.Fatal("a record was written for a person with no key list")
	}
	if _, err := dir.PutPersonKeys(ctx5(t), annKeys(), 0); err != nil {
		t.Fatal(err)
	}
	if _, err := c.operator(c.consoleToken("ann", offline), newHost()); err != nil {
		t.Fatal(err)
	}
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
	m, err := c.js.GetLastMsg("PRESENCE", subject)
	if err != nil {
		t.Fatalf("no record on %s: %v", subject, err)
	}
	var rec KeysRecord
	if err := json.Unmarshal(m.Data, &rec); err != nil {
		t.Fatal(err)
	}
	return rec
}

// Nobody but the login service publishes there: with an agent's, a console login's and an
// operator's credential, each try is refused, also under another person's anchor.
func TestNoAgentAndNoConsoleLoginPublishesAKeyListRecord(t *testing.T) {
	c, _ := keysLab(t)
	agentKey := newHost()
	ann, err := c.login("ann", agentKey, Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	console, err := c.operator(c.consoleToken("ann", offline), newHost())
	if err != nil {
		t.Fatal(err)
	}
	for name, a := range map[string]*agent{"an agent": ann, "a console login": console} {
		for _, s := range []string{keysSubjectOfAnn, "presence.keys.bob~k.v1", "presence.keys.x.v1", "presence.keys.*.v1"} {
			before := c.last("PRESENCE")
			if err := a.nc.Publish(s, []byte(`{"v":1}`)); err != nil {
				t.Fatal(err)
			}
			if !a.denied(t) || c.last("PRESENCE") != before {
				t.Errorf("%s published %s", name, s)
			}
		}
	}
}

// Every agent's presence consumer delivers the record to its host, beside the anchor records.
func TestAnAgentsPresenceConsumerReadsTheKeyListRecords(t *testing.T) {
	c, _ := keysLab(t)
	ann, err := c.login("ann", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	// the consumer is named after the agent's name, which the directory's anchor decides
	var ci *nats.ConsumerInfo
	for info := range c.js.Consumers("PRESENCE") {
		if strings.HasSuffix(info.Name, "_presence") {
			ci = info
		}
	}
	if ci == nil {
		t.Fatalf("no presence consumer of ann's agent (%s)", ann.name)
	}
	if f := filtersOfInfo(ci); !slices.Contains(f, "presence.keys.*.v1") {
		t.Fatalf("presence filters lack presence.keys.*.v1: %v", f)
	}
}
