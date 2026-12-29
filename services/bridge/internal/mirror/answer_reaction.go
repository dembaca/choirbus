package mirror

// A console answer shown on its ask (RT-6.42 step 14, #1620): the bridge's bot
// reacts on the ask's post with 👍, 👎 or the answer's number. It is display
// only: the bridge carries no reaction of its bot onto NATS (internal/inbound)
// and no host counts one, so it is no second answer. The ✅ stays the asking
// agent's and means "settled": nothing here sets it.

import (
	"context"
	"strings"
)

// consoleSender begins the name a console answer's reaction is counted under in
// the bridge bot's count per post and emoji (Store.Reaction), which it shares
// with the agents without a bot of their own. No NATS name has a space.
const consoleSender = "console "

// ConsoleSender says whether a name counted in the bridge bot's reaction is a
// person's console answer, no agent's.
func ConsoleSender(name string) bool { return strings.HasPrefix(name, consoleSender) }

// The reaction each console choice shows, by how many answers of its own the ask
// has, as the MCP server's console_emoji reads it: go and no for none or two, A
// to D by position for three or four.
var (
	yesNoReactions = map[string]string{"go": "+1", "no": "-1"}
	reactionsByAsk = map[int]map[string]string{
		0: yesNoReactions,
		2: yesNoReactions,
		3: {"A": "one", "B": "two", "C": "three"},
		4: {"A": "one", "B": "two", "C": "three", "D": "four"},
	}
)

// reactionFor is the reaction of a choice on an ask with that many answers, ""
// for a choice the chat would not offer there.
func reactionFor(choice string, answers int) string { return reactionsByAsk[answers][choice] }

// askShare is one person's share of the bot's reactions on an ask's post.
type askShare struct {
	token string
	ask   uint64
	post  string
}

// showAnswer puts the person's console answer on the ask's post in place of the
// reaction `had` that shows their earlier one, and returns the reaction the bot
// holds for them now. Best effort: a failure is logged, never returned, so the
// note and the reader go on; the same answer sent again tries once more.
func (m *Mirror) showAnswer(ctx context.Context, token string, a ConsoleAnswer, had string) string {
	on, want := m.wantedReaction(ctx, token, a, had)
	if want == had {
		return had
	}
	if !m.takeBack(ctx, on, had) {
		return had
	}
	return m.putOn(ctx, on, want)
}

// wantedReaction is the reaction the answer should show and where: `had`, so no
// change, unless the entry of its number is an ask's own post.
func (m *Mirror) wantedReaction(ctx context.Context, token string, a ConsoleAnswer, had string) (askShare, string) {
	p, ok, err := m.Store.Post(ctx, m.Home, a.Ask)
	if err != nil {
		m.Log.Warn("bridge: the console answer is not shown on its ask", "home", m.Home, "ask", a.Ask, "error", err)
		return askShare{}, had
	}
	if !isAsk(p, ok) {
		return askShare{}, had
	}
	return askShare{token: token, ask: a.Ask, post: p.ID}, reactionFor(a.Choice, len(p.Answers))
}

// isAsk says the entry is an ask's copy: a post, with the agent that asked.
func isAsk(p Post, ok bool) bool { return ok && p.ID != "" && !p.Reaction && p.Asker != "" }

// putOn sets the share's reaction emoji and returns what the bot then holds for
// it: "" for none to set, or when that failed (logged).
func (m *Mirror) putOn(ctx context.Context, on askShare, emoji string) string {
	if emoji == "" {
		return ""
	}
	if err := m.countedReact(ctx, consoleSender+on.token, SeqRef(on.ask), on.post, emoji); err != nil {
		m.Log.Warn("bridge: the console answer is not shown on its ask",
			"home", m.Home, "ask", on.ask, "mm_post", on.post, "emoji", emoji, "error", err)
		return ""
	}
	return emoji
}

// takeBack removes the share of the bot's reaction emoji from the ask's post,
// false when that failed (logged): it then still counts as shown. "" is none.
func (m *Mirror) takeBack(ctx context.Context, on askShare, emoji string) bool {
	if emoji == "" {
		return true
	}
	err := m.countedUnreact(ctx, consoleSender+on.token, SeqRef(on.ask), on.post, emoji)
	if err != nil {
		m.Log.Warn("bridge: the console answer's earlier reaction stays on its ask",
			"home", m.Home, "ask", on.ask, "mm_post", on.post, "emoji", emoji, "error", err)
	}
	return err == nil
}

// keptReaction is what of the console's reaction `had` stays after the person
// answered choice in the chat: another answer there takes it away, else it
// would show the old one.
func (m *Mirror) keptReaction(ctx context.Context, on askShare, had, choice string) string {
	if ChoiceOf(had) == choice {
		return had
	}
	if !m.takeBack(ctx, on, had) {
		return had
	}
	return ""
}
