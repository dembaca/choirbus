package inbound

import (
	"log/slog"
	"strings"
	"sync"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/mmws"
)

// TestAPostIsRefusedBeforeItIsCarried pins which posts are refused, and, for
// the two that touch more than one reason, which reason is named: the refusals
// come before the account is read, so a deleted post of an unknown account is
// "deleted" and a malformed one carrying a webhook is "malformed id".
//
// #1892.
func TestAPostIsRefusedBeforeItIsCarried(t *testing.T) {
	at := now()
	for _, tc := range []struct {
		name string
		post *mmws.Posted
	}{
		{"a malformed post id", &mmws.Posted{PostID: "x", UserID: bobID, ChannelID: cid, CreateAt: at}},
		{"a malformed sender", &mmws.Posted{PostID: pid(1), UserID: "x", ChannelID: cid, CreateAt: at}},
		{"a malformed root", &mmws.Posted{PostID: pid(1), UserID: bobID, RootID: "x", ChannelID: cid, CreateAt: at}},
		{"the bridge's own", &mmws.Posted{PostID: pid(1), UserID: botID, ChannelID: cid, CreateAt: at}},
		{"not an ordinary post", &mmws.Posted{PostID: pid(1), UserID: bobID, Type: "system_join_channel",
			ChannelID: cid, CreateAt: at}},
		{"a deleted post", &mmws.Posted{PostID: pid(1), UserID: bobID, ChannelID: cid, CreateAt: at, DeleteAt: at}},
		{"an edited live post", &mmws.Posted{PostID: pid(1), UserID: bobID, ChannelID: cid, CreateAt: at, EditAt: at}},
		{"from a webhook", &mmws.Posted{PostID: pid(1), UserID: bobID, ChannelID: cid, CreateAt: at,
			Props: map[string]any{"from_webhook": "true"}}},
		{"an override_username", &mmws.Posted{PostID: pid(1), UserID: bobID, ChannelID: cid, CreateAt: at,
			Props: map[string]any{"override_username": "ops"}}},
		{"no such account", &mmws.Posted{PostID: pid(1), UserID: pid(7), ChannelID: cid, CreateAt: at}},
		{"a bot's post", &mmws.Posted{PostID: pid(1), UserID: otherID, ChannelID: cid, CreateAt: at}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t, nil)
			r.connect(1)
			r.send(tc.post)
			r.none(t)
		})
	}
}

// TestTheReasonAPostIsRefusedIsTheFirstTheOrderNames: two posts that carry more
// than one reason name the one the order reaches first, and neither reaches
// Mattermost for the sender.
func TestTheReasonAPostIsRefusedIsTheFirstTheOrderNames(t *testing.T) {
	for _, tc := range []struct {
		name string
		post *mmws.Posted
		want string
	}{
		{"deleted, of an unknown account", &mmws.Posted{PostID: pid(1), UserID: pid(7),
			ChannelID: cid, CreateAt: 1, DeleteAt: 2}, "deleted"},
		{"malformed, from a webhook", &mmws.Posted{PostID: "x", UserID: bobID, ChannelID: cid, CreateAt: 1,
			Props: map[string]any{"from_webhook": "true"}}, "malformed id"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var buf strings.Builder
			var mu sync.Mutex
			r := newRig(t, nil)
			r.b.Log = slog.New(slog.NewTextHandler(writerFunc(func(p []byte) (int, error) {
				mu.Lock()
				defer mu.Unlock()
				return buf.Write(p)
			}), nil))
			r.connect(1)
			r.send(tc.post)
			r.none(t)
			mu.Lock()
			out := buf.String()
			mu.Unlock()
			if !strings.Contains(out, "inbound: a post dropped") || !strings.Contains(out, tc.want) {
				t.Fatalf("the reason is not %q:\n%s", tc.want, out)
			}
			if strings.Contains(out, "no such account") || strings.Contains(out, "from a webhook") {
				t.Fatalf("a later reason was named:\n%s", out)
			}
		})
	}
}

// writerFunc is a slog writer over a function.
type writerFunc func([]byte) (int, error)

func (w writerFunc) Write(p []byte) (int, error) { return w(p) }
