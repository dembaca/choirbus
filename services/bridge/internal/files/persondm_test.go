package files

import (
	"context"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// dmNotes is the person-DM reader's seen keys for the test (store.Seen.DMPost).
type dmNotes map[string]string

func (d dmNotes) DMPost(_ context.Context, post string) (string, bool, error) {
	v, ok := d[post]
	return v, ok, nil
}

type readerBot struct{ c *mm.Client }

func (r readerBot) Reader(context.Context, string) (*mm.Client, error) { return r.c, nil }

const dmChannel = "dmchan00000000000000000001"

func dmGet(id string) string { return `{"op":"get","id":"` + id + `","dm":true}` }

// RT-6.67 step 10: a file of a person's DM to the agent's own bot is served only
// when its post is one the person-DM reader carried to this agent from that DM
// (its seen key); any other file there is refused, and a DM get names no channel.
func TestRT667DMFileOnlyForACarriedPost(t *testing.T) {
	r := newRig(t)
	r.mm.file(t, fileID, "notes.txt", "txt", "text/plain", 5, false, []byte("hello"))
	r.mm.posts[postID]["channel_id"] = dmChannel
	notes := dmNotes{}
	r.h.DMs, r.h.DMBots = notes, readerBot{r.mm.client()}

	if _, err := r.ask(t, dmGet(fileID)); err == nil || !strings.Contains(err.Error(), "no direct message carried") {
		t.Fatalf("a file on a post never carried was served: %v", err)
	}
	notes[postID] = "c other-agent " + dmChannel
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("a file carried to another agent was served")
	}
	notes[postID] = "c " + agent + " dmchan00000000000000000002"
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("a file of another DM was served")
	}
	notes[postID] = "n"
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("a file of a post handled but not carried was served")
	}
	notes[postID] = "c " + agent + " " + dmChannel
	replies, err := r.ask(t, dmGet(fileID))
	if err != nil || len(replies) < 2 || string(theData(t, replies)) != "hello" {
		t.Fatalf("the carried post's file: %v %d", err, len(replies))
	}
	if _, err := r.ask(t, `{"op":"get","id":"`+fileID+`","dm":true,"channel":"home"}`); err == nil {
		t.Fatal("a DM get with a channel was taken")
	}
	r.h.DMs = nil
	if _, err := r.ask(t, dmGet(fileID)); err == nil {
		t.Fatal("served without the reader's notes")
	}
}
