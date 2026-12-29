package permission

import (
	"context"
	"log/slog"
	"regexp"
	"strconv"
	"sync"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// hostSpace is the host's `\s` (Python's re on str): every code point for which
// str.isspace holds, where Go's `\s` takes ASCII alone and not \v
// (tests/vectors/permission-yes.json, `space`).
const hostSpace = `[\t\n\v\f\r\x1c-\x20\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}]`

// hostIDLetter is the host's `[a-km-z]` with IGNORECASE: Go's (?i) folds in the
// long s and the Kelvin sign as Python does, and Python also takes the capital I
// with a dot and the dotless i (the vector's `letters`).
const hostIDLetter = `[a-km-z\x{130}\x{131}]`

// yesRE is a yes as the host reads one, in the prompt's thread or as a post of
// its own: "yes <id>" (permission.parse, Python's re with IGNORECASE), every text
// the host takes as a yes and no other (tests/vectors/permission-yes.json).
var yesRE = regexp.MustCompile(`(?i)^` + hostSpace + `*(?:y|yes)` + hostSpace + `+` + hostIDLetter + `{5}` +
	hostSpace + `*$`)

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
	ids  map[string]int // post id -> its lines in mem, for Hold
	list []toldKey
}

type toldKey struct{ k, post string }

// Tell posts EditedYesText through create unless the line for post's edit already
// went out (in memory, or by its key). It answers whether it posted, and an error
// when the key was not read or the post failed: nothing is recorded then, so the
// caller's next read tries again. A key that was not written is kept in memory.
func (t *Teller) Tell(ctx context.Context, post mm.Post, create func(ctx context.Context, text string) error) (bool, error) {
	return t.TellUnless(ctx, post, nil, create)
}

// TellUnless is Tell, except that no line goes out when carried, asked under the
// Teller's lock right before the post, says a prompt's poll carries or carried the
// post (Handler.Carried): it counted as the poll read it before the edit. The
// poll marks a post it carries under the same lock (Hold), so the two never cross.
func (t *Teller) TellUnless(ctx context.Context, post mm.Post, carried func() bool,
	create func(ctx context.Context, text string) error) (bool, error) {
	k := post.ID + "." + strconv.FormatInt(post.EditAt, 10)
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.mem[k] || holds(carried) {
		return false, nil
	}
	if told, err := t.toldLocked(ctx, k, post); err != nil || told {
		return false, err
	}
	if err := create(ctx, EditedYesText); err != nil {
		return false, err
	}
	t.markToldLocked(ctx, post)
	t.rememberLocked(k, post.ID)
	return true, nil
}

// holds says whether carried is given and holds; nil holds nothing.
func holds(carried func() bool) bool {
	return carried != nil && carried()
}

// toldLocked reads whether the line on post's edit went out by its key, and keeps a
// key it finds in memory (k); false without Told.
func (t *Teller) toldLocked(ctx context.Context, k string, post mm.Post) (bool, error) {
	if t.Told == nil {
		return false, nil
	}
	told, err := t.Told.EditedTold(ctx, post.ID, post.EditAt)
	if err != nil {
		return false, err
	}
	if told {
		t.rememberLocked(k, post.ID)
	}
	return told, nil
}

// markToldLocked writes the key of the line on post's edit; one that was not written
// is logged, and the caller keeps it in memory.
func (t *Teller) markToldLocked(ctx context.Context, post mm.Post) {
	if t.Told == nil {
		return
	}
	if err := t.Told.MarkEditedTold(ctx, post.ID, post.EditAt); err != nil {
		t.log().Warn("permission: the key of the line on an edited yes was not written; kept in memory",
			"post", post.ID, "error", err)
	}
}

// Hold runs mark, the poll's note that it carries post, under the Teller's lock,
// unless it is a yes and a line on an edit of that post went out in this process:
// then the person was told the yes does not count, and it is not carried (false).
func (t *Teller) Hold(post string, yes bool, mark func()) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	if yes && t.ids[post] > 0 {
		return false
	}
	mark()
	return true
}

func (t *Teller) rememberLocked(k, post string) {
	if t.mem == nil {
		t.mem, t.ids = map[string]bool{}, map[string]int{}
	}
	if t.mem[k] {
		return
	}
	t.mem[k] = true
	t.ids[post]++
	t.list = append(t.list, toldKey{k, post})
	for len(t.list) > MemoryTold {
		old := t.list[0]
		delete(t.mem, old.k)
		if t.ids[old.post]--; t.ids[old.post] <= 0 {
			delete(t.ids, old.post)
		}
		t.list = t.list[1:]
	}
}

func (t *Teller) log() *slog.Logger {
	if t.Log != nil {
		return t.Log
	}
	return slog.Default()
}
