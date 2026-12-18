package directory

import (
	"context"
	"encoding/hex"
	"errors"
	"slices"

	"github.com/nats-io/nats.go/jetstream"
)

// chatPeoplePrefix is the key of what the bridge reported about a home's channel: who it could
// add and who it could not, and why (#1192, RT-6.50 step 12). One key per home, written only
// by the login service from the bridge's chat id request, read for the home's owner and
// members by the admin API. It stays, unread, when the home is retired (the name stays taken). It is no part of the channel record, which flows into agents'
// records and the bridge's home record.
const chatPeoplePrefix = "chatpeople."

// MaxChatGaps bounds the people one report may name as not added.
const MaxChatGaps = 200

// The reasons a person is not in the home's Mattermost channel, as the bridge words them. Any
// other word is dropped.
const (
	GapNoAccount   = "no_account"  // no Mattermost account is bound to the person (yet)
	GapAmbiguous   = "ambiguous"   // more than one account is bound to the person
	GapNotInTeam   = "not_in_team" // the bound account is not in the bridge's team
	GapDeactivated = "deactivated" // the bound account is deactivated
	GapBot         = "bot"         // the bound account is a bot
	GapAddFailed   = "add_failed"  // Mattermost refused to add the account
)

var chatGapWhy = []string{GapNoAccount, GapAmbiguous, GapNotInTeam, GapDeactivated, GapBot, GapAddFailed}

// ChatGap is one person the bridge could not add: Anchor as the bridge named them, Sub the
// identity holding that anchor ("" when the directory knows none), Why one of the words above.
type ChatGap struct {
	Anchor string `json:"anchor"`
	Sub    string `json:"sub,omitempty"`
	Why    string `json:"why"`
}

// ChatPeople is the bridge's last report on a home's channel: At when the login service took
// it (Unix seconds), Added how many people the bridge added or found in it, Gaps who is not in.
type ChatPeople struct {
	Name  string    `json:"name"`
	At    int64     `json:"at"`
	Added int       `json:"added"`
	Gaps  []ChatGap `json:"gaps"`
}

func (c *ChatPeople) ownKey(key string) bool { return c.Name != "" && chatPeoplePrefix+c.Name == key }

// ErrBadChatPeople: a report the login service does not take (too many gaps, a negative count).
var ErrBadChatPeople = errors.New("directory: not a valid people report")

// ChatReport is what the bridge reports: Added people are in the channel, Gaps are not.
type ChatReport struct {
	Added int
	Gaps  []ChatGap
}

// SetChatPeople records the bridge's report for a channel bound to mattermost: ErrNoChannel,
// ErrNotBound or ErrRetired otherwise, ErrBadChatPeople for a report that is out of bounds. An
// entry with a reason or an anchor the service does not know is dropped and the rest is kept (a
// newer bridge may know more reasons). The anchors are resolved to the identities that hold
// them, once, here. A write that changes nothing but the time is skipped, so a report repeated
// every pass costs no revision.
func (s *Store) SetChatPeople(ctx context.Context, name string, rep ChatReport, now int64) error {
	if !rep.inBounds() {
		return ErrBadChatPeople
	}
	if err := s.requireMattermostHome(ctx, name); err != nil {
		return err
	}
	resolved, err := s.resolveGaps(ctx, rep.Gaps)
	if err != nil {
		return err
	}
	return s.writeChatPeople(ctx, ChatPeople{Name: name, At: now, Added: rep.Added, Gaps: resolved})
}

func (r ChatReport) inBounds() bool { return r.Added >= 0 && len(r.Gaps) <= MaxChatGaps }

// writeChatPeople stores the report unless it equals the one held but for its time.
func (s *Store) writeChatPeople(ctx context.Context, out ChatPeople) error {
	prev, rev, had, err := s.chatPeople(ctx, out.Name)
	if err != nil {
		return err
	}
	if had && prev.sameAs(out) {
		return nil
	}
	_, err = s.put(ctx, chatPeoplePrefix+out.Name, out, rev)
	return err
}

func (c ChatPeople) sameAs(o ChatPeople) bool {
	return c.Added == o.Added && slices.Equal(c.Gaps, o.Gaps)
}

// requireMattermostHome: the channel exists, is bound to mattermost and is not retired.
func (s *Store) requireMattermostHome(ctx context.Context, name string) error {
	if err := checkChannel(name); err != nil {
		return err
	}
	c, _, ok, err := s.Channel(ctx, name)
	switch {
	case err != nil:
		return err
	case !ok:
		return ErrNoChannel
	case c.Bindings["mattermost"] == "":
		return ErrNotBound
	case c.Retired != nil:
		return ErrRetired
	}
	return nil
}

// resolveGaps keeps the gaps with a reason from the fixed list and an anchor of the form the
// directory holds, and names the `sub` that holds each anchor.
func (s *Store) resolveGaps(ctx context.Context, gaps []ChatGap) ([]ChatGap, error) {
	out := make([]ChatGap, 0, len(gaps))
	for _, g := range gaps {
		if !slices.Contains(chatGapWhy, g.Why) || !anchorRE.MatchString(g.Anchor) {
			continue
		}
		sub, err := s.subOfAnchor(ctx, g.Anchor)
		if err != nil {
			return nil, err
		}
		out = append(out, ChatGap{Anchor: g.Anchor, Sub: sub, Why: g.Why})
	}
	return out, nil
}

// ChatPeople reads the last report for a home; false when the bridge made none.
func (s *Store) ChatPeople(ctx context.Context, name string) (ChatPeople, bool, error) {
	if err := checkChannel(name); err != nil {
		return ChatPeople{}, false, err
	}
	c, _, ok, err := s.chatPeople(ctx, name)
	return c, ok, err
}

func (s *Store) chatPeople(ctx context.Context, name string) (ChatPeople, uint64, bool, error) {
	var c ChatPeople
	rev, ok, err := s.get(ctx, chatPeoplePrefix+name, &c)
	return c, rev, ok, err
}

// subOfAnchor is the `sub` holding the anchor; "" when none does.
func (s *Store) subOfAnchor(ctx context.Context, anchor string) (string, error) {
	e, err := s.kv.Get(ctx, anchorPrefix+hex.EncodeToString([]byte(anchor)))
	if errors.Is(err, jetstream.ErrKeyNotFound) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	if sub := string(e.Value()); checkKey(sub) == nil {
		return sub, nil
	}
	return "", nil
}
