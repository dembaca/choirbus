package callout

// The owner's role wish (RT-6.70 step 2, ADR-026's amendment of 2026-12-30): a home's owner wishes,
// from the console, that one of their own agents in that home coordinate or review. The console's
// server publishes the wish on the login's own connection, so the right is a NATS check of "only the
// owner's own agents": two fixed subjects per own agent in each home the login's person owns.

import (
	"context"
	"fmt"
	"slices"
	"strings"

	"github.com/nats-io/jwt/v2"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// WishToken is the second token of a role wish's subject,
// <presence>.wish.<home>.<agent>.<role>.<anchor> (RT-6.70): six tokens, the prefix one of them, so
// no presence (three tokens) and no four-token record reads as one.
const WishToken = "wish"

// RoleToken is the second token of the crown holder's role record, <presence>.role.<home>.<agent>
// (RT-6.70 step 5): four tokens, the agent's own name last, published only in its home (permissions).
const RoleToken = "role"

// wishRoles are the role tokens of a wish's subject: one subject per role, so the two wishes for one
// agent do not overwrite each other in PRESENCE (last per subject).
var wishRoles = []string{"crown", "reviewer"}

// WishSubject is the subject the person with the anchor token tok publishes a wish for role of agent
// in home on.
func WishSubject(presence, home, agent, role, tok string) string {
	return presence + "." + WishToken + "." + home + "." + agent + "." + role + "." + tok
}

// PersonWishTargets is what a Persons offers beyond Persons to give a person the wish right
// (directory.Persons.WishTargets): their own running agents in the homes they own, at most
// directory.WishTargetsMax, and how many were cut. A directory without it grants no wish right
// (fail closed).
type PersonWishTargets interface {
	WishTargets(ctx context.Context, sub string) ([]directory.WishTarget, int, error)
}

// The service's directory gives the wish right: without the method every login would lose it
// quietly (fail closed), so the build says so.
var _ PersonWishTargets = directory.Persons{}

// wishRight is what a person's credential may publish a role wish for: the targets' wish subjects
// under prefix, the presence subject prefix.
type wishRight struct {
	prefix  string
	targets []directory.WishTarget
}

// wishRightOf reads the person's wish targets at every issue, so an agent started since the last
// credential is in the next one (RT-6.70 step 1). Neither the fresh-login window nor the TRUST
// stream counts: a click works at any time in the login. A read that fails refuses the credential,
// as the other directory reads of an issue do; a cut at directory.WishTargetsMax never does, it
// logs one line with the number cut.
func (s *Service) wishRightOf(ctx context.Context, dir Persons, sub string) (wishRight, error) {
	wd, ok := dir.(PersonWishTargets)
	if !ok {
		return wishRight{}, nil
	}
	targets, cut, err := wd.WishTargets(ctx, sub)
	if err != nil {
		return wishRight{}, fmt.Errorf("%w: wish targets: %v", token.ErrDirectory, err)
	}
	if cut > 0 {
		s.log.Info("auth callout", "event", "wish targets cut", "sub", sub, "cut", cut, "max", directory.WishTargetsMax)
	}
	return wishRight{prefix: s.cfg.Subjects.Presence, targets: targets}, nil
}

// homes are the homes of w's targets, each once, sorted.
func (w wishRight) homes() []string {
	hs := make([]string, 0, len(w.targets))
	for _, t := range w.targets {
		hs = append(hs, t.Home)
	}
	return slices.Compact(slices.Sorted(slices.Values(hs)))
}

// keep is w with only the targets whose home homes holds: a login sees only homes that are open
// when its credential is issued (RT-6.50 step 8).
func (w wishRight) keep(homes []string) wishRight {
	w.targets = slices.DeleteFunc(slices.Clone(w.targets), func(t directory.WishTarget) bool {
		return !slices.Contains(homes, t.Home)
	})
	return w
}

// wishAgain is the wish right's second read where the directory offers no HomesAgain: the targets
// whose home the person's wish targets, read again, still hold. A read that fails is the error.
func wishAgain(ctx context.Context, dir Persons, sub string, w wishRight) (wishRight, error) {
	wd, ok := dir.(PersonWishTargets)
	if len(w.targets) == 0 || !ok {
		return w, nil
	}
	now, _, err := wd.WishTargets(ctx, sub)
	if err != nil {
		return w, fmt.Errorf("%w: wish targets: %v", token.ErrDirectory, err)
	}
	return w.keep(wishRight{targets: now}.homes()), nil
}

// allowWishes allows, for each target whose home is a channel token and whose agent an agent's
// name, exactly the two wish subjects under the person's own anchor token tok: no wildcard in any
// position, and nothing for a target that fails a check or an anchor token that is no owner token.
func allowWishes(list *jwt.StringList, w wishRight, tok string) {
	if w.prefix == "" || !isOwnerToken(tok) {
		return
	}
	for _, t := range w.targets {
		if checkToken(t.Home) != nil || !nameRE.MatchString(t.Agent) {
			continue
		}
		for _, role := range wishRoles {
			list.Add(WishSubject(w.prefix, t.Home, t.Agent, role, tok))
		}
	}
}

// isOwnerToken says whether tok is an anchor in its subject form, as ownerToken writes it: never
// "-", a wildcard or a dot.
func isOwnerToken(tok string) bool {
	return tok != "-" && ownerToken(strings.ReplaceAll(tok, "~", ".")) == tok
}
