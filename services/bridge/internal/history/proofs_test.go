package history

import (
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// bridgeBot is the bridge bot's own Mattermost id in these tests.
const bridgeBot = "u-bridge"

// proofRig is a rig with the id map and a thread of the ask n1:home:7: its copy
// under an agent's bot (the root), an agent's reply copied under the bridge's
// bot (n1:home:9), a note line of the bridge about the ask, and a post of
// another bot that carries the ask's nats_id.
func proofRig(t *testing.T) (*rig, copies) {
	t.Helper()
	r := newRig(t)
	r.mm.users[bridgeBot] = map[string]any{"id": bridgeBot, "username": "bridge", "is_bot": true}
	r.mm.users["u-other"] = map[string]any{"id": "u-other", "username": "other", "is_bot": true}
	at := r.now.Add(-time.Hour).UnixMilli()
	root := copyOf(post("root", "u-bot", at), "n1:home:7")
	shared := copyOf(post("shared", bridgeBot, at+1), "n1:home:9")
	shared["root_id"] = "root"
	note := post("note", bridgeBot, at+2)
	note["root_id"], note["props"] = "root", map[string]any{"cb_nats_id": "n1:home:7"}
	forged := copyOf(post("forged", "u-other", at+3), "n1:home:7")
	forged["root_id"] = "root"
	r.mm.threads["root"] = []map[string]any{root, shared, note, forged}
	c := copies{"home.7": {ID: "root", Sender: "agent-a", At: 1700000000123456789},
		"home.9": {ID: "shared", RootID: "root", Sender: "agent-b", At: 1700000001000000000}}
	r.h.Copies, r.h.PropsPrefix, r.h.BridgeBot = c, "cb_", bridgeBot
	return r, c
}

// thread reads the proof rig's thread and returns its one part.
func (r *rig) thread(t *testing.T) result {
	t.Helper()
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"thread":"root"}`, channel))
	if err != nil {
		t.Fatal(err)
	}
	parts := results(t, replies)
	if len(parts) != 1 {
		t.Fatalf("parts: %+v", parts)
	}
	return parts[0]
}

// ADR-046, RT-6.42 step 11: only the post the id map names for a sequence is in
// copies, with the entry's sender and time; a post that carries the prop and that
// the map does not name is not, and one of the bridge's own bot is in notes.
func TestOnlyThePostTheMapNamesIsACopy(t *testing.T) {
	r, _ := proofRig(t)
	got := r.thread(t)
	want := map[string]answerCopy{
		"root":   {Of: "n1:home:7", Sender: "agent-a", At: 1700000000123456789},
		"shared": {Of: "n1:home:9", Sender: "agent-b", At: 1700000001000000000},
	}
	if len(got.Copies) != len(want) || got.Copies["root"] != want["root"] || got.Copies["shared"] != want["shared"] {
		t.Fatalf("copies: %+v", got.Copies)
	}
	if len(got.Notes) != 1 || got.Notes["note"] != "n1:home:7" {
		t.Fatalf("notes: %+v", got.Notes)
	}
}

// ADR-046: the prop only picks the entry. An entry that names another post, a
// reaction's entry, an entry without an id and no entry at all prove no copy.
func TestAPostTheMapDoesNotNameIsNoCopy(t *testing.T) {
	for name, entry := range map[string]*mirror.Post{
		"another post": {ID: "elsewhere", Sender: "agent-a", At: 5},
		"a reaction":   {ID: "root", Reaction: true},
		"no id":        {Sender: "agent-a", At: 5},
		"no entry":     nil,
	} {
		r, c := proofRig(t)
		delete(c, "home.7")
		if entry != nil {
			c["home.7"] = *entry
		}
		got := r.thread(t)
		if _, ok := got.Copies["root"]; ok || got.Copies == nil {
			t.Fatalf("%s: copies %+v", name, got.Copies)
		}
		if _, ok := got.Notes["root"]; ok {
			t.Fatalf("%s: an agent's bot's post is no note: %+v", name, got.Notes)
		}
	}
}

// ADR-046: a copy under the bridge's own bot that the map no longer names (a
// reset stream gave its sequence to another post) carries shown_as, as every
// copy does, and is no note; a post of another channel's bus id is neither.
func TestAnOlderCopyUnderTheBridgesBotIsNoNote(t *testing.T) {
	r, c := proofRig(t)
	c["home.9"] = mirror.Post{ID: "newer", Sender: "agent-b", At: 7}
	elsewhere := post("elsewhere", bridgeBot, r.now.UnixMilli())
	elsewhere["root_id"], elsewhere["props"] = "root", map[string]any{"cb_nats_id": "n1:other:7"}
	r.mm.threads["root"] = append(r.mm.threads["root"], elsewhere)
	got := r.thread(t)
	if _, ok := got.Copies["shared"]; ok {
		t.Fatalf("copies: %+v", got.Copies)
	}
	if len(got.Notes) != 1 || got.Notes["note"] != "n1:home:7" {
		t.Fatalf("notes: %+v", got.Notes)
	}
}

// An entry from before 0.134.0 names its copy without a sender and a time: the
// answer says so, and a host takes no proof from it (ADR-046).
func TestAnEntryFromBeforeTheFieldsNamesNoSender(t *testing.T) {
	r, c := proofRig(t)
	c["home.7"] = mirror.Post{ID: "root"}
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"thread":"root"}`, channel))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(replies[0].Result, []byte(`"root":{"of":"n1:home:7","sender":""}`)) {
		t.Fatalf("the entry: %s", replies[0].Result)
	}
}

// failing is an id map that cannot be read.
type failing struct{}

func (failing) Post(context.Context, string, uint64) (mirror.Post, bool, error) {
	return mirror.Post{}, false, errors.New("down")
}

// ADR-046: without the id map the answer carries neither key, so a host goes by
// the bots' records as before; with it copies is answered even when empty, and a
// map that cannot be read names nothing and loses no post.
func TestTheKeysTellABridgeThatProvesItsCopies(t *testing.T) {
	r, _ := proofRig(t)
	r.h.Copies = nil
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"thread":"root"}`, channel))
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(replies[0].Result, []byte(`"copies"`)) || bytes.Contains(replies[0].Result, []byte(`"notes"`)) {
		t.Fatalf("no map, yet: %s", replies[0].Result)
	}
	r.h.Copies = failing{}
	replies, err = r.ask(t, fmt.Sprintf(`{"channel":%q,"thread":"root"}`, channel))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(replies[0].Result, []byte(`"copies":{}`)) || bytes.Contains(replies[0].Result, []byte(`"notes"`)) {
		t.Fatalf("an unread map: %s", replies[0].Result)
	}
	if got := results(t, replies)[0].Posts; len(got) != 4 {
		t.Fatalf("posts: %+v", got)
	}
}

// ADR-046: each part names the copies and notes of its own posts only.
func TestEachPartNamesItsOwnPosts(t *testing.T) {
	r, c := proofRig(t)
	base := r.now.Add(-time.Hour).UnixMilli()
	var posts []map[string]any
	for i := 0; i < 3; i++ {
		p := copyOf(post(pid(i), "u-bot", base+int64(i)), fmt.Sprintf("n1:home:%d", 20+i))
		p["message"] = strings.Repeat("x", maxPartBytes/2)
		c[fmt.Sprintf("home.%d", 20+i)] = mirror.Post{ID: pid(i), Sender: "agent-a", At: int64(i + 1)}
		posts = append(posts, p)
	}
	r.mm.posts[cid] = posts
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"since":%d}`, channel, base-1))
	if err != nil {
		t.Fatal(err)
	}
	parts := results(t, replies)
	if len(parts) < 2 {
		t.Fatalf("parts: %d", len(parts))
	}
	seen := 0
	for _, part := range parts {
		if len(part.Copies) != len(part.Posts) {
			t.Fatalf("a part's copies %+v for %d posts", part.Copies, len(part.Posts))
		}
		for _, p := range part.Posts {
			if _, ok := part.Copies[p.ID]; !ok {
				t.Fatalf("the part does not name its post %s: %+v", p.ID, part.Copies)
			}
			seen++
		}
	}
	if seen != 3 {
		t.Fatalf("posts named: %d", seen)
	}
}

// What a part says of its posts counts into the part's size: four small posts
// whose lines in copies together pass one part's bytes go out in more than one.
func TestTheWordsOnAPostCountIntoItsPartsSize(t *testing.T) {
	r, c := proofRig(t)
	base := r.now.Add(-time.Hour).UnixMilli()
	var posts []map[string]any
	for i := 0; i < 4; i++ {
		posts = append(posts, copyOf(post(pid(i), "u-bot", base+int64(i)), fmt.Sprintf("n1:home:%d", 40+i)))
		c[fmt.Sprintf("home.%d", 40+i)] = mirror.Post{ID: pid(i), Sender: strings.Repeat("s", maxPartBytes/3), At: 1}
	}
	r.mm.posts[cid] = posts
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"since":%d}`, channel, base-1))
	if err != nil {
		t.Fatal(err)
	}
	parts := results(t, replies)
	if len(parts) < 2 {
		t.Fatalf("parts: %d", len(parts))
	}
	for _, part := range parts {
		if len(part.Posts) > 2 || len(part.Copies) != len(part.Posts) {
			t.Fatalf("a part of %d posts with %d copies", len(part.Posts), len(part.Copies))
		}
	}
}

// The history answer's result with copies and notes as a host reads it (ADR-046,
// #566): the bytes the handler answers are the fixture the MCP server's rows run
// through the readers of today and of the older hosts.
func TestTheHistoryAnswerIsTheHostFixture(t *testing.T) {
	r := newRig(t)
	const (
		ask, shared, note, reply = "pst0000000000000000000000a", "pst0000000000000000000000b",
			"pst0000000000000000000000c", "pst0000000000000000000000d"
		agentBot, person = "usr0000000000000000000000a", "usr0000000000000000000000p"
		bridge           = "usr0000000000000000000000b"
	)
	r.mm.users[agentBot] = map[string]any{"id": agentBot, "username": "cb-agent-a", "is_bot": true}
	r.mm.users[bridge] = map[string]any{"id": bridge, "username": "bridge", "is_bot": true}
	r.h.People = people{anchors: map[string]string{person: "alice"},
		recs: map[string]inbound.Account{person: {Account: person, Anchor: "alice", Name: "Alice",
			Approver: true, TokenIat: 10, Iat: 1700000100, Exp: 1700000400}}}
	fixed := func(id, user string, createAt int64, text string) map[string]any {
		p := post(id, user, createAt)
		p["message"] = text
		return p
	}
	root := fixed(ask, agentBot, 1700000000200, "May I merge the branch?")
	root["props"] = map[string]any{"cb_nats_id": "n1:home:7", "cb_shown_as": "agent-a"}
	second := fixed(shared, bridge, 1700000001300, "agent-b: I reviewed it.")
	second["root_id"], second["props"] = ask, map[string]any{"cb_nats_id": "n1:home:9", "cb_shown_as": "agent-b"}
	line := fixed(note, bridge, 1700000002000, "Alice answered in the console: yes")
	line["root_id"], line["props"] = ask, map[string]any{"cb_nats_id": "n1:home:7"}
	answer := fixed(reply, person, 1700000003000, "Yes, go ahead.")
	answer["root_id"] = ask
	r.mm.threads[ask] = []map[string]any{root, second, line, answer}
	r.h.Copies = copies{"home.7": {ID: ask, Asker: "agent-a", Sender: "q7k2m7x4p3r5t6v2w3y4z5a6b", At: 1700000000123456789},
		"home.9": {ID: shared, RootID: ask, Sender: "b6a5z4y3w2v6t5r3p4x7m2k7q", At: 1700000001000000000}}
	r.h.PropsPrefix, r.h.BridgeBot = "cb_", bridge
	replies, err := r.ask(t, fmt.Sprintf(`{"channel":%q,"thread":%q}`, channel, ask))
	if err != nil {
		t.Fatal(err)
	}
	if len(replies) != 1 {
		t.Fatalf("parts: %d", len(replies))
	}
	checkBridgeRecord(t, "history_answer_copies.json", replies[0].Result)
}

// updateBridgeRecords rewrites this package's host fixture from the code (#566),
// the one way it changes; without it the committed file is the contract the MCP
// server's rows read (mcp/tests/test_bridge_records_older_hosts.py).
var updateBridgeRecords = flag.Bool("update-bridge-records", false, "rewrite mcp/tests/testdata/bridge_records/*.json")

// bridgeRecordsDir is where the MCP server's tests read the fixtures.
var bridgeRecordsDir = filepath.Join("..", "..", "..", "..", "mcp", "tests", "testdata", "bridge_records")

// checkBridgeRecord compares what the bridge wrote with the fixture, or rewrites
// the fixture under -update-bridge-records.
func checkBridgeRecord(t *testing.T, name string, got []byte) {
	t.Helper()
	path := filepath.Join(bridgeRecordsDir, name)
	if *updateBridgeRecords {
		if err := os.MkdirAll(bridgeRecordsDir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, append(bytes.Clone(got), '\n'), 0o644); err != nil {
			t.Fatal(err)
		}
		return
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%s: %v (rerun with -update-bridge-records)", path, err)
	}
	if w := strings.TrimSpace(string(want)); w != string(got) {
		t.Fatalf("%s is not what the bridge writes; a host reads it (#566): rerun with "+
			"-update-bridge-records, then the MCP rows with the tags\n got  %s\n want %s", path, got, w)
	}
}
