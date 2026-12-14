package callout

import (
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// bridgeConn starts a server from the example configuration with one more user in the
// login service's account that holds exactly the bridge's rights (bridgePermissions; the
// real bridge gets them from the callout), and connects it. #247.
func bridgeConn(t *testing.T, extraDeny ...string) (svc, bridge *nats.Conn, bridgeErrs chan error) {
	t.Helper()
	opts, k := exampleConfig(t)
	var acc *server.Account
	for _, u := range opts.Nkeys {
		if u.Nkey == k.jsPub {
			acc = u.Account
		}
	}
	if acc == nil {
		t.Fatal("the example has no JetStream user")
	}
	p := Subjects{Prefix: "bus", Presence: "presence", Stats: "stats", Req: "req", Goals: "goals"}.bridgePermissions([]string{"home"})
	opts.Nkeys = append(opts.Nkeys, &server.NkeyUser{Nkey: k.bridgePub, Account: acc, Permissions: &server.Permissions{
		Publish:   &server.SubjectPermission{Allow: p.Pub.Allow, Deny: append(append([]string{}, p.Pub.Deny...), extraDeny...)},
		Subscribe: &server.SubjectPermission{Allow: p.Sub.Allow, Deny: p.Sub.Deny},
	}})
	opts.AuthCallout.AuthUsers = append(opts.AuthCallout.AuthUsers, k.bridgePub) // not through the callout
	svc, _ = startExample(t, opts, k)
	bridgeErrs = make(chan error, 64)
	bridge, err := nats.Connect(svc.ConnectedUrl(), nats.RootCAs(k.certFile), nats.TLSHandshakeFirst(),
		nats.Nkey(k.bridgePub, func(nonce []byte) ([]byte, error) { return k.bridgeUser.Sign(nonce) }),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) { bridgeErrs <- err }))
	if err != nil {
		t.Fatalf("the bridge cannot connect: %v", err)
	}
	t.Cleanup(bridge.Close)
	return svc, bridge, bridgeErrs
}

// #247: the bridge holds $JS.API.STREAM.MSG.GET on its own buckets, and the server sends the
// answer to the reply subject the requester names without checking it against the requester's
// publish rights. So the bridge can make the server write an API answer onto a subject it may
// not publish on, a directory key among them, and a deny of that subject does not stop it. This
// pins what the server does today (the evidence, RISK-36) and that the login service then reads
// no record there. It flips, and goes, when the bridge gets an account of its own (the reply
// subject is then rewritten into that account).
func TestTheBridgeMakesTheServerAnswerOntoASubjectItMayNotPublishOn(t *testing.T) {
	for name, deny := range map[string][]string{"no deny": nil, "a deny of the directory": {"$KV.BUS_DIRECTORY.>", "bus.ans.>"}} {
		t.Run(name, func(t *testing.T) {
			svc, bridge, errs := bridgeConn(t, deny...)
			njs, err := jetstream.New(svc)
			if err != nil {
				t.Fatal(err)
			}
			dir, err := directory.Open(ctx5(t), njs, "", false)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "real", Owner: "sub-x", Members: []string{"sub-x"}}, 0); err != nil {
				t.Fatal(err)
			}
			if _, err := njs.CreateKeyValue(ctx5(t), jetstream.KeyValueConfig{Bucket: "BUS_BRIDGE"}); err != nil {
				t.Fatalf("BUS_BRIDGE: %v", err)
			}
			// only the bridge writes its bucket (its credential's right)
			if err := bridge.Publish("$KV.BUS_BRIDGE.k", []byte("v")); err != nil {
				t.Fatal(err)
			}
			if err := bridge.Flush(); err != nil {
				t.Fatal(err)
			}
			time.Sleep(200 * time.Millisecond)
			// the bridge may not publish on the directory's key ...
			if err := bridge.Publish("$KV.BUS_DIRECTORY.ch.real", []byte("{}")); err != nil {
				t.Fatal(err) // the client does not know; the server refuses and says so asynchronously
			}
			_ = bridge.Flush()
			select {
			case err := <-errs:
				if !strings.Contains(err.Error(), "Permissions Violation") {
					t.Fatalf("a refusal of another kind: %v", err)
				}
			case <-time.After(2 * time.Second):
				t.Fatal("the server did not refuse the bridge's own write on the directory's key")
			}
			// ... but the server's answer to its request lands there
			if err := bridge.PublishRequest("$JS.API.STREAM.MSG.GET.KV_BUS_BRIDGE", "$KV.BUS_DIRECTORY.ch.real",
				[]byte(`{"last_by_subj":"$KV.BUS_BRIDGE.k"}`)); err != nil {
				t.Fatal(err)
			}
			_ = bridge.Flush()
			time.Sleep(500 * time.Millisecond)
			kv, err := njs.KeyValue(ctx5(t), directory.DefaultBucket)
			if err != nil {
				t.Fatal(err)
			}
			e, err := kv.Get(ctx5(t), "ch.real")
			if err != nil || !strings.Contains(string(e.Value()), "stream_msg_get_response") {
				t.Fatalf("the answer did not land on the directory's key (the server now checks reply subjects? then this test goes): %v", err)
			}
			// the login service reads no record there, no channel with an empty owner
			if _, _, ok, err := dir.Channel(ctx5(t), "real"); !errors.Is(err, directory.ErrNotRecord) || ok {
				t.Fatalf("the overwritten channel reads as ok %v, %v", ok, err)
			}
			// the rights it does not hold stay refused: a direct get, a get on the directory's or PRESENCE's stream
			for _, subj := range []string{"$JS.API.STREAM.MSG.GET.KV_BUS_DIRECTORY", "$JS.API.DIRECT.GET.KV_BUS_BRIDGE.$KV.BUS_BRIDGE.k", "$JS.API.STREAM.MSG.GET.PRESENCE"} {
				if m, err := bridge.Request(subj, []byte(`{"last_by_subj":"x"}`), time.Second); err == nil {
					t.Errorf("%s answered the bridge: %s", subj, m.Data)
				}
			}
		})
	}
}
