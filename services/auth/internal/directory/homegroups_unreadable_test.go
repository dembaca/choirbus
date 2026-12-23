package directory

// RT-6.61 (the reviewer's fourth point): an unreadable group record of one home grants nothing
// through groups for that home only; every other home is granted as usual.

import (
	"errors"
	"testing"
)

// pushUnreadable puts a value of another kind onto teamhome's group key.
func pushUnreadable(t *testing.T, s *Store) uint64 {
	t.Helper()
	rev, err := s.kv.Put(ctx(t), homeGroupsPrefix+"teamhome", []byte(`{"name":"teamhome","groups":[],"sub":"x"}`))
	must(t, err)
	return rev
}

func TestAnUnreadableGroupRecordLocksOutOnlyItsOwnHome(t *testing.T) {
	s := groupLab(t)
	_, err := s.PutChannel(ctx(t), Channel{Name: "otherhome", Owner: "sub-owner", Members: []string{"sub-owner", "sub-g"}}, 0)
	must(t, err)
	rev := pushUnreadable(t, s)
	got, err := s.MembershipsOf(ctx(t), groupMember("/teams/alpha"), []string{"teamhome", "otherhome"})
	must(t, err)
	want(t, got["otherhome"], "the direct member's home was not granted: %v", got)
	want(t, !got["teamhome"], "an unreadable record granted its home: %v", got)
	_, have, found, err := s.HomeGroups(ctx(t), "teamhome")
	want(t, errors.Is(err, ErrUnreadableGroups), "the read: %v", err)
	want(t, found && have == rev, "the unreadable record's revision: %v %d, want %d", found, have, rev)
}
