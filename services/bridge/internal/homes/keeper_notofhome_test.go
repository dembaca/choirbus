package homes

import (
	"bytes"
	"context"
	"reflect"
	"strings"
	"testing"
)

// oidc is a member of the channel who logs in by OpenID with its own id as auth data, as the
// fakes bind accounts.
func oidc(uid string) MemberFacts {
	return MemberFacts{UserID: uid, AuthService: "oidc", AuthData: uid}
}

// #1429, ADR-043 point 10, RT-6.61 step 7: the report names the people in the home's channel
// who are not of the home, sorted, and leaves out the home's people, bots, the bridge's bot and
// accounts bound to no one. Nobody is removed.
func TestKeeperReportsThePeopleInTheChannelNotOfTheHome(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1"}
	f.own("a1", "u1")
	f.own("z9", "u9") // in the channel, of another home
	f.own("b2", "u2")
	f.bound["ub"] = "a-bot" // a bot, even one bound to a person
	f.members = []MemberFacts{oidc("u9"), oidc("u1"), {UserID: "botid"}, {UserID: "ub", AuthService: "oidc", AuthData: "ub", Bot: true},
		oidc("u-nobody"), {UserID: "u2", AuthService: "gitlab", AuthData: "u2"}, oidc("u2"), oidc("u2")}
	k := f.keeper(caught(bound("a", Active, "")), nil)
	k.Once(context.Background())
	want := PeopleReport{Added: 1, Missing: []Gap{}, NotOfHome: []string{"b2", "z9"}, Unbound: 2, MembersRead: true}
	if len(f.reports) != 1 || !reflect.DeepEqual(f.reports[0], want) {
		t.Fatalf("reports %+v", f.reports)
	}
	addedNone(t, f, "u9", "u2")
	k.aligned = nil // the next pass reads the same: no report again
	k.Once(context.Background())
	if len(f.reports) != 1 || f.membersAsk != 2 {
		t.Fatalf("a report that did not change was sent again: %+v (%d reads)", f.reports, f.membersAsk)
	}
	f.members = f.members[1:] // z9 is gone: a new report
	k.aligned = nil
	k.Once(context.Background())
	if len(f.reports) != 2 || !reflect.DeepEqual(f.reports[1].NotOfHome, []string{"b2"}) {
		t.Fatalf("reports %+v", f.reports)
	}
}

// Without a full read of the home's people (groups_unread, or none) the channel is not compared,
// and a channel whose members cannot be read is reported as not read, never as "none" (#1429).
func TestKeeperComparesTheChannelOnlyOnAFullRead(t *testing.T) {
	for _, tc := range []struct {
		name   string
		answer PeopleAnswer
		err    error
		asks   int
	}{
		{"groups unread", PeopleAnswer{Anchors: []string{"a1"}, GroupsUnread: true}, nil, 0},
		{"no people", PeopleAnswer{}, nil, 0},
		{"members not read", PeopleAnswer{Anchors: []string{"a1"}}, errRead, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newFakes()
			f.own("z9", "u9")
			f.members, f.membersErr = []MemberFacts{oidc("u9"), oidc("u-nobody")}, tc.err
			var buf bytes.Buffer
			k := f.keeper(caught(bound("a", Active, "")), &buf)
			rep, err := k.reportOf(t, tc.answer)
			if err != nil {
				t.Fatal(err)
			}
			got := compared{read: rep.MembersRead, notOfHome: rep.NotOfHome, asks: f.membersAsk, unbound: rep.Unbound}
			if !reflect.DeepEqual(got, compared{asks: tc.asks}) {
				t.Fatalf("%+v", got)
			}
			if tc.err != nil && !strings.Contains(buf.String(), "members of the home's channel are not read") {
				t.Fatalf("log %s", buf.String())
			}
		})
	}
}

// reportOf is the report of one pass over home "a" with this answer of the login service.
func (k *Keeper) reportOf(t *testing.T, a PeopleAnswer) (PeopleReport, error) {
	t.Helper()
	f := k.Dir.(fLogin).f
	f.answers = []PeopleAnswer{a}
	return k.join(context.Background(), "a", "chan-a")
}

// A channel with more people not of the home than one report takes names the first MaxNotOfHome.
func TestKeeperBoundsThePeopleNotOfTheHome(t *testing.T) {
	f := newFakes()
	for i := range MaxNotOfHome + 5 {
		uid := "u" + string(rune('a'+i/26)) + string(rune('a'+i%26))
		f.own("z"+uid, uid)
		f.members = append(f.members, oidc(uid))
	}
	k := f.keeper(caught(bound("a", Active, "")), nil)
	rep, err := k.reportOf(t, PeopleAnswer{Anchors: []string{"a1"}})
	if err != nil {
		t.Fatal(err)
	}
	got := compared{read: rep.MembersRead, notOfHome: rep.NotOfHome[:1], asks: len(rep.NotOfHome)}
	if want := (compared{read: true, notOfHome: []string{"zuaa"}, asks: MaxNotOfHome}); !reflect.DeepEqual(got, want) {
		t.Fatalf("%+v", got)
	}
}

// compared is what a test reads of a comparison: whether it was made, the first or all people
// not of the home, a count, and how many accounts are bound to no one.
type compared struct {
	read      bool
	notOfHome []string
	asks      int
	unbound   int
}

// A person whose identity was removed (the login service's identity record deleted, so no
// account is bound to them any more) does not vanish from the report: their account in the
// channel counts as unbound, and the report changes (#1429).
func TestKeeperCountsTheAccountOfARemovedIdentityAsUnbound(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1"}
	f.own("z9", "u9")
	f.members = []MemberFacts{oidc("u9")}
	k := f.keeper(caught(bound("a", Active, "")), nil)
	k.Once(context.Background())
	delete(f.bound, "u9") // the identity record is gone: Accounts.Bound answers ""
	k.aligned = nil
	k.Once(context.Background())
	var got []compared
	for _, r := range f.reports {
		got = append(got, compared{read: r.MembersRead, notOfHome: r.NotOfHome, unbound: r.Unbound})
	}
	want := []compared{{read: true, notOfHome: []string{"z9"}}, {read: true, unbound: 1}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("reports %+v", got)
	}
}

// addedNone fails when one of the accounts was added to a channel.
func addedNone(t *testing.T, f *fakes, uids ...string) {
	t.Helper()
	for _, a := range f.added {
		for _, uid := range uids {
			if strings.HasSuffix(a, "|"+uid) {
				t.Fatalf("%s, not of the home, was added: %v", uid, f.added)
			}
		}
	}
}
