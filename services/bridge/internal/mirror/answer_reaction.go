package mirror

// A console answer shown on its ask (RT-6.42 step 14, #1620): the bridge's bot
// reacts on the ask's post with 👍, 👎 or the answer's number. It is display
// only: the bridge carries no reaction of its bot onto NATS (internal/inbound)
// and no host counts one, so it is no second answer. The ✅ stays the asking
// agent's and means "settled": nothing here sets it.

import "context"

// consoleSender begins the name a console answer's reaction is counted under in
// the bridge bot's count per post and emoji (Store.Reaction), which it shares
// with the agents without a bot of their own. No NATS name has a space.
const consoleSender = "console "

// reactionFor is the reaction a console choice shows on an ask with that many
// answers of its own, as the MCP server's console_emoji reads it: go and no for
// none or two, A to D by position for three or four; "" for any other choice.
func reactionFor(choice string, answers int) string {
	switch {
	case (choice == "go" || choice == "no") && (answers == 0 || answers == 2):
		return map[string]string{"go": "+1", "no": "-1"}[choice]
	case answers >= 3 && len(choice) == 1 && choice[0] >= 'A' && int(choice[0]-'A') < answers:
		return []string{"one", "two", "three", "four"}[choice[0]-'A']
	}
	return ""
}

// showAnswer puts the person's console answer on the ask's post in place of the
// reaction `had` that shows their earlier one, and returns the reaction the bot
// holds for them now. Only an ask's own post gets one. Best effort: a failure is
// logged, never returned, so the note and the reader go on; the same answer
// sent again tries once more.
func (m *Mirror) showAnswer(ctx context.Context, token string, a ConsoleAnswer, had string) string {
	p, ok, err := m.Store.Post(ctx, m.Home, a.Ask)
	if err != nil {
		m.Log.Warn("bridge: the console answer is not shown on its ask", "home", m.Home, "ask", a.Ask, "error", err)
		return had
	}
	if !ok || p.ID == "" || p.Reaction || p.Asker == "" {
		return had
	}
	want := reactionFor(a.Choice, len(p.Answers))
	if want == had || (had != "" && !m.takeBack(ctx, token, a.Ask, p.ID, had)) {
		return had
	}
	if want == "" {
		return ""
	}
	if err := m.countedReact(ctx, consoleSender+token, SeqRef(a.Ask), p.ID, want); err != nil {
		m.Log.Warn("bridge: the console answer is not shown on its ask",
			"home", m.Home, "ask", a.Ask, "mm_post", p.ID, "emoji", want, "error", err)
		return ""
	}
	return want
}

// takeBack removes the person's share of the bot's reaction emoji from the ask's
// post, false when that failed (logged): it then still counts as shown.
func (m *Mirror) takeBack(ctx context.Context, token string, ask uint64, post, emoji string) bool {
	err := m.countedUnreact(ctx, consoleSender+token, SeqRef(ask), post, emoji)
	if err != nil {
		m.Log.Warn("bridge: the console answer's earlier reaction stays on its ask",
			"home", m.Home, "ask", ask, "mm_post", post, "emoji", emoji, "error", err)
	}
	return err == nil
}
