package admin

import (
	"context"
	"errors"
	"net/http"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// afterMandateCheck is a test's seam between the named home's check and the
// write of the mandate; nothing in production.
var afterMandateCheck = func() {}

// open says the home is neither halted nor retired.
func open(c directory.Channel) bool { return c.Halt == nil && c.Retired == nil }

// stands says the named home was found and is open.
func stands(c directory.Channel, found bool) bool { return found && open(c) }

// names says the entry's mandate names the home.
func names(c directory.Channel, home string) bool {
	return c.Agents != nil && c.Agents.Mandate != nil && c.Agents.Mandate.Home == home
}

// dropMandatesNaming ends every mandate that names the home just halted or
// retired (ADR-023 point 6, #1134): a mandate lives in the entry of the home it
// binds and names another home whose 👑 holds it, so the halt of the named home
// does not reach it, and its lift would bring the mandate back. Each entry is
// written on its own with its revision; one that changed meanwhile is read
// again, a failure is logged (the scan is not part of the request's answer).
func (h *handler) dropMandatesNaming(ctx context.Context, name string) {
	chs, err := h.store.ListChannels(ctx)
	if err != nil {
		h.cfg.Log.Warn("mandates naming a closed home not ended", "channel", name, "reason", err.Error())
		return
	}
	for _, c := range chs {
		if !names(c, name) {
			continue
		}
		if err := h.dropMandate(ctx, mandateRef{of: c.Name, named: name}); err != nil {
			h.cfg.Log.Warn("mandate naming a closed home not ended", "channel", c.Name, "named", name, "reason", err.Error())
		}
	}
}

// mandateRef names a mandate: the home `of` that holds it and the home `named` it names.
type mandateRef struct{ of, named string }

// dropMandate ends the mandate of the home ref.of when it still names ref.named;
// an error says it stands.
func (h *handler) dropMandate(ctx context.Context, ref mandateRef) error {
	for range writeRetries {
		done, err := h.dropOnce(ctx, ref)
		if done || err != nil {
			return err
		}
	}
	return directory.ErrConflict
}

// dropOnce is one try of dropMandate: done when there is nothing left to end
// or it is ended, not done (no error) when the entry changed meanwhile.
func (h *handler) dropOnce(ctx context.Context, ref mandateRef) (bool, error) {
	c, rev, found, err := h.store.Channel(ctx, ref.of)
	if err != nil {
		return false, err
	}
	if !found || !names(c, ref.named) {
		return true, nil
	}
	c.Agents = c.Agents.WithoutMandate()
	_, err = h.store.PutChannel(ctx, c, rev)
	if errors.Is(err, directory.ErrConflict) {
		return false, nil
	}
	if err == nil {
		h.cfg.Log.Info("mandate ended: the home it names is closed", "channel", ref.of, "named", ref.named)
	}
	return err == nil, err
}

// mandateStillOpen looks at the home a mandate names once the mandate is
// written: a halt or retirement that came between mandateAllowed's check and
// the write was scanned before the mandate stood, so this side ends the
// mandate itself and answers 409 (#1134). With the halt side's scan after its
// write and this look after ours, one of them sees the other. A mandate that
// could not be ended answers 503, never 409 over a mandate that stands.
func (h *handler) mandateStillOpen(ctx context.Context, home string, p agentsPlan) *deny {
	if p.mandate == nil {
		return nil
	}
	ctx = context.WithoutCancel(ctx)
	target, _, found, err := h.store.Channel(ctx, p.mandate.Home)
	if err == nil && stands(target, found) {
		return nil
	}
	if derr := h.dropMandate(ctx, mandateRef{of: home, named: p.mandate.Home}); derr != nil || err != nil {
		h.cfg.Log.Warn("mandate not kept, not ended either", "channel", home, "named", p.mandate.Home)
		return &deny{http.StatusServiceUnavailable, "mandate: the named home could not be checked; try again"}
	}
	return &deny{http.StatusConflict, "mandate: that home is halted or retired"}
}
