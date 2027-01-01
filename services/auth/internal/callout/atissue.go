package callout

// A login sees only homes that are open when its credential is issued (RT-6.50 step 8): every
// login reads its homes again once it has made its consumers (a send-only login, which makes none,
// once it has written the person's directory entry), before its credential is encoded.
// A home of the first read that the second no longer holds loses its rights in the credential and
// its place in the consumers this login made (a console login); a member's login is then refused,
// since its sphere's agents are those of its homes. An agent's login is refused once that home's
// consumers are gone. A home closed after the second read is the sweep's: it starts after the
// home's record is written, so it finds the consumers this login made.

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"time"

	"github.com/nats-io/jwt/v2"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// LoginTrimmer takes homes out of the consumers a console login just made
// (consumers.Manager.TrimLogin).
type LoginTrimmer interface {
	TrimLogin(ctx context.Context, person, login string, homes []string) error
}

// AgentHomes deletes an agent's consumers of one home (consumers.Manager.DropHome).
type AgentHomes interface {
	DropHome(ctx context.Context, agent, home string) error
}

// ErrHomeClosed refuses an agent's login when a home granted to it is no longer open at the
// second read: its consumers of that home are gone, and the next login is granted without it. A
// member's login gets it when a home of its sphere is no longer open, once that home is out of its
// consumers, and every console login when such a home could not be taken out of them. A second read
// that fails is no such home: it refuses as the first read does (token.ErrDirectory, the deadline),
// with nothing trimmed or deleted.
var ErrHomeClosed = errors.New("login: a home granted to this login is no longer open at issue; log in again")

// personGrant is what a console login's credential grants: the homes its consumers read, its
// rights and the end of its answer right; noRecord are the homes its first read kept for want of
// a record (directory.WithNoRecord).
type personGrant struct {
	channels, readable []string
	rights             personRights
	answerUntil        int64
	noRecord           []string
}

// personLogin names one console login's consumers and its subject token.
type personLogin struct {
	person, login, tok string
	id                 consumers.Identity
}

// kept is old without what fresh no longer holds; a home only in fresh is not added, since the
// login made no consumer for it.
func kept(old, fresh []string) []string {
	return slices.DeleteFunc(slices.Clone(old), func(h string) bool { return !slices.Contains(fresh, h) })
}

// dropped is what old holds and now does not.
func dropped(old, now []string) []string {
	return slices.DeleteFunc(slices.Clone(old), func(h string) bool { return slices.Contains(now, h) })
}

// untilOf is the answer right's end: 0 once no home is left.
func untilOf(homes []string, until int64) int64 {
	if len(homes) == 0 {
		return 0
	}
	return until
}

// personIssue makes an operator's login consumers and then reads its homes again (personAtIssue).
func (s *Service) personIssue(ctx context.Context, uc *jwt.UserClaims, dir Persons, id token.Identity, pl personLogin,
	g personGrant) (personGrant, error) {
	if err := s.personConsumers(ctx, uc, pl.person, pl.id, pl.login, g.channels, g.readable); err != nil {
		return g, err
	}
	return s.personAtIssue(ctx, uc, dir, id, pl, g)
}

// personAtIssue is an operator's second read: the channels, the readable ones, the answerable
// homes and the person's own agents' homes, as at the first. The credential's publish rights are
// made anew from what both reads hold, and the homes the second no longer holds leave the login's
// consumers (trimAtIssue).
func (s *Service) personAtIssue(ctx context.Context, uc *jwt.UserClaims, dir Persons, id token.Identity, pl personLogin,
	g personGrant) (personGrant, error) {
	next, err := personAgain(ctx, dir, id, g)
	if err != nil {
		return g, err
	}
	next.answerUntil = untilOf(next.rights.homes, g.answerUntil)
	uc.Permissions.Pub = personPermissions(s.cfg.Subjects.Prefix, pl.tok, pl.login, next.rights).Pub
	gone := slices.Concat(dropped(g.channels, next.channels), dropped(g.readable, next.readable))
	return next, s.trimAtIssue(ctx, pl.person, pl.login, gone)
}

// HomesAgain is what a Persons offers for the second read by each home's record
// (directory.Persons.Again).
type HomesAgain interface {
	Again(ctx context.Context, who directory.Who, first directory.LoginHomes) (directory.LoginHomes, error)
}

// personAgain is an operator's second read, the role wish's homes included: by each home's record
// where the directory offers it (HomesAgain), else the first read's reads again; either keeps of
// the first read only what the second still gives.
func personAgain(ctx context.Context, dir Persons, id token.Identity, g personGrant) (personGrant, error) {
	next := g
	if a, ok := dir.(HomesAgain); ok {
		h, err := a.Again(ctx, whoOf(id), directory.LoginHomes{Visible: g.channels, Readable: g.readable,
			Answerable: g.rights.homes, Trust: g.rights.trust.owned, Wish: g.rights.wish.homes(), NoRecord: g.noRecord})
		if err != nil {
			return g, fmt.Errorf("%w: homes again: %v", token.ErrDirectory, err)
		}
		next.channels, next.readable, next.rights.homes, next.rights.trust.owned = h.Visible, h.Readable, h.Answerable, h.Trust
		next.rights.wish = g.rights.wish.keep(h.Wish)
		return next, nil
	}
	channels, readable, err := visibleAndReadable(ctx, dir, whoOf(id))
	if err != nil {
		return g, err
	}
	answerable, err := dir.Answerable(ctx, id.Subject)
	if err != nil {
		return g, fmt.Errorf("%w: answerable homes: %v", token.ErrDirectory, err)
	}
	owned, err := trustHomesAgain(ctx, dir, id, g.rights.trust.owned)
	if err != nil {
		return g, err
	}
	next.channels, next.readable = kept(g.channels, channels), kept(g.readable, readable)
	next.rights.homes = kept(g.rights.homes, answerable)
	next.rights.trust.owned = kept(g.rights.trust.owned, owned)
	if next.rights.wish, err = wishAgain(ctx, dir, id.Subject, g.rights.wish); err != nil {
		return g, err
	}
	return next, nil
}

// trustAgain is a send-only login's second read: its trust right keeps the person's own homes
// both reads hold, by each home's record where the directory offers it (HomesAgain), else by the
// trust homes read again.
func trustAgain(ctx context.Context, dir Persons, id token.Identity, owned, noRecord []string) ([]string, error) {
	if a, ok := dir.(HomesAgain); ok {
		h, err := a.Again(ctx, whoOf(id), directory.LoginHomes{Trust: owned, NoRecord: noRecord})
		if err != nil {
			return nil, fmt.Errorf("%w: homes again: %v", token.ErrDirectory, err)
		}
		return h.Trust, nil
	}
	now, err := trustHomesAgain(ctx, dir, id, owned)
	if err != nil {
		return nil, err
	}
	return kept(owned, now), nil
}

// trustHomesAgain reads the trust right's homes again, by the first read's rule (TrustHomes), when
// the first read gave a trust right.
func trustHomesAgain(ctx context.Context, dir Persons, id token.Identity, owned []string) ([]string, error) {
	th, ok := dir.(PersonTrustHomes)
	if len(owned) == 0 || !ok {
		return nil, nil
	}
	now, _, err := TrustHomes(ctx, th, whoOf(id))
	if err != nil {
		return nil, fmt.Errorf("%w: trust homes: %v", token.ErrDirectory, err)
	}
	return now, nil
}

// memberAtIssue is a member's second read (memberScope again): the answer right and the role wish
// keep the homes both reads hold. A sphere's home the second no longer holds leaves the login's consumers and
// refuses the login with ErrHomeClosed, as an agent's: the sphere's agents are those of its homes,
// so the next login reads the sphere anew, without that home and its agents.
func (s *Service) memberAtIssue(ctx context.Context, uc *jwt.UserClaims, dir memberDir, who directory.Who,
	now time.Time, pl personLogin, sp directory.Sphere, ans memberAnswer, wish wishRight) (memberAnswer, error) {
	homes, answer, wish, err := memberAgain(ctx, dir, who, now, sp, ans, wish)
	if err != nil {
		return ans, err
	}
	ans.homes = answer
	ans.until = untilOf(ans.homes, ans.until)
	uc.Permissions.Pub = memberPermissions(s.cfg.Subjects.Prefix, pl.tok, pl.login, ans, wish, s.cfg.Subjects.Req).Pub
	gone := dropped(sp.Homes, homes)
	if err := s.trimAtIssue(ctx, pl.person, pl.login, gone); err != nil || len(gone) == 0 {
		return ans, err
	}
	return ans, ErrHomeClosed
}

// memberAgain is a member's second read: the sphere's homes still the person's, the answer
// homes still open and of the sphere and the role wish's homes still open and owned by the person,
// by each home's record where the directory offers it
// (HomesAgain), else memberScope again.
func memberAgain(ctx context.Context, dir memberDir, who directory.Who, now time.Time, sp directory.Sphere,
	ans memberAnswer, wish wishRight) (homes, answer []string, wishNow wishRight, err error) {
	if a, ok := dir.Persons.(HomesAgain); ok {
		h, err := a.Again(ctx, who, directory.LoginHomes{Sphere: sp.Homes, Answerable: ans.homes, Wish: wish.homes(),
			NoRecord: ans.noRecord})
		if err != nil {
			return nil, nil, wish, fmt.Errorf("%w: homes again: %v", token.ErrDirectory, err)
		}
		return h.Sphere, kept(h.Answerable, h.Sphere), wish.keep(h.Wish), nil
	}
	again, ansAgain, err := memberScope(ctx, dir, who, now)
	if err != nil {
		return nil, nil, wish, err
	}
	if wish, err = wishAgain(ctx, dir.Persons, who.Sub, wish); err != nil {
		return nil, nil, wish, err
	}
	return again.Homes, kept(ans.homes, ansAgain.homes), wish, nil
}

// trimAtIssue takes the homes out of the consumers the console login made; when that fails (a
// consumer that cannot be trimmed is deleted, TrimLogin) the login is refused with ErrHomeClosed,
// which the client retries.
func (s *Service) trimAtIssue(ctx context.Context, person, login string, gone []string) error {
	if len(gone) == 0 {
		return nil
	}
	gone = slices.Compact(slices.Sorted(slices.Values(gone)))
	s.log.Info("auth callout", "event", "homes not open at issue", "person", person, "login", login, "homes", gone)
	c := s.consumerHook()
	if c == nil {
		return nil
	}
	lt, ok := c.(LoginTrimmer)
	if !ok {
		return fmt.Errorf("homes not open at issue: %w", ErrPersonPath)
	}
	if err := lt.TrimLogin(ctx, person, login, gone); err != nil {
		return fmt.Errorf("%w; its consumers could not all be trimmed: %v", ErrHomeClosed, err)
	}
	return nil
}

// agentConsumers makes the agent's consumers (reconcile) and then asks the memberships of its
// granted channels again. A channel no longer granted loses this login's consumers of it
// (AgentHomes) and refuses the login with ErrHomeClosed.
func (s *Service) agentConsumers(ctx context.Context, uc *jwt.UserClaims, agent string, id token.Identity,
	cid consumers.Identity, channels []string, home string, hello Hello) error {
	if err := s.reconcile(consumers.ReadsRemarks(consumers.AfterLoss(ctx, hello.Lost), readsRemarks(hello.Remarks)), uc, agent, id.Owner, cid, channels, home, hello.Since); err != nil {
		return err
	}
	member, err := s.memberships(ctx, id, channels)
	if err != nil {
		return fmt.Errorf("%w: membership: %v", token.ErrDirectory, err)
	}
	gone := slices.DeleteFunc(slices.Clone(channels), func(ch string) bool { return member[ch] })
	if len(gone) == 0 {
		return nil
	}
	s.log.Info("auth callout", "event", "homes not open at issue", "agent", agent, "homes", gone)
	if d, ok := s.consumerHook().(AgentHomes); ok {
		var errs []error
		for _, h := range gone {
			errs = append(errs, d.DropHome(ctx, agent, h))
		}
		if err := errors.Join(errs...); err != nil {
			return fmt.Errorf("%w; its consumers of the home could not all be removed: %v", ErrHomeClosed, err)
		}
	}
	return ErrHomeClosed
}
