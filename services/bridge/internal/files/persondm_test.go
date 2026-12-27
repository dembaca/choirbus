package files

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// dmNotes is the person-DM reader's file marks for the test (store.KV.DMFile).
type dmNotes map[string]store.DMFileMark

func (d dmNotes) DMFile(_ context.Context, post string) (store.DMFileMark, bool, error) {
	v, ok := d[post]
	return v, ok, nil
}

type readerBot struct{ c *mm.Client }

func (r readerBot) Reader(context.Context, string) (*mm.Client, error) { return r.c, nil }

const dmChannel = "dmchan00000000000000000001"

func dmGet(id string) string { return `{"op":"get","id":"` + id + `","dm":true}` }

// RT-6.67 step 10: a file of a person's DM to the agent's own bot is served only
// when its post carries the person-DM reader's mark for this agent and that DM,
// younger than store.DMFileKeep: still after an hour (the seen keys are gone by
// then), refused after 14 days, without a mark, for another agent or DM; and a
// DM get names no channel.
func TestRT667DMFileOnlyForACarriedPost(t *testing.T) {
	r := newRig(t)
	r.mm.file(t, fileID, "notes.txt", "txt", "text/plain", 5, false, []byte("hello"))
	r.mm.posts[postID]["channel_id"] = dmChannel
	notes := dmNotes{}
	r.h.DMs, r.h.DMBots = notes, readerBot{r.mm.client()}
	carried := r.now.Add(-2 * time.Hour)

	if _, err := r.ask(t, dmGet(fileID)); err == nil || !strings.Contains(err.Error(), "no direct message carried") {
		t.Fatalf("a file on a post without a mark was served: %v", err)
	}
	notes[postID] = store.DMFileMark{Agent: "other-agent", Channel: dmChannel, At: carried}
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("a file carried to another agent was served")
	}
	notes[postID] = store.DMFileMark{Agent: agent, Channel: "dmchan00000000000000000002", At: carried}
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("a file of another DM was served")
	}
	notes[postID] = store.DMFileMark{Agent: agent, Channel: dmChannel, At: carried}
	replies, err := r.ask(t, dmGet(fileID))
	if err != nil || len(replies) < 2 || string(theData(t, replies)) != "hello" {
		t.Fatalf("the carried post's file two hours on: %v %d", err, len(replies))
	}
	notes[postID] = store.DMFileMark{Agent: agent, Channel: dmChannel, At: r.now.Add(-store.DMFileKeep)}
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("a file served 14 days after its carry")
	}
	if _, err := r.ask(t, `{"op":"get","id":"`+fileID+`","dm":true,"channel":"home"}`); err == nil {
		t.Fatal("a DM get with a channel was taken")
	}
	r.h.DMs = nil
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("served without the reader's marks")
	}
}
