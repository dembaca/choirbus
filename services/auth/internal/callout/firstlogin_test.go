package callout

// #1537 (RT-6.43 step 1, RT-6.50 step 1): two sign-ins of the same new person at
// the same time. The account index entry is written before the identity's record
// lists the name; directory.SetAccountStepForTest runs code exactly there.

import (
	"errors"
	"testing"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

func emptyDirectory(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, _ := personLab(t)
	js, err := jetstream.New(c.nc)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := directory.Open(ctx5(t), js, "", false)
	if err != nil {
		t.Fatal(err)
	}
	c.svc.SetAnchors(directory.Anchors{Store: dir})
	return c, dir
}

// atKeyMoved runs f once, when the next write of an account name has made the
// index entry and not yet the identity's record.
func atKeyMoved(t *testing.T, f func() error) {
	t.Helper()
	ran := false
	t.Cleanup(directory.SetAccountStepForTest(func(step string) error {
		if step != "key moved" || ran {
			return nil
		}
		ran = true
		return f()
	}))
}

func TestTwoFirstSignInsOfTheSamePersonAtOnceBothGetIn(t *testing.T) {
	c, dir := emptyDirectory(t)
	id := token.Identity{Subject: "sub-eve", Owner: "eve"}
	second := errors.New("the second sign-in never ran")
	atKeyMoved(t, func() error {
		second = c.svc.EnrolMember(ctx5(t), id)
		return nil
	})
	if err := c.svc.EnrolMember(ctx5(t), id); err != nil {
		t.Fatalf("the first sign-in: %v", err)
	}
	if second != nil {
		t.Fatalf("the second sign-in: %v", second)
	}
	sub, state, err := dir.ResolveName(ctx5(t), "mattermost", "eve")
	if err != nil {
		t.Fatal(err)
	}
	if got, want := [2]any{sub, state}, [2]any{"sub-eve", directory.NameHeld}; got != want {
		t.Fatalf("eve's name %v, want %v", got, want)
	}
}

// refusedAndNothingWritten: the sign-in of `id` is refused for its name, its
// identity is not made and the name's index entry stays as it was.
func refusedAndNothingWritten(t *testing.T, c *cl, dir *directory.Store, id token.Identity) {
	t.Helper()
	_, _, known, _ := dir.Identity(ctx5(t), id.Subject)
	sub, rev, _, _, err := dir.Account(ctx5(t), "mattermost", id.Owner)
	if err != nil {
		t.Fatal(err)
	}
	if err := c.svc.EnrolMember(ctx5(t), id); !errors.Is(err, ErrNameHeld) {
		t.Fatalf("%s as %s: %v, want ErrNameHeld", id.Subject, id.Owner, err)
	}
	if _, _, after, _ := dir.Identity(ctx5(t), id.Subject); after != known {
		t.Fatal("the refusal wrote the identity")
	}
	s, r, _, _, err := dir.Account(ctx5(t), "mattermost", id.Owner)
	if err != nil {
		t.Fatal(err)
	}
	if got, was := [2]any{s, r}, [2]any{sub, rev}; got != was {
		t.Fatalf("the refusal wrote the index: %v, was %v", got, was)
	}
}

func TestANameHalfWrittenForAnotherIdentityStaysRefused(t *testing.T) {
	c, dir := emptyDirectory(t)
	atKeyMoved(t, func() error {
		refusedAndNothingWritten(t, c, dir, token.Identity{Subject: "sub-other", Owner: "eve"})
		return nil
	})
	if err := c.svc.EnrolMember(ctx5(t), token.Identity{Subject: "sub-eve", Owner: "eve"}); err != nil {
		t.Fatal(err)
	}
}

func TestANameMovingToAnotherIdentityStaysRefused(t *testing.T) {
	c, dir := emptyDirectory(t)
	eve := token.Identity{Subject: "sub-eve", Owner: "eve"}
	if err := c.svc.EnrolMember(ctx5(t), eve); err != nil {
		t.Fatal(err)
	}
	if err := c.svc.EnrolMember(ctx5(t), token.Identity{Subject: "sub-new", Owner: "new"}); err != nil {
		t.Fatal(err)
	}
	_, rev, _, _, err := dir.Account(ctx5(t), "mattermost", "eve")
	if err != nil {
		t.Fatal(err)
	}
	atKeyMoved(t, func() error { // the old holder signs in while the name moves away
		refusedAndNothingWritten(t, c, dir, eve)
		return nil
	})
	if _, err := dir.PutAccount(ctx5(t), "sub-new", "mattermost", "eve", rev); err != nil {
		t.Fatal(err)
	}
}

func TestAnOpenClaimOnTheNameStaysRefused(t *testing.T) {
	c, dir := emptyDirectory(t)
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "walk", Owner: "sub-x"}, 0); err != nil {
		t.Fatal(err)
	}
	if err := dir.AddPending(ctx5(t), "eve", "walk"); err != nil {
		t.Fatal(err)
	}
	refusedAndNothingWritten(t, c, dir, token.Identity{Subject: "sub-eve", Owner: "eve"})
}
