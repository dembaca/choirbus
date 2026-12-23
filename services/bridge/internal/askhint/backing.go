package askhint

import (
	"context"

	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// Mark is the token of the bridge's own marker among an ask's answers (mirror.Answers): one
// entry per ask. It is no person's answer.
const Mark = mirror.HintMark

// Backing makes the bridge's store, answers bucket and Mattermost sink the three things the
// Poster asks for.
type Backing struct {
	Store   mirror.Store
	Answers mirror.Answers
	Sink    mirror.Sink
}

// Thread implements Threads: the root of the thread the ask's copy sits in, only where the copy
// is an ask this agent sent. The hint comes from the agent's own subject, so it may name any
// sequence of its home: an entry of another sender, a post of a person, a reaction or one from
// before the bridge noted the asker is no place for the note.
func (b Backing) Thread(ctx context.Context, ask Ask) (string, bool, error) {
	post, found, err := b.Store.Post(ctx, ask.Home, ask.Seq)
	if err != nil {
		return "", false, err
	}
	own := found && !post.Reaction && post.ID != "" && post.Asker == ask.Agent
	if !own {
		return "", false, nil
	}
	if post.RootID != "" {
		return post.RootID, true, nil
	}
	return post.ID, true, nil
}

// Marked implements Marks.
func (b Backing) Marked(ctx context.Context, ask Ask) (bool, error) {
	a, _, err := b.Answers.Answer(ctx, ask.Home, ask.Seq, Mark)
	return a.Noted, err
}

// SetMarked implements Marks.
func (b Backing) SetMarked(ctx context.Context, ask Ask, on bool) error {
	return b.Answers.SetAnswer(ctx, ask.Home, ask.Seq, Mark, mirror.Answer{Noted: on})
}

// Post implements Notes.
func (b Backing) Post(ctx context.Context, note Note) error {
	_, err := b.Sink.Create(ctx, note.Channel, note.Text, note.Root, nil)
	return err
}
