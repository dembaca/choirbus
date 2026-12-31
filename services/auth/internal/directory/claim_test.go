package directory

import (
	"context"
	"errors"

	"github.com/nats-io/nats.go/jetstream"
)

// claimAccount makes `name` the chat account of `product` of the identity
// `sub`, also when another identity holds that name: the index key is moved to
// `sub` and the old holder's record loses the name; the move says which `sub`
// it was taken from (From "" when it was free or already sub's). The identity
// must exist (ErrNoIdentity). A login never takes a held name (ADR-032 point
// 3, ClaimFreeAccount) and an administrator's confirmed move is PutAccount, so
// only the tests of the move's machinery (beginMove, settle, finishAccount,
// which PutAccount shares) drive a move this way, without a revision.
func (s *Store) claimAccount(ctx context.Context, sub, product, name string) (AccountMove, error) {
	if err := checkKey(sub); err != nil {
		return AccountMove{}, err
	}
	key, err := accountKey(product, name)
	if err != nil {
		return AccountMove{}, err
	}
	if _, _, ok, err := s.Identity(ctx, sub); err != nil {
		return AccountMove{}, err
	} else if !ok {
		return AccountMove{}, ErrNoIdentity
	}
	released := ""
	for range 5 {
		_, err := s.kv.Create(ctx, key, []byte(sub))
		if err == nil {
			return s.settle(ctx, sub, product, name, "", released, true)
		}
		if !errors.Is(err, jetstream.ErrKeyExists) {
			return AccountMove{Released: released}, err
		}
		e, err := s.kv.Get(ctx, key)
		if errors.Is(err, jetstream.ErrKeyNotFound) {
			continue // deleted meanwhile: create it
		}
		if err != nil {
			return AccountMove{Released: released}, err
		}
		from := string(e.Value())
		if from == sub {
			return s.settle(ctx, sub, product, name, "", released, false)
		}
		r, err := s.beginMove(ctx, product, name, from, sub)
		if r != "" {
			released = r
		}
		if err != nil {
			return AccountMove{Released: released}, err
		}
		if err := accountStep("before key"); err != nil {
			return AccountMove{Released: released}, err
		}
		if _, err := s.kv.Update(ctx, key, []byte(sub), e.Revision()); err != nil {
			if isWrongSequence(err) {
				continue
			}
			return AccountMove{Released: released}, err
		}
		return s.settle(ctx, sub, product, name, from, released, true)
	}
	return AccountMove{Released: released}, ErrConflict
}
