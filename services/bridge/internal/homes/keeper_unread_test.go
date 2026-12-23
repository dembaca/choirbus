// The keeper's retries after an answer with groups_unread: RT-6.61 step 7 (#1328).
package homes

import (
	"bytes"
	"context"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

// RT-6.61 step 7: the retries cover the login service's background read of a group and land
// within the cache that read fills.
func TestKeeperUnreadRetriesCoverTheGroupReadAndItsCache(t *testing.T) {
	if UnreadRetries*UnreadRetryEvery < groupReadFor || UnreadRetryEvery >= groupCacheFor {
		t.Fatalf("%d retries every %v do not cover a read of %v within a cache of %v",
			UnreadRetries, UnreadRetryEvery, groupReadFor, groupCacheFor)
	}
}

// provisioned is a keeper whose home "a" has its channel made (People asked once), and the set
// holds its id.
func provisioned(t *testing.T, f *fakes, logBuf *bytes.Buffer, now func() time.Time) (*Keeper, *Set) {
	t.Helper()
	s := caught(bound("a", Active, ""))
	k := f.keeper(s, logBuf)
	k.Now = now
	k.Once(context.Background())
	s.Observe(bound("a", Active, f.createdID))
	if f.asked != 1 {
		t.Fatalf("asked %d times to make the channel", f.asked)
	}
	return k, s
}

func (f *fakes) askedNow() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.asked
}

func (f *fakes) hasAdded(entry string) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Contains(f.added, entry)
}

// RT-6.61 step 7: an answer with groups_unread is asked again soon, and Run wakes for it; the
// group's people of the next answer are added.
func TestKeeperAsksAgainSoonAfterGroupsUnread(t *testing.T) {
	f := newFakes()
	f.own("a1", "u1")
	f.own("g1", "ug1") // a person of the home's group
	f.answers = []PeopleAnswer{{Anchors: []string{"a1"}, GroupsUnread: true}}
	f.people = []string{"a1", "g1"}
	k, _ := provisioned(t, f, nil, nil)
	if f.hasAdded(f.createdID + "|ug1") {
		t.Fatal("a group person added from an unread answer")
	}
	k.RetryEvery = 5 * time.Millisecond // Every is an hour: only the retry wakes Run
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); k.Run(ctx) }()
	defer func() { cancel(); <-done }()
	deadline := time.Now().Add(5 * time.Second)
	for !f.hasAdded(f.createdID + "|ug1") {
		if time.Now().After(deadline) {
			t.Fatalf("the group person never came: asked %d", f.askedNow())
		}
		time.Sleep(2 * time.Millisecond)
	}
}

// RT-6.61 step 7: a group that stays unread is asked again 6 times, every UnreadRetryEvery, then
// every PeopleEvery, with one log line.
func TestKeeperAsksAnUnreadHomeSixTimesThenEveryPeopleEvery(t *testing.T) {
	f := newFakes()
	f.unread = true
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	var logs bytes.Buffer
	k, _ := provisioned(t, f, &logs, at(t0, 0))
	ctx := context.Background()
	k.Now = at(t0, UnreadRetryEvery-time.Second)
	k.Once(ctx)
	if f.asked != 1 {
		t.Fatalf("asked again before %v: %d", UnreadRetryEvery, f.asked)
	}
	for i := 1; i <= UnreadRetries+1; i++ {
		k.Now = at(t0, time.Duration(i)*UnreadRetryEvery)
		k.Once(ctx)
	}
	if f.asked != 1+UnreadRetries {
		t.Fatalf("asked %d times, want %d", f.asked, 1+UnreadRetries)
	}
	if n := strings.Count(logs.String(), "stayed unread"); n != 1 {
		t.Fatalf("logged %d times: %s", n, logs.String())
	}
	last := time.Duration(UnreadRetries) * UnreadRetryEvery
	k.Now = at(t0, last+PeopleEvery-time.Second)
	k.Once(ctx)
	if f.asked != 1+UnreadRetries {
		t.Fatalf("asked before PeopleEvery: %d", f.asked)
	}
	k.Now = at(t0, last+PeopleEvery)
	k.Once(ctx)
	if f.asked != 2+UnreadRetries || strings.Count(logs.String(), "stayed unread") != 1 {
		t.Fatalf("asked %d, logs %s", f.asked, logs.String())
	}
}

// addsOf is the members the keeper entered, in its events.
func addsOf(events []string) []string {
	var adds []string
	for _, e := range events {
		if strings.HasPrefix(e, "add ") {
			adds = append(adds, e)
		}
	}
	return adds
}

// RT-6.61 step 7: an unread answer enters its direct members and removes nobody, also not a
// person an earlier answer brought through a group.
func TestKeeperAnUnreadAnswerEntersTheDirectMembers(t *testing.T) {
	f := newFakes()
	f.own("a1", "u1")
	f.own("g1", "ug1")
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	f.answers = []PeopleAnswer{{Anchors: []string{"a1", "g1"}}, {Anchors: []string{"a1"}, GroupsUnread: true}}
	k, _ := provisioned(t, f, nil, at(t0, 0))
	f.events = nil
	k.Now = at(t0, PeopleEvery)
	k.Once(context.Background())
	if want := []string{"add botid", "add u1"}; !reflect.DeepEqual(addsOf(f.events), want) {
		t.Fatalf("the direct members not entered: %v", f.events)
	}
}

// RT-6.61 step 7: the keeper removes nobody, after an unread answer neither: its Admin has no
// method to remove a member at all (ADR-016 decision 5).
func TestKeeperRemovesNobody(t *testing.T) {
	admin := reflect.TypeFor[Admin]()
	for i := range admin.NumMethod() {
		if name := admin.Method(i).Name; strings.Contains(name, "Remove") || strings.Contains(name, "Kick") {
			t.Fatalf("the keeper's admin can remove a member: %s", name)
		}
	}
}

// RT-6.61 step 7: a shutdown while a home is asked again ends Run and with it the retries.
func TestKeeperShutdownEndsTheRetries(t *testing.T) {
	f := newFakes()
	f.unread = true
	k, _ := provisioned(t, f, nil, nil)
	k.RetryEvery = time.Millisecond
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); k.Run(ctx) }()
	deadline := time.Now().Add(5 * time.Second)
	for f.askedNow() < 3 {
		if time.Now().After(deadline) {
			t.Fatalf("not asked again: %d", f.askedNow())
		}
		time.Sleep(time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not end")
	}
	n := f.askedNow()
	time.Sleep(10 * time.Millisecond)
	if f.askedNow() != n {
		t.Fatalf("asked after the shutdown: %d then %d", n, f.askedNow())
	}
}

// A home asked again after groups_unread that is no longer joined (halted, dropped) does not
// wake Run for ever: its retry is dropped once it is a minute overdue.
func TestKeeperDropsTheRetryOfAHomeNoLongerJoined(t *testing.T) {
	f := newFakes()
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	k := f.keeper(caught(), nil)
	k.Now = at(t0, 0)
	k.mark("a", true)
	if k.retryAfter() == nil {
		t.Fatal("no wake for a retry")
	}
	k.Now = at(t0, UnreadRetryEvery+time.Minute+time.Second)
	if k.retryAfter() != nil {
		t.Fatal("an overdue retry still wakes Run")
	}
}

// RT-6.61 step 7: an answer with groups_unread while a retry is still to come neither reports nor
// warns: the last report stands, and a full answer after it reports nothing new.
func TestKeeperAnUnreadAnswerKeepsTheFullReport(t *testing.T) {
	f := newFakes() // a1 (direct) and g1 (a group's) have no account
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	f.answers = []PeopleAnswer{{Anchors: []string{"a1", "g1"}}, {Anchors: []string{"a1"}, GroupsUnread: true}}
	f.people = []string{"a1", "g1"}
	var logs bytes.Buffer
	k, _ := provisioned(t, f, &logs, at(t0, 0))
	k.Now = at(t0, PeopleEvery)
	k.Once(context.Background())
	k.Now = at(t0, PeopleEvery+UnreadRetryEvery)
	k.Once(context.Background())
	if f.asked != 3 || !onlyTheFullReport(f.reports) {
		t.Fatalf("asked %d, reports %+v", f.asked, f.reports)
	}
	if n := strings.Count(logs.String(), "not in its channel"); n != 1 {
		t.Fatalf("warned %d times: %s", n, logs.String())
	}
}

// onlyTheFullReport says whether the one report sent is the full one, both people missing.
func onlyTheFullReport(reports []PeopleReport) bool {
	return len(reports) == 1 && len(reports[0].Missing) == 2
}

// RT-6.61 step 7: a group that stays unread is reported once, after the last retry, over rounds.
func TestKeeperReportsAStayingUnreadHomeOnceAfterTheLastRetry(t *testing.T) {
	f := newFakes()
	f.unread = true
	f.people = []string{"a1"} // no account
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	var logs bytes.Buffer
	k, _ := provisioned(t, f, &logs, at(t0, 0))
	if len(f.reports) != 0 {
		t.Fatalf("reported while a retry is due: %+v", f.reports)
	}
	round := time.Duration(UnreadRetries)*UnreadRetryEvery + PeopleEvery
	for r := range 3 {
		for i := 1; i <= UnreadRetries; i++ {
			if len(f.reports) != min(r, 1) {
				t.Fatalf("round %d retry %d: reports %+v", r, i, f.reports)
			}
			k.Now = at(t0, time.Duration(r)*round+time.Duration(i)*UnreadRetryEvery)
			k.Once(context.Background())
		}
		if len(f.reports) != 1 {
			t.Fatalf("round %d: reports %+v", r, f.reports)
		}
		k.Now = at(t0, time.Duration(r+1)*round)
		k.Once(context.Background())
	}
	if n := strings.Count(logs.String(), "not in its channel"); n != 1 {
		t.Fatalf("warned %d times: %s", n, logs.String())
	}
}
