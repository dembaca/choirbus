package main

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"sync"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/bridge/internal/agentbots"
	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// RT-6.67 step 11: with the agents' own bots, the admin token and both buckets the
// wiring runs the kind "persondm" (the request table answers it through the
// person-DM handler, here with its coded refusal) and the signal names piece 15;
// without the buckets neither. The reader shares the prompts' Teller over the seen
// bucket.
func TestRT667TheReplyIsWiredAndAnswersThroughTheRequestTable(t *testing.T) {
	srv, err := natsserver.NewServer(&natsserver.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	ctx := context.Background()
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.CreateBucket(ctx, js); err != nil {
		t.Fatal(err)
	}
	if err := store.CreateSeenBucket(ctx, js); err != nil {
		t.Fatal(err)
	}
	kv, err := store.Open(ctx, nc, "BUS_BRIDGE")
	if err != nil {
		t.Fatal(err)
	}
	seen, err := store.OpenSeen(ctx, nc, "BUS_BRIDGE_SEEN")
	if err != nil {
		t.Fatal(err)
	}
	cfg := lab("admin-token")
	cfg.ReqPrefix = "req" // one subject token, as the bridge runs it
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	client := mm.New("http://127.0.0.1:1", "x")
	set := homes.Fixed("home")
	snapshot := presence.New()
	claims := newClaims(cfg, snapshot)
	attests := &presence.Attestations{Now: snapshot.ServerNow}
	bots := &agentbots.Bots{}
	agentStatus := newAgentStatus(cfg, set, log, client, bots, snapshot, claims, attests)
	var wg sync.WaitGroup
	wctx, cancel := context.WithCancel(ctx)
	deps := requestDeps{cfg: cfg, log: log, nc: nc, set: set, client: client,
		accounts: &inbound.Accounts{Log: log, Deliver: cfg.Deliver + ".identity", Stream: "PRESENCE"},
		attests:  attests, snapshot: snapshot, claims: claims, copies: &mirror.Copies{}, bots: bots,
		agentStatus: agentStatus, wg: &wg, kv: kv, seen: seen}
	rw := wireRequests(wctx, deps)
	t.Cleanup(func() { cancel(); wg.Wait() })
	if !rw.personDMs || rw.rq.Handlers["persondm"] == nil || rw.personDM == nil || rw.personDM.Prompts == nil {
		t.Fatalf("not wired: %+v %v", rw, pieces(rw))
	}
	if rw.personDM.Edited == nil || rw.personDM.Edited.Told == nil {
		// RT-6.13 step 7, RT-6.67 step 7: the reader and the prompts' poll share the
		// line on an edited yes, its key in the seen bucket
		t.Fatal("the reader has no Teller over the seen bucket")
	}
	if perm, ok := rw.personDM.Claims.(*permission.Handler); !ok || perm.Judged == nil {
		// RT-6.67 step 7: an answer the poll carried is judged for the reader in the
		// seen bucket, so an edit of it after a restart gets no line either
		t.Fatal("the prompts' poll notes no carried answer for the reader")
	}
	var in inbound.Bridge
	rw.signalPieces(&in)
	if !in.PersonDMReplies {
		t.Fatal("the signal does not name piece 15")
	}
	// through the request table: the subject's agent, the handler's coded answer
	sub, err := nc.SubscribeSync("deliver.agent-a.req.>")
	if err != nil {
		t.Fatal(err)
	}
	payload, _ := json.Marshal(map[string]any{"op": "reply", "to": "alice", "text": "hi", "root": ""})
	body, _ := json.Marshal(requests.Request{V: 1, Request: "0123456789abcdef", Kind: "persondm", Payload: payload})
	var a requests.Answer
	waitUntil(t, "the answer", func() bool {
		if err := nc.Publish(cfg.ReqPrefix+".persondm.agent-a", body); err != nil {
			t.Fatal(err)
		}
		m, err := sub.NextMsg(500 * time.Millisecond)
		return err == nil && json.Unmarshal(m.Data, &a) == nil
	})
	if a.Kind != "persondm" || a.Error == "" || a.Code == "" {
		t.Fatalf("the answer %+v", a)
	}
	// without the buckets: no reader, no reply piece, no piece 15
	plain, stop := wired(t, cfg, &agentbots.Bots{})
	defer stop()
	var in2 inbound.Bridge
	plain.signalPieces(&in2)
	if plain.personDMs || plain.rq.Handlers["persondm"] != nil || in2.PersonDMReplies {
		t.Fatalf("wired without the buckets: %v", pieces(plain))
	}
}
