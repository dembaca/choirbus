package files

// The copy op (RT-6.33, #411; RT-6.42 step 13, #1304): after an agent posted
// a message with files, or a reply naming a Mattermost post, over NATS, it
// asks what became of that post's copy in Mattermost — its id, the files
// attached and those refused with why, and why a reply was not written — so
// its post answers truthfully. The mirror records each copy (mirror.Copies);
// the op waits for the entry up to 20 s, or 3 s when the request says brief (a
// post without files), and then answers pending. Only the
// agent's own message on a home this bridge mirrors is answered: another
// agent's or a channel the bridge does not mirror answer the same words; a
// sequence the home's reader passed without an entry (dropped, or recorded
// before the bridge restarted) answers that its result is no longer kept.
//
// A wait holds one of the request scaffold's workers, so at most
// copyWaitersPerAgent waits per agent and copyWaiters in all run at once, and
// beside them copyBriefWaiters brief ones, which never take a wait of a post
// with files: a copy that would wait beyond them answers pending at once (the
// session asks a brief one again), and the other requests of every agent keep
// their workers.

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// copyWait is how long the copy op waits for the mirror's copy; the MCP side
// waits longer for its answer.
const copyWait = 20 * time.Second

// copyBriefWait bounds a brief copy op (#1304): a reply without files only
// learns whether it was written, and must hold neither its agent's tool call
// nor one of the copy waits for long.
const copyBriefWait = 3 * time.Second

// positionPoll is how often a waiting copy op reads the home's position, to
// tell a sequence the reader passed from one it has not reached.
const positionPoll = 500 * time.Millisecond

// copyWaitersPerAgent and copyWaiters bound the copy ops that wait: one per
// agent, two in all, of the scaffold's four workers; copyBriefWaiters bounds
// the brief ones beside them, so one worker is always free.
const (
	copyWaitersPerAgent = 1
	copyWaiters         = 2
	copyBriefWaiters    = 1
)

// errNotAgentMessage is the copy op's answer for another agent's message and
// a channel the bridge does not mirror.
var errNotAgentMessage = errors.New("not a message of that agent")

// errNotKept is the answer for a sequence the home's reader passed while the
// table holds no entry for it: dropped after CopyKeep or CopyMax, or recorded
// before the bridge restarted. Another agent's entry still answers
// errNotAgentMessage, so it tells nothing of another agent's post.
var errNotKept = errors.New("the copy's result is no longer kept")

// CopyTable is the mirror's record of the copies (mirror.Copies).
type CopyTable interface {
	Lookup(home string, seq uint64) (mirror.Copy, bool, <-chan struct{})
}

// Positions are the homes' reader positions (mirror.Store's Position).
type Positions interface {
	Position(ctx context.Context, home string) (uint64, bool, error)
}

// copyAnswer is the copy op's answer.
type copyAnswer struct {
	PostID   string               `json:"post_id"`
	Attached []string             `json:"attached"`
	Refused  []mirror.RefusedFile `json:"refused"`
	Pending  bool                 `json:"pending"`
	Why      string               `json:"why,omitempty"` // a reply that was not written, and why (#1304)
}

func (h *Handler) copyDeadline() time.Duration {
	if h.CopyWait > 0 {
		return h.CopyWait
	}
	return copyWait
}

// waitFor is how long this copy op waits for the mirror's entry.
func (h *Handler) waitFor(p payload) time.Duration {
	if !p.Brief {
		return h.copyDeadline()
	}
	brief := copyBriefWait
	if h.BriefWait > 0 {
		brief = h.BriefWait
	}
	return min(brief, h.copyDeadline())
}

func (h *Handler) mirrored(channel string) bool {
	return h.Homes.Has(channel)
}

// copyOf answers the copy op: the checks of the other ops first, then the
// entry, waited for.
func (h *Handler) copyOf(ctx context.Context, agent string, p payload) ([]requests.Reply, error) {
	h.dropStale()
	if h.Presence == nil || !h.Presence.MemberFresh(p.Channel, agent) {
		return nil, errNotChannel
	}
	if h.Copies == nil || h.Positions == nil || !h.mirrored(p.Channel) {
		return nil, errNotAgentMessage
	}
	seq := uint64(p.Seq)
	ctx, cancel := context.WithTimeout(ctx, h.waitFor(p))
	defer cancel()
	// The first look holds no copy wait, so it reads the store under the
	// checks' short deadline: a stalled store holds the worker no longer.
	brief, briefCancel := context.WithTimeout(ctx, h.requestDeadline())
	done, changed, replies, err := h.settled(brief, agent, p.Channel, seq)
	briefCancel()
	if done {
		return replies, err
	}
	release, ok := h.slot(agent, p.Brief)
	if !ok {
		h.log().Info("files: a copy answers pending at once, too many wait", "agent", agent, "channel", p.Channel)
		return pending()
	}
	defer release()
	tick := time.NewTicker(positionPoll)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return pending()
		case <-changed:
		case <-tick.C:
		}
		if done, changed, replies, err = h.settled(ctx, agent, p.Channel, seq); done {
			return replies, err
		}
	}
}

// settled answers the copy op once its answer is known: the entry, or the
// home's reader past the sequence without one; else it gives the channel the
// next Record closes.
func (h *Handler) settled(ctx context.Context, agent, home string, seq uint64) (bool, <-chan struct{}, []requests.Reply, error) {
	cp, ok, changed := h.Copies.Lookup(home, seq)
	if ok {
		r, err := answerCopy(agent, cp)
		return true, nil, r, err
	}
	pos, known, err := h.Positions.Position(ctx, home)
	if err != nil && ctx.Err() == nil {
		h.log().Info("files: the home's position not read", "channel", home, "error", err)
	}
	if err == nil && known && pos >= seq {
		// The mirror records a copy before the position moves past it.
		if cp, ok, _ := h.Copies.Lookup(home, seq); ok {
			r, err := answerCopy(agent, cp)
			return true, nil, r, err
		}
		return true, nil, nil, errNotKept
	}
	return false, changed, nil, nil
}

// slot takes the wait a copy op needs, a brief one's apart from the others
// (#1304), and returns how to give it back.
func (h *Handler) slot(agent string, brief bool) (func(), bool) {
	if !brief {
		return func() { h.giveWaiter(agent) }, h.takeWaiter(agent)
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.briefWaiting >= copyBriefWaiters {
		return nil, false
	}
	h.briefWaiting++
	return func() {
		h.mu.Lock()
		defer h.mu.Unlock()
		h.briefWaiting--
	}, true
}

// takeWaiter takes one of the copy waits; false when the agent, or all
// agents together, hold their most.
func (h *Handler) takeWaiter(agent string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.waiting == nil {
		h.waiting = map[string]int{}
	}
	if h.waiting[agent] >= copyWaitersPerAgent || h.waitingAll >= copyWaiters {
		return false
	}
	h.waiting[agent]++
	h.waitingAll++
	return true
}

func (h *Handler) giveWaiter(agent string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.waitingAll--
	if h.waiting[agent]--; h.waiting[agent] <= 0 {
		delete(h.waiting, agent)
	}
}

func pending() ([]requests.Reply, error) {
	return reply(copyAnswer{Attached: []string{}, Refused: []mirror.RefusedFile{}, Pending: true})
}

func answerCopy(agent string, cp mirror.Copy) ([]requests.Reply, error) {
	if cp.Sender != agent {
		return nil, errNotAgentMessage
	}
	a := copyAnswer{PostID: cp.PostID, Attached: cp.Attached, Refused: cp.Refused, Why: cp.Why}
	if a.Attached == nil {
		a.Attached = []string{}
	}
	if a.Refused == nil {
		a.Refused = []mirror.RefusedFile{}
	}
	return reply(a)
}

func reply(a copyAnswer) ([]requests.Reply, error) {
	body, err := json.Marshal(a)
	if err != nil {
		return nil, err
	}
	return []requests.Reply{{Result: body}}, nil
}
