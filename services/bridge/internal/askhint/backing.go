package askhint

import (
	"context"

	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// Mark is the token of the bridge's own marker among an ask's answers (mirror.Answers): one
// entry per ask. It is no person's answer.
const Mark = "askhint"

// Backing makes the bridge's store, answers bucket and Mattermost sink the three things the
// Poster asks for.
type Backing struct {
	Store   mirror.Store
	Answers mirror.Answers
	Sink    mirror.Sink
}

// Thread implements Threads: the root of the thread the ask's copy sits in.
func (b Backing) Thread(ctx context.Context, home string, seq uint64) (string, bool, error) {
	post, ok, err := b.Store.Post(ctx, home, seq)
	if err != nil || !ok || post.ID == "" || post.Reaction {
		return "", false, err
	}
	if post.RootID != "" {
		return post.RootID, true, nil
	}
	return post.ID, true, nil
}

// Marked implements Marks.
func (b Backing) Marked(ctx context.Context, home string, seq uint64) (bool, error) {
	a, _, err := b.Answers.Answer(ctx, home, seq, Mark)
	return a.Noted, err
}

// SetMarked implements Marks.
func (b Backing) SetMarked(ctx context.Context, home string, seq uint64, on bool) error {
	return b.Answers.SetAnswer(ctx, home, seq, Mark, mirror.Answer{Noted: on})
}

// Note implements Notes.
func (b Backing) Note(ctx context.Context, channelID, root, text string) error {
	_, err := b.Sink.Create(ctx, channelID, text, root, nil)
	return err
}
