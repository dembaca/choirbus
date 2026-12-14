package consumers

import "context"

// Verified is what one reconcile made or checked and the credential may therefore read:
// Trust says that the agent's trust consumer was made or checked for its current home in this
// very login (ADR-024). A trust consumer this login could not remove or update may still carry
// another home's objects, so the credential's deliver.<agent>.trust is denied unless Trust
// (callout.denyTrust), as deliver.<agent>.goals is unless ReconcileGoals says so (RT-6.46 step 4).
// It is passed in the context, so concurrent logins of one agent each read their own.
type Verified struct{ Trust bool }

type verifiedKey struct{}

// WithVerified returns ctx with a new Verified that ReconcileGoals fills in.
func WithVerified(ctx context.Context) (context.Context, *Verified) {
	v := &Verified{}
	return context.WithValue(ctx, verifiedKey{}, v), v
}

func verifiedOf(ctx context.Context) *Verified {
	v, _ := ctx.Value(verifiedKey{}).(*Verified)
	return v
}
