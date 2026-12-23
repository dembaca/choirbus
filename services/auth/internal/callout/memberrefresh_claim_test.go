package callout

// RT-6.61 (the reviewer's fifth point): the member refresh reads the login's claim inside the
// person's lock, so a login noted while the refresh waited for the lock is the one it reads.

import (
	"context"
	"slices"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// lockedRefresher is a MemberRefresher whose lock is taken only after a new login of the same
// person noted its claim, as one that held the lock first would.
type lockedRefresher struct {
	svc   *Service
	fresh claimed
}

func (lockedRefresher) MemberLogins(context.Context) ([]consumers.MemberLogin, error) {
	return nil, nil
}

func (l lockedRefresher) RefreshMember(ctx context.Context, _, login string, read func(context.Context) (consumers.MemberSphere, error)) (bool, error) {
	l.svc.members.claims.note(login, l.fresh)
	_, err := read(ctx)
	return err == nil, err
}

// claimSphere is a GroupSphere that keeps the claim it was read with.
type claimSphere struct{ claim *[]string }

func (claimSphere) Sphere(context.Context, string) (directory.Sphere, error) {
	return directory.Sphere{}, nil
}

func (c claimSphere) SphereOf(_ context.Context, who directory.Who) (directory.Sphere, error) {
	*c.claim = who.Claim
	return directory.Sphere{}, nil
}

func TestTheMemberRefreshReadsTheClaimInsideThePersonsLock(t *testing.T) {
	l := newLab(t)
	l.svc.SetHomeGroups(allowedGroups(t, "/teams/alpha\n/teams/beta\n"))
	l.svc.members.claims.note("login1", liveClaim("sub-ann", time.Minute))
	fresh := claimed{sub: "sub-ann", claim: []string{"/teams/beta"}, until: time.Now().Add(time.Minute).Unix()}
	var got []string
	ml := consumers.MemberLogin{Person: "person-ann~k", Login: "login1", Sub: "sub-ann"}
	l.svc.refreshMember(context.Background(), lockedRefresher{svc: l.svc, fresh: fresh}, claimSphere{claim: &got}, ml)
	want(t, slices.Equal(got, []string{"/teams/beta"}), "the sphere was read with %v, not the claim noted before the lock", got)
}
