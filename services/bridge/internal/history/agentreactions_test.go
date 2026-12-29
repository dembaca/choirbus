package history

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/bridge/internal/agentbots"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

const bridgeBot = "u-bridge"

// records is the bridge's real bucket on a server of the test's own.
func records(t *testing.T) *store.KV {
	t.Helper()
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
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.CreateBucket(context.Background(), js); err != nil {
		t.Fatal(err)
	}
	kv, err := store.Open(context.Background(), nc, "BUS_BRIDGE")
	if err != nil {
		t.Fatal(err)
	}
	return kv
}

func (r *rig) bot(uid, description string) {
	r.mm.users[uid] = map[string]any{"id": uid, "username": uid, "is_bot": true, "bot_description": description}
}

// eyesRig is a rig with the records wired, the shared bot and two agents' own bots.
func eyesRig(t *testing.T) (*rig, *store.KV) {
	t.Helper()
	r, kv := newRig(t), records(t)
	r.h.Reactions, r.h.BridgeBot = kv, bridgeBot
	r.bot(bridgeBot, "the bus bridge")
	r.bot("u-bot-a", agentbots.Marker+"agent-a")
	r.bot("u-bot-b", agentbots.Marker+"agent-b"+agentbots.SweptSuffix)
	r.bot("u-foreign", "a CI bot")
	return r, kv
}

func own(t *testing.T, kv *store.KV, home, post, emoji, agent string) {
	t.Helper()
	if err := kv.SetOwnReaction(context.Background(), home, "m"+post, emoji, agent, true); err != nil {
		t.Fatal(err)
	}
}

func counted(t *testing.T, kv *store.KV, home, post, emoji, sender string) {
	t.Helper()
	if _, err := kv.Reaction(context.Background(), home, "m"+post, emoji, sender, true); err != nil {
		t.Fatal(err)
	}
}

// read is the since read of ch, its posts by id.
func (r *rig) read(t *testing.T, ch string) map[string]answerPost {
	t.Helper()
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"since":%d}`, ch, r.now.Add(-time.Hour).UnixMilli()))
	if err != nil {
		t.Fatal(err)
	}
	out := map[string]answerPost{}
	for _, part := range results(t, replies) {
		for _, p := range part.Posts {
			out[p.ID] = p
		}
	}
	return out
}

// put adds posts to the channel.
func (r *rig) put(posts ...map[string]any) { r.mm.posts[cid] = append(r.mm.posts[cid], posts...) }

func named(p answerPost) []string {
	var out []string
	for _, a := range p.AgentReactions {
		out = append(out, fmt.Sprintf("%s:%s:%d", a.Agent, a.EmojiName, a.CreateAt))
	}
	return out
}

func TestAnOwnBotsEyesAreNamedOnlyWithTheirRecord(t *testing.T) {
	r, kv := eyesRig(t)
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, "u-bot-a", "eyes", at+1)
	reaction(p, "u-bot-b", "eyes", at+2)   // no record: the name alone counts nothing
	reaction(p, "u-foreign", "eyes", at+3) // not the bridge's bot
	r.put(p)
	own(t, kv, channel, pid(1), "eyes", "agent-a")
	own(t, kv, "elsewhere", pid(1), "eyes", "agent-b") // another home's record
	got := r.read(t, channel)[pid(1)]
	if want := []string{fmt.Sprintf("agent-a:eyes:%d", at+1)}; !reflect.DeepEqual(named(got), want) {
		t.Fatalf("agent_reactions = %v, want %v", named(got), want)
	}
	own(t, kv, channel, pid(1), "eyes", "agent-b") // a swept bot's description names it too
	got = r.read(t, channel)[pid(1)]
	if len(got.AgentReactions) != 2 || got.AgentReactions[1].Agent != "agent-b" {
		t.Fatalf("agent_reactions = %v", named(got))
	}
}

func TestTheSharedBotsEyesNameEverySenderButTheConsole(t *testing.T) {
	r, kv := eyesRig(t)
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, bridgeBot, "eyes", at+1)
	r.put(p)
	for _, s := range []string{"agent-c", "agent-d", "console sometoken"} {
		counted(t, kv, channel, pid(1), "eyes", s)
	}
	got := named(r.read(t, channel)[pid(1)])
	want := []string{fmt.Sprintf("agent-c:eyes:%d", at+1), fmt.Sprintf("agent-d:eyes:%d", at+1)}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("agent_reactions = %v, want %v", got, want)
	}
}

func TestOnlyEyesOnAPersonsPostAreNamed(t *testing.T) {
	r, kv := eyesRig(t)
	at := r.now.Add(-time.Minute).UnixMilli()
	other := post(pid(1), "u-alice", at)
	for _, e := range []string{"+1", "-1", "white_check_mark", "hourglass_flowing_sand"} {
		reaction(other, "u-bot-a", e, at+1)
		reaction(other, bridgeBot, e, at+1)
		own(t, kv, channel, pid(1), e, "agent-a")
		counted(t, kv, channel, pid(1), e, "agent-c")
	}
	bots := post(pid(2), "u-bot-a", at+10)
	reaction(bots, bridgeBot, "eyes", at+11)
	counted(t, kv, channel, pid(2), "eyes", "agent-c")
	r.put(other, bots)
	got := r.read(t, channel)
	for id, p := range got {
		if p.AgentReactions != nil {
			t.Errorf("%s: agent_reactions = %v", id, named(p))
		}
	}
}

// reactions is the same bytes with the records wired and without, and the field
// is left out when there is nothing to name.
func TestTheReactionsFieldIsUnchanged(t *testing.T) {
	r, kv := eyesRig(t)
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, "u-alice", "+1", at+1)
	reaction(p, "u-bot-a", "eyes", at+2)
	r.put(p, post(pid(2), "u-alice", at+5))
	own(t, kv, channel, pid(1), "eyes", "agent-a")
	raw := func() []map[string]json.RawMessage {
		replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"since":%d}`, channel, at-1))
		if err != nil {
			t.Fatal(err)
		}
		var body struct {
			Posts []map[string]json.RawMessage `json:"posts"`
		}
		if err := json.Unmarshal(replies[0].Result, &body); err != nil {
			t.Fatal(err)
		}
		return body.Posts
	}
	with := raw()
	r.h.Reactions = nil
	without := raw()
	if _, ok := with[0]["agent_reactions"]; !ok {
		t.Fatalf("no field: %s", with[0])
	}
	if _, ok := with[1]["agent_reactions"]; ok {
		t.Fatal("an empty field on a post nobody marked")
	}
	delete(with[0], "agent_reactions")
	if !reflect.DeepEqual(with, without) {
		t.Fatalf("with %s\nwithout %s", with, without)
	}
}

type failing struct{ calls int }

func (f *failing) OwnReaction(context.Context, string, string, string, string) (bool, error) {
	f.calls++
	return false, errors.New("no bucket")
}

func (f *failing) ReactionSenders(context.Context, string, string, string) ([]string, error) {
	f.calls++
	return nil, errors.New("no bucket")
}

func TestALookupErrorLeavesTheFieldOut(t *testing.T) {
	r, _ := eyesRig(t)
	f := &failing{}
	r.h.Reactions = f
	at := r.now.Add(-time.Minute).UnixMilli()
	for i := 1; i <= 3; i++ {
		p := post(pid(i), "u-alice", at+int64(i))
		reaction(p, "u-bot-a", "eyes", at+10)
		r.put(p)
	}
	got := r.read(t, channel)
	if len(got) != 3 || got[pid(1)].AgentReactions != nil {
		t.Fatalf("posts = %v", got)
	}
	if f.calls != 1 {
		t.Fatalf("%d lookups after the first failed", f.calls)
	}
}

// A post nobody's bot marked 👀 costs no record read.
func TestNoEyesNoRecordRead(t *testing.T) {
	r, _ := eyesRig(t)
	f := &failing{}
	r.h.Reactions = f
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, "u-alice", "eyes", at+1) // a person's
	reaction(p, "u-bot-a", "+1", at+2)
	r.put(p)
	r.read(t, channel)
	if f.calls != 0 {
		t.Fatalf("%d record reads", f.calls)
	}
}

// The record's home is the channel read: a guest channel's or the lobby's
// reaction is mirrored as that channel's home (BUS.ch.<channel>.<agent>).
func TestTheRecordsHomeIsTheChannelRead(t *testing.T) {
	r, kv := eyesRig(t)
	const lobby = "lobby"
	r.mm.channels[lobby] = cid
	r.snap.ObservedMember(lobby, agent, r.now, 1)
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, "u-bot-a", "eyes", at+1)
	r.put(p)
	own(t, kv, channel, pid(1), "eyes", "agent-a")
	if got := r.read(t, lobby)[pid(1)]; got.AgentReactions != nil {
		t.Fatalf("the home's record counted in the lobby: %v", named(got))
	}
	own(t, kv, lobby, pid(1), "eyes", "agent-a")
	if got := r.read(t, lobby)[pid(1)]; len(got.AgentReactions) != 1 {
		t.Fatalf("agent_reactions = %v", named(got))
	}
}

func TestAThreadReadNamesTheEyesToo(t *testing.T) {
	r, kv := eyesRig(t)
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, "u-bot-a", "eyes", at+1)
	r.mm.threads[pid(1)] = []map[string]any{p}
	own(t, kv, channel, pid(1), "eyes", "agent-a")
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"thread":%q}`, channel, pid(1)))
	if err != nil {
		t.Fatal(err)
	}
	if got := results(t, replies)[0].Posts; len(got) != 1 || len(got[0].AgentReactions) != 1 {
		t.Fatalf("posts = %v", got)
	}
}

var updateBridgeRecords = flag.Bool("update-bridge-records", false, "rewrite mcp/tests/testdata/bridge_records/*.json")

// The answer the MCP server's older-host rows read
// (mcp/tests/test_history_agent_reactions_older_hosts.py) is what this bridge
// writes.
func TestTheAnswerWithAgentReactionsIsTheHostFixture(t *testing.T) {
	r, kv := eyesRig(t)
	const hashName = "bbbbbbbbbbbbbbbbbbbbbbbbb"
	r.bot("u-bot-h", agentbots.Marker+hashName)
	r.now = time.Unix(1_800_000_000, 0)
	r.ppl.recs["u-alice"] = inbound.Account{Account: "u-alice", Anchor: "alice", Name: "Alice", Approver: true,
		TokenIat: 10, Iat: 1_799_999_900, Exp: 1_800_000_600}
	at := r.now.Add(-time.Minute).UnixMilli()
	p := post(pid(1), "u-alice", at)
	reaction(p, "u-alice", "+1", at+1)
	reaction(p, "u-bot-h", "eyes", at+2)
	r.put(p)
	own(t, kv, channel, pid(1), "eyes", hashName)
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"since":%d}`, channel, at-1))
	if err != nil || len(replies) != 1 {
		t.Fatal(replies, err)
	}
	path := filepath.Join("..", "..", "..", "..", "mcp", "tests", "testdata", "bridge_records",
		"history_agent_reactions.json")
	got := append(bytes.Clone(replies[0].Result), '\n')
	if *updateBridgeRecords {
		if err := os.WriteFile(path, got, 0o644); err != nil {
			t.Fatal(err)
		}
		return
	}
	if want, err := os.ReadFile(path); err != nil || !bytes.Equal(got, want) {
		t.Fatalf("%s: %v (rerun with -update-bridge-records, then the MCP rows with the tags)\n got  %s\n want %s",
			path, err, got, want)
	}
}

// eyed adds n person's posts, oldest first, each with agent-a's 👀 and record.
func eyed(t *testing.T, r *rig, kv *store.KV, n int) {
	t.Helper()
	at := r.now.Add(-time.Minute).UnixMilli()
	for i := 1; i <= n; i++ {
		p := post(pid(i), "u-alice", at+int64(i))
		reaction(p, "u-bot-a", "eyes", at+10)
		r.put(p)
		own(t, kv, channel, pid(i), "eyes", "agent-a")
	}
}

// once answers one lookup and fails every later one.
type once struct {
	ReactionRecords
	calls int
}

func (o *once) OwnReaction(ctx context.Context, home, ref, emoji, sender string) (bool, error) {
	if o.calls++; o.calls > 1 {
		return false, errors.New("no more")
	}
	return o.ReactionRecords.OwnReaction(ctx, home, ref, emoji, sender)
}

// Where the lookups end early, the newest posts are the ones named.
func TestTheNewestPostsAreNamedFirst(t *testing.T) {
	r, kv := eyesRig(t)
	eyed(t, r, kv, 3)
	r.h.Reactions = &once{ReactionRecords: kv}
	got := r.read(t, channel)
	for i, want := range map[int]int{1: 0, 2: 0, 3: 1} {
		if n := len(got[pid(i)].AgentReactions); n != want {
			t.Errorf("post %d: %d agents, want %d", i, n, want)
		}
	}
}

// stuck answers no lookup until the read gives up on it.
type stuck struct{ ReactionRecords }

func (stuck) OwnReaction(ctx context.Context, _, _, _, _ string) (bool, error) {
	<-ctx.Done()
	return false, ctx.Err()
}

// The host reads a thread or its reactions for 3 s in all (opencall.READ_SEC):
// the names take a small part of that.
func TestRecordsThatDoNotAnswerCostTheReadUnderASecond(t *testing.T) {
	r, kv := eyesRig(t)
	eyed(t, r, kv, 1)
	r.h.Reactions = stuck{kv}
	began := time.Now()
	got := r.read(t, channel)
	if took := time.Since(began); took > 1500*time.Millisecond {
		t.Fatalf("the read took %s", took)
	}
	if len(got) != 1 || got[pid(1)].AgentReactions != nil {
		t.Fatalf("posts = %v", got)
	}
}
