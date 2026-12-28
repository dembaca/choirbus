package permission

import (
	"context"
	"log/slog"
	"regexp"
	"strconv"
	"sync"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// yesRE is a yes as the host reads one, in the prompt's thread or as a post of
// its own: "yes <id>" (permission.parse).
var yesRE = regexp.MustCompile(`(?i)^\s*(y|yes)\s+[a-km-z]{5}\s*$`)

// EditedYes says whether post is a yes from a post that was edited, which counts
// for no prompt (RT-6.13 step 7, RT-6.67 step 7): the poll does not carry it,
// Claims takes it with or without an open prompt, and the person-DM reader never
// carries it. A no counts also after an edit.
func EditedYes(post mm.Post) bool {
	return post.EditAt != 0 && yesRE.MatchString(post.Message)
}

// EditedYesText is the line a person gets for a yes from an edited post, from the
// prompt's poll or the person-DM reader (RT-6.13 step 7, RT-6.67 step 7).
const EditedYesText = "A yes in an edited message does not count. Answer again in a new message."

// Told is the durable note of the lines on edited yeses (store.Seen's
// `e.<post>.<edit_at>` in the seen bucket), read again after a restart.
type Told interface {
	EditedTold(ctx context.Context, post string, editAt int64) (bool, error)
	MarkEditedTold(ctx context.Context, post string, editAt int64) error
}

// MemoryTold is how many lines on edited yeses a Teller keeps in memory beside
// their keys.
const MemoryTold = 1024

// Teller sends EditedYesText once per post and edit, for the prompts' poll and the
// person-DM reader alike (RT-6.13 step 7, RT-6.67 step 7): one Teller is shared by
// both, so the line goes out from one of them, before and after a restart.
type Teller struct {
	Told Told         // nil: kept in memory only
	Log  *slog.Logger // nil: slog.Default

	mu   sync.Mutex // held across a line's post, so the poll and the reader never both post
	mem  map[string]bool
	list []string
}

// Tell posts EditedYesText through create unless the line for post's edit already
// went out (in memory, or by its key). It answers whether it posted, and an error
// when the key was not read or the post failed: nothing is recorded then, so the
// caller's next read tries again. A key that was not written is kept in memory.
func (t *Teller) Tell(ctx context.Context, post mm.Post, create func(ctx context.Context, text string) error) (bool, error) {
	k := post.ID + "." + strconv.FormatInt(post.EditAt, 10)
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.mem[k] {
		return false, nil
	}
	if t.Told != nil {
		told, err := t.Told.EditedTold(ctx, post.ID, post.EditAt)
		if err != nil {
			return false, err
		}
		if told {
			t.rememberLocked(k)
			return false, nil
		}
	}
	if err := create(ctx, EditedYesText); err != nil {
		return false, err
	}
	if t.Told != nil {
		if err := t.Told.MarkEditedTold(ctx, post.ID, post.EditAt); err != nil {
			t.log().Warn("permission: the key of the line on an edited yes was not written; kept in memory",
				"post", post.ID, "error", err)
		}
	}
	t.rememberLocked(k)
	return true, nil
}

func (t *Teller) rememberLocked(k string) {
	if t.mem == nil {
		t.mem = map[string]bool{}
	}
	t.mem[k] = true
	t.list = append(t.list, k)
	for len(t.list) > MemoryTold {
		delete(t.mem, t.list[0])
		t.list = t.list[1:]
	}
}

func (t *Teller) log() *slog.Logger {
	if t.Log != nil {
		return t.Log
	}
	return slog.Default()
}
