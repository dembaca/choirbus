package homes

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"strings"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// The bridge's two requests, on subjects only the bridge's user may publish
// (the example NATS configuration) and only this service subscribes, in the
// queue group authd, so one replica answers. The answer goes to the request's
// reply subject, which the service's right confines to the bridge's own inbox
// prefix (`_INBOX_bridge.>`).
const (
	MembersSubject = "bridge.members.mattermost"
	ChatIDSubject  = "bridge.chatid.mattermost"
	queue          = "authd"
	// maxRequest bounds a request's body: {"v":1,"id":"<26 characters>"}, with up to
	// directory.MaxChatGaps people not added (an anchor of at most 64 characters, a reason of
	// at most 12) and directory.MaxChatNotOfHome anchors of people not of the home beside it.
	// A bridge bounds its report to it, since a login service of an older release takes no more.
	maxRequest = 32 << 10
)

// Members is the answer to a members request: the home's owner and members as
// anchors, the ones the account records carry. Members are the direct members,
// then the people of the home's groups (ADR-043 point 7, RT-6.61), so a bridge
// of an older release, which decodes the answer leniently, adds them alike.
// GroupsUnread says that the home's groups count but their people could not be
// read: Members then holds the direct members only, never fewer.
//
// TooLarge names, sorted, the counting groups past homegroups.MaxGroupMembers (#1432): each
// drops out alone, and the people of the other groups are in Members. Whenever it names one,
// GroupsUnread is set too, so a bridge before 0.132.0 or one that knows no too_large never takes
// the answer for a full read of the home's people (it compares no channel). GroupsUnreadOther
// rides only beside TooLarge and says whether a group was also unread for another reason (the
// realm slow or down): the bridge's rule is that with TooLarge only GroupsUnreadOther asks for its
// retries, which cannot mend a group too large; without TooLarge, GroupsUnread as before.
type Members struct {
	V                 int      `json:"v"`
	Channel           string   `json:"channel"`
	Owner             string   `json:"owner"`
	Members           []string `json:"members"`
	GroupsUnread      bool     `json:"groups_unread,omitempty"`
	TooLarge          []string `json:"too_large,omitempty"`
	GroupsUnreadOther bool     `json:"groups_unread_other,omitempty"`
}

// ChatIDRequest is the body of a chat id request. People is the bridge's report on who it added
// to the channel and who it could not (#1192); a bridge of an older release sends none, and the
// console then says "unknown", not "not in the channel".
type ChatIDRequest struct {
	V      int           `json:"v"`
	ID     string        `json:"id"`
	People *PeopleReport `json:"people,omitempty"`
}

// PeopleReport is how many people the bridge added or found in the channel, and who is missing.
// NotOfHome are the anchors of the people in the channel who are not of the home, Unbound how many
// accounts in it are bound to no person, MembersRead whether the bridge read the channel's members
// and compared them (#1429, RT-6.61 step 7); a
// bridge of an older release sends neither, and a login service of an older release ignores them.
type PeopleReport struct {
	Added       int                 `json:"added"`
	Missing     []directory.ChatGap `json:"missing"`
	NotOfHome   []string            `json:"not_of_home,omitempty"`
	Unbound     int                 `json:"unbound,omitempty"`
	MembersRead bool                `json:"members_read,omitempty"`
}

func (p PeopleReport) chatReport() directory.ChatReport {
	return directory.ChatReport{Added: p.Added, Gaps: p.Missing, NotOfHome: p.NotOfHome, Unbound: p.Unbound,
		MembersRead: p.MembersRead}
}

// Answer is a request's answer when it is not Members: {"v":1,"ok":true} or
// {"v":1,"error":"..."}.
type Answer struct {
	V     int    `json:"v"`
	OK    bool   `json:"ok,omitempty"`
	Error string `json:"error,omitempty"`
}

// Directory is what the requests read and write (directory.Store).
type Directory interface {
	MembersOf(ctx context.Context, name, product string) (directory.HomeMembers, error)
	SetChatID(ctx context.Context, name, product, id string) error
	SetChatPeople(ctx context.Context, name string, rep directory.ChatReport, now int64) error
}

// Server answers the bridge's requests.
type Server struct {
	Dir Directory
	Log *slog.Logger
	Now func() time.Time // the clock; time.Now when nil
}

// Serve subscribes the two request subjects on nc until ctx ends.
func (s *Server) Serve(ctx context.Context, nc *nats.Conn) error {
	members, err := nc.QueueSubscribe(MembersSubject+".*", queue, func(m *nats.Msg) { s.answer(ctx, m, s.members) })
	if err != nil {
		return err
	}
	defer func() { _ = members.Unsubscribe() }()
	chatID, err := nc.QueueSubscribe(ChatIDSubject+".*", queue, func(m *nats.Msg) { s.answer(ctx, m, s.chatID) })
	if err != nil {
		return err
	}
	defer func() { _ = chatID.Unsubscribe() }()
	if err := nc.Flush(); err != nil {
		return err
	}
	<-ctx.Done()
	return nil
}

// answer runs one request with a deadline and replies; a request without a
// reply subject is dropped (nobody waits for it, and a write it asks for is
// not made).
func (s *Server) answer(ctx context.Context, m *nats.Msg, do func(context.Context, string, []byte) any) {
	if m.Reply == "" {
		return
	}
	home := m.Subject[strings.LastIndexByte(m.Subject, '.')+1:]
	rctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	var out any
	if len(m.Data) > maxRequest {
		out = Answer{V: 1, Error: "request too large"}
	} else {
		out = do(rctx, home, m.Data)
	}
	body, err := json.Marshal(out)
	if err != nil {
		return
	}
	if err := m.Respond(body); err != nil {
		s.Log.Warn("homes", "event", "answer not sent", "subject", m.Subject, "reason", err.Error())
	}
}

func (s *Server) members(ctx context.Context, home string, _ []byte) any {
	got, err := s.Dir.MembersOf(ctx, home, "mattermost")
	if err != nil {
		s.Log.Info("homes", "event", "members refused", "channel", home, "reason", err.Error())
		return Answer{V: 1, Error: public(err)}
	}
	return membersOf(home, got)
}

// membersOf is the members answer for got: a group too large also sets groups_unread, for the
// bridges that know no too_large, and groups_unread_other says whether another group was unread
// (Members, #1432).
func membersOf(home string, got directory.HomeMembers) Members {
	tooLarge := len(got.TooLarge) > 0
	return Members{V: 1, Channel: home, Owner: got.Owner, Members: got.Members,
		GroupsUnread: got.GroupsUnread || tooLarge, TooLarge: got.TooLarge,
		GroupsUnreadOther: got.GroupsUnread && tooLarge}
}

func (s *Server) chatID(ctx context.Context, home string, data []byte) any {
	var req ChatIDRequest
	if err := json.Unmarshal(data, &req); err != nil || req.V != 1 {
		return Answer{V: 1, Error: "not a v1 chat id request"}
	}
	if err := s.Dir.SetChatID(ctx, home, "mattermost", req.ID); err != nil {
		s.Log.Info("homes", "event", "chat id refused", "channel", home, "reason", err.Error())
		return Answer{V: 1, Error: public(err)}
	}
	s.Log.Info("homes", "event", "chat id recorded", "channel", home, "product", "mattermost", "id", req.ID)
	if req.People != nil {
		now := time.Now
		if s.Now != nil {
			now = s.Now
		}
		if err := s.Dir.SetChatPeople(ctx, home, req.People.chatReport(), now().Unix()); err != nil {
			s.Log.Info("homes", "event", "people report refused", "channel", home, "reason", err.Error())
			return Answer{V: 1, Error: public(err)}
		}
	}
	return Answer{V: 1, OK: true}
}

// public is the refusal as the bridge reads it: the directory's own reasons by
// a fixed word, any other error as "unavailable" (its text stays in the log).
func public(err error) string {
	for _, e := range []struct {
		err  error
		word string
	}{
		{directory.ErrNoChannel, "no such home"},
		{directory.ErrNotBound, "not bound to mattermost"},
		{directory.ErrRetired, "retired"},
		{directory.ErrChatIDSet, "already set"},
		{directory.ErrBadChatID, "not a mattermost id"},
		{directory.ErrBadChatPeople, "not a valid people report"},
		{directory.ErrBadKey, "not a home name"},
		{directory.ErrConflict, "changed meanwhile; ask again"},
	} {
		if errors.Is(err, e.err) {
			return e.word
		}
	}
	return "unavailable"
}
