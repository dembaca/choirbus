package callout

// The steps of a login between its first read and its credential's encoding.

import (
	"context"

	"github.com/nats-io/jwt/v2"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// personGrant is what a console login's credential grants: the homes its consumers read, its
// rights and the end of its answer right.
type personGrant struct {
	channels, readable []string
	rights             personRights
	answerUntil        int64
}

// personLogin names one console login's consumers and its subject token.
type personLogin struct {
	person, login, tok string
	id                 consumers.Identity
}

// personIssue makes an operator's login consumers (personConsumers).
func (s *Service) personIssue(ctx context.Context, uc *jwt.UserClaims, _ Persons, _ token.Identity, pl personLogin,
	g personGrant) (personGrant, error) {
	return g, s.personConsumers(ctx, uc, pl.person, pl.id, pl.login, g.channels, g.readable)
}

// agentConsumers makes the agent's consumers (reconcile).
func (s *Service) agentConsumers(ctx context.Context, uc *jwt.UserClaims, agent string, id token.Identity,
	cid consumers.Identity, channels []string, home string, hello Hello) error {
	return s.reconcile(consumers.AfterLoss(ctx, hello.Lost), uc, agent, id.Owner, cid, channels, home, hello.Since)
}
