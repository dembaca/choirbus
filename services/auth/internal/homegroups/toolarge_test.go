package homegroups

// #1432 (RT-6.61 step 7): the bound of MaxGroupMembers holds per home's group. Past it the group is
// ErrGroupTooLarge, so it drops out alone; past the member group's bound no group is read, and that
// is never ErrGroupTooLarge.

import (
	"context"
	"errors"
	"testing"
)

func TestAHomesGroupPastItsBoundIsTooLargeButTheMemberGroupIsNot(t *testing.T) {
	r := newFakeRealm(map[string][]string{"/bus": {"a"}, "/big": make([]string, MaxGroupMembers+1),
		"/small": {"a"}})
	e := NewExpander(r, "/bus")
	_, err := e.GroupMembers(context.Background(), "/big")
	want(t, errors.Is(err, ErrGroupTooLarge), "a home's group past its bound: %v", err)
	want(t, errors.Is(err, ErrTooMany), "a group too large is no longer ErrTooMany: %v", err)
	r.groups["/bus"] = make([]string, MaxMemberGroup+1)
	_, err = e.GroupMembers(context.Background(), "/small")
	want(t, errors.Is(err, ErrTooMany), "the member group past its bound: %v", err)
	want(t, !errors.Is(err, ErrGroupTooLarge), "the member group past its bound reads as one group too large: %v", err)
}
