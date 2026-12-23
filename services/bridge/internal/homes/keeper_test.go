// The keeper of the directory's homes in Mattermost: RT-6.50 steps 2 and 8 (#318).
package homes

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

type fakes struct {
	mu sync.Mutex

	events []string // every call in order, for order checks

	channels  map[string]ChannelFacts // name -> the channel that exists in Mattermost
	created   []string                // "name|display"
	purposes  []string                // the purpose of each create
	added     []string                // "channel|user", the adds that went through
	addErr    map[string]error        // user -> the add fails
	archived  []string
	archiveEr error
	createdID string

	lines   []string // "channel|text"
	lineErr error

	reported  []string // "home|id"
	reports   []PeopleReport
	reportErr error
	peopleErr error
	counts    map[string]int  // anchor -> how many accounts are bound (default: 1 with an owner, else 0)
	pending   map[string]bool // anchor -> its binding may still come
	people    []string
	unread    bool           // the answers say groups_unread
	answers   []PeopleAnswer // the next answers of People, then people and unread
	asked     int            // how often People was asked

	owners   map[string]string
	bound    map[string]string // uid -> the anchor its account is bound to (as oidc, auth data = uid)
	persons  map[string]PersonFacts
	accCaugh bool
	caughtQ  []bool // the first answers of Accounts.CaughtUp, then accCaugh

	notes    map[string]Note
	failMade bool // the next write of a note that sets Made fails

	adminOpen  bool  // the type the admin token reads: open to the team
	adminOpErr error // the admin token's read of the type fails
}

func newFakes() *fakes {
	return &fakes{
		channels: map[string]ChannelFacts{}, createdID: "newchan0123456789abcdefghi", owners: map[string]string{},
		bound: map[string]string{}, persons: map[string]PersonFacts{}, addErr: map[string]error{},
		accCaugh: true, notes: map[string]Note{}, people: []string{"a1", "a2", "a3"},
	}
}

// own gives an anchor a Mattermost account bound to it.
func (f *fakes) own(anchor, uid string) {
	f.owners[anchor] = uid
	f.bound[uid] = anchor
}

func (f *fakes) ev(format string, a ...any) {
	f.events = append(f.events, fmt.Sprintf(format, a...))
}

var errRead = errors.New("500")

func (f *fakes) index(event string) int {
	for i, e := range f.events {
		if e == event {
			return i
		}
	}
	return -1
}

type fAdmin struct{ f *fakes }

func (a fAdmin) HomeChannel(_ context.Context, name string) (ChannelFacts, bool, error) {
	a.f.mu.Lock()
	defer a.f.mu.Unlock()
	c, ok := a.f.channels[name]
	return c, ok, nil
}
func (a fAdmin) CreatePrivateChannel(_ context.Context, name, display, purpose string) (string, error) {
	a.f.mu.Lock()
	defer a.f.mu.Unlock()
	a.f.created = append(a.f.created, name+"|"+display)
	a.f.purposes = append(a.f.purposes, purpose)
	a.f.channels[name] = ChannelFacts{ID: a.f.createdID, Purpose: purpose}
	a.f.ev("create")
	return a.f.createdID, nil
}
func (a fAdmin) AddMember(_ context.Context, ch, user string) error {
	a.f.mu.Lock()
	defer a.f.mu.Unlock()
	a.f.ev("add %s", user)
	if err := a.f.addErr[user]; err != nil {
		return err
	}
	a.f.added = append(a.f.added, ch+"|"+user)
	return nil
}
func (a fAdmin) ChannelOpen(_ context.Context, ch string) (bool, error) {
	a.f.mu.Lock()
	defer a.f.mu.Unlock()
	a.f.ev("type %s", ch)
	return a.f.adminOpen, a.f.adminOpErr
}
func (a fAdmin) ArchiveChannel(_ context.Context, ch string) error {
	a.f.mu.Lock()
	defer a.f.mu.Unlock()
	a.f.ev("archive")
	if a.f.archiveEr != nil {
		return a.f.archiveEr
	}
	a.f.archived = append(a.f.archived, ch)
	return nil
}
func (a fAdmin) Person(_ context.Context, uid string) (PersonFacts, error) {
	a.f.mu.Lock()
	defer a.f.mu.Unlock()
	if p, ok := a.f.persons[uid]; ok {
		return p, nil
	}
	return PersonFacts{AuthService: "oidc", AuthData: uid, InTeam: true}, nil
}

type fPoster struct{ f *fakes }

func (p fPoster) Create(_ context.Context, ch, text, _ string, _ map[string]any) (string, error) {
	p.f.mu.Lock()
	defer p.f.mu.Unlock()
	p.f.lines = append(p.f.lines, ch+"|"+text)
	p.f.ev("line")
	return "", p.f.lineErr
}

type fLogin struct{ f *fakes }

func (l fLogin) ReportChatID(_ context.Context, home, id string) error {
	l.f.mu.Lock()
	defer l.f.mu.Unlock()
	l.f.reported = append(l.f.reported, home+"|"+id)
	l.f.ev("report")
	return l.f.reportErr
}
func (l fLogin) ReportPeople(_ context.Context, home, id string, rep PeopleReport) error {
	l.f.mu.Lock()
	defer l.f.mu.Unlock()
	l.f.reports = append(l.f.reports, rep)
	l.f.ev("people")
	return l.f.peopleErr
}
func (l fLogin) People(context.Context, string) (PeopleAnswer, error) {
	l.f.mu.Lock()
	defer l.f.mu.Unlock()
	l.f.asked++
	if len(l.f.answers) > 0 {
		a := l.f.answers[0]
		l.f.answers = l.f.answers[1:]
		return a, nil
	}
	return PeopleAnswer{Anchors: l.f.people, GroupsUnread: l.f.unread}, nil
}

type fAccounts struct{ f *fakes }

func (a fAccounts) Owner(anchor string) string { return a.f.owners[anchor] }
func (a fAccounts) Count(anchor string) int {
	if n, ok := a.f.counts[anchor]; ok {
		return n
	}
	if a.f.owners[anchor] != "" {
		return 1
	}
	return 0
}
func (a fAccounts) Pending(anchor string) bool { return a.f.pending[anchor] }
func (a fAccounts) Bound(uid, authService, authData string) string {
	if authService == "oidc" && authData == uid {
		return a.f.bound[uid]
	}
	return ""
}
func (a fAccounts) CaughtUp() bool {
	if len(a.f.caughtQ) > 0 {
		v := a.f.caughtQ[0]
		a.f.caughtQ = a.f.caughtQ[1:]
		return v
	}
	return a.f.accCaugh
}

type fNotes struct{ f *fakes }

func (n fNotes) HomeNote(_ context.Context, home string) (Note, bool, error) {
	n.f.mu.Lock()
	defer n.f.mu.Unlock()
	v, ok := n.f.notes[home]
	return v, ok, nil
}
func (n fNotes) SetHomeNote(_ context.Context, home string, v Note) error {
	n.f.mu.Lock()
	defer n.f.mu.Unlock()
	if n.f.failMade && v.Made != "" && n.f.notes[home].Made == "" {
		n.f.failMade = false
		n.f.ev("note-failed")
		return errors.New("kv down")
	}
	n.f.notes[home] = v
	if v.Intent != "" && v.Made == "" {
		n.f.ev("note-intent")
	} else {
		n.f.ev("note")
	}
	return nil
}

func (f *fakes) keeper(set *Set, logBuf *bytes.Buffer) *Keeper {
	var out = &bytes.Buffer{}
	if logBuf != nil {
		out = logBuf
	}
	return &Keeper{
		Set: set, Admin: fAdmin{f}, Bot: fPoster{f}, BotID: "botid", Dir: fLogin{f},
		Accounts: fAccounts{f}, Notes: fNotes{f},
		Log: slog.New(slog.NewTextHandler(out, nil)), Every: time.Hour,
	}
}

func caught(recs ...Record) *Set {
	s := Directory(nil)
	s.Begin()
	for _, r := range recs {
		s.Observe(r)
	}
	s.Commit()
	return s
}

func bound(home, state, id string) Record { return rec(home, state, true, id) }

func TestKeeperWaitsForTheSet(t *testing.T) {
	f := newFakes()
	s := Directory(nil)
	s.Begin()
	s.Observe(bound("a", Active, ""))
	k := f.keeper(s, nil)
	k.Once(context.Background())
	if len(f.created)+len(f.notes) != 0 {
		t.Fatal("acted before the set was caught up")
	}
}

func TestKeeperMakesTheChannelOfANewHome(t *testing.T) {
	f := newFakes()
	f.own("a1", "u1") // a2 has no account; a3 unknown
	r := bound("web-app", Active, "")
	r.Bindings[Product] = "web-chat"
	k := f.keeper(caught(r), nil)
	k.Once(context.Background())
	if !reflect.DeepEqual(f.created, []string{"web-chat|web-app"}) {
		t.Fatalf("created %v", f.created)
	}
	if f.notes["web-app"].Made != f.createdID {
		t.Fatalf("note %+v", f.notes["web-app"])
	}
	wantAdd := []string{f.createdID + "|botid", f.createdID + "|u1"}
	if !reflect.DeepEqual(f.added, wantAdd) {
		t.Fatalf("added %v", f.added)
	}
	if !reflect.DeepEqual(f.reported, []string{"web-app|" + f.createdID}) {
		t.Fatalf("reported %v", f.reported)
	}
	// order: the made channel is noted before the first join
	noteMade, firstAdd := -1, -1
	for i, e := range f.events {
		if e == "note" && f.notes["web-app"].Made != "" && noteMade < 0 && i > 0 && f.events[i-1] == "create" {
			noteMade = i
		}
		if strings.HasPrefix(e, "add") && firstAdd < 0 {
			firstAdd = i
		}
	}
	if noteMade < 0 || noteMade > firstAdd {
		t.Fatalf("note after create not before the joins: %v", f.events)
	}
	// the record still has no chat id: a second Once reuses the channel
	k.Once(context.Background())
	if len(f.created) != 1 {
		t.Fatalf("second channel created: %v", f.created)
	}
	if len(f.reported) != 2 || len(f.added) != 4 {
		t.Fatalf("second Once: reported %v added %v", f.reported, f.added)
	}
}

func TestKeeperWaitsForTheAccounts(t *testing.T) {
	f := newFakes()
	f.accCaugh = false
	k := f.keeper(caught(bound("a", Active, "")), nil)
	k.Once(context.Background())
	if len(f.created) != 0 || len(f.reported) != 0 {
		t.Fatal("created before the accounts were read")
	}
}

func TestKeeperNeverTakesOverAChannelItDidNotMake(t *testing.T) {
	f := newFakes()
	f.channels["a"] = ChannelFacts{ID: "existing", Purpose: "somebody's own"}
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	k.Once(context.Background())
	k.Once(context.Background())
	if len(f.created) != 0 || len(f.reported) != 0 || len(f.added) != 0 {
		t.Fatalf("acted: %v %v %v", f.created, f.reported, f.added)
	}
	if n := strings.Count(buf.String(), "did not make"); n != 1 {
		t.Fatalf("warning logged %d times: %s", n, buf.String())
	}
	if !strings.Contains(buf.String(), "level=WARN") {
		t.Fatal("not a warning")
	}
}

func TestKeeperWithoutAdminTokenWarns(t *testing.T) {
	f := newFakes()
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	k.Admin = nil
	k.Once(context.Background())
	if len(f.created) != 0 || !strings.Contains(buf.String(), "CB_BRIDGE_MM_ADMIN_TOKEN_FILE") {
		t.Fatalf("log %s", buf.String())
	}
}

func TestKeeperRetriesAFailedReport(t *testing.T) {
	f := newFakes()
	f.reportErr = errors.New("login down")
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	k.Once(context.Background())
	if len(f.reported) != 1 || !strings.Contains(buf.String(), "login down") {
		t.Fatalf("reported %v log %s", f.reported, buf.String())
	}
	f.reportErr = nil
	k.Once(context.Background())
	if len(f.reported) != 2 || len(f.created) != 1 {
		t.Fatalf("reported %v created %v", f.reported, f.created)
	}
}

func TestKeeperNotesAnExistingHomeWithoutALine(t *testing.T) {
	f := newFakes()
	k := f.keeper(caught(bound("a", Active, mmID)), nil)
	k.Once(context.Background())
	if len(f.lines)+len(f.created) != 0 {
		t.Fatalf("lines %v created %v", f.lines, f.created)
	}
	if f.notes["a"].State != Active {
		t.Fatalf("note %+v", f.notes["a"])
	}
}

func halted(home, by, why string, at int64) Record {
	r := bound(home, Halted, mmID)
	r.By, r.Why, r.At = by, why, at
	return r
}

func TestKeeperHaltLiftAndRehalt(t *testing.T) {
	f := newFakes()
	s := caught(bound("a", Active, mmID))
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)

	s.Observe(halted("a", "owner", "maintenance", 100))
	k.Once(ctx)
	if len(f.lines) != 1 || !strings.Contains(f.lines[0], "halted by its owner: `maintenance`") ||
		!strings.HasPrefix(f.lines[0], mmID+"|") {
		t.Fatalf("lines %v", f.lines)
	}
	if n := f.notes["a"]; n.State != Halted || n.At != 100 {
		t.Fatalf("note %+v", n)
	}
	k.Once(ctx)
	if len(f.lines) != 1 {
		t.Fatalf("second Once repeated: %v", f.lines)
	}

	s.Observe(halted("a", "admin", "", 200))
	k.Once(ctx)
	if len(f.lines) != 2 || !strings.Contains(f.lines[1], "an administrator") {
		t.Fatalf("lines %v", f.lines)
	}

	s.Observe(bound("a", Active, mmID))
	k.Once(ctx)
	if len(f.lines) != 3 || !strings.Contains(f.lines[2], "lifted") {
		t.Fatalf("lines %v", f.lines)
	}
}

func retired(home string, at int64) Record {
	r := bound(home, Retired, mmID)
	r.By, r.At = "owner", at
	return r
}

func TestKeeperRetires(t *testing.T) {
	f := newFakes()
	f.channels["a"] = ChannelFacts{ID: mmID}
	s := caught(bound("a", Active, mmID))
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)
	s.Observe(retired("a", 5))
	k.Once(ctx)
	if len(f.lines) != 1 || !strings.HasPrefix(f.lines[0], mmID+"|") || !strings.Contains(f.lines[0], "retired") {
		t.Fatalf("lines %v", f.lines)
	}
	if !reflect.DeepEqual(f.archived, []string{mmID}) || !f.notes["a"].Archived {
		t.Fatalf("archived %v note %+v", f.archived, f.notes["a"])
	}
	k.Once(ctx)
	if len(f.archived) != 1 {
		t.Fatalf("archived twice: %v", f.archived)
	}
}

func TestKeeperRetriesAFailedArchive(t *testing.T) {
	f := newFakes()
	f.archiveEr = errors.New("mm down")
	f.channels["a"] = ChannelFacts{ID: mmID}
	s := caught(retired("a", 5))
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)
	if len(f.archived) != 0 || f.notes["a"].Archived || len(f.lines) != 1 {
		t.Fatalf("archived %v note %+v lines %v", f.archived, f.notes["a"], f.lines)
	}
	f.archiveEr = nil
	k.Once(ctx)
	if len(f.archived) != 1 || !f.notes["a"].Archived || len(f.lines) != 1 {
		t.Fatalf("archived %v note %+v lines %v", f.archived, f.notes["a"], f.lines)
	}
}

func TestKeeperUnboundPostsNoLine(t *testing.T) {
	f := newFakes()
	s := caught(bound("a", Active, mmID))
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)
	r := rec("a", Active, false, mmID) // bindings {}
	s.Observe(r)
	k.Once(ctx)
	if len(f.lines) != 0 || f.notes["a"].State != unbound {
		t.Fatalf("lines %v note %+v", f.lines, f.notes["a"])
	}
}

func TestKeeperAFailingLineStopsNothing(t *testing.T) {
	f := newFakes()
	f.lineErr = errors.New("post refused")
	var buf bytes.Buffer
	k := f.keeper(caught(halted("a", "owner", "x", 1)), &buf)
	k.Once(context.Background())
	if f.notes["a"].State != Halted {
		t.Fatalf("note %+v", f.notes["a"])
	}
	if !strings.Contains(buf.String(), "post refused") {
		t.Fatalf("log %s", buf.String())
	}
}

func TestKeeperRun(t *testing.T) {
	f := newFakes()
	s := caught()
	k := f.keeper(s, nil) // Every is an hour
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); k.Run(ctx) }()
	s.Observe(bound("a", Active, mmID))
	deadline := time.Now().Add(5 * time.Second)
	for {
		f.mu.Lock()
		st := f.notes["a"].State
		f.mu.Unlock()
		if st == Active {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("no reaction to a change of the set")
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not end")
	}
}

func TestKeeperLeavesANATSOnlyHomeAlone(t *testing.T) {
	f := newFakes()
	k := f.keeper(caught(rec("nats-only", Active, false, ""), rec("nats-halted", Halted, false, "")), nil)
	k.Once(context.Background())
	if len(f.notes)+len(f.created)+len(f.lines) != 0 {
		t.Fatalf("acted on a home never bound: notes %v created %v lines %v",
			f.notes, f.created, f.lines)
	}
}

func TestKeeperInPinnedModeMakesNoChannel(t *testing.T) {
	f := newFakes()
	set := Pinned([]string{"pinned"}, func(context.Context, string) (string, error) {
		return "foundbyname0123456789abcde", nil
	})
	set.Begin()
	set.Observe(bound("pinned", Active, ""))
	set.Observe(bound("other", Active, ""))
	set.Commit()
	k := f.keeper(set, nil)
	k.Once(context.Background())
	if len(f.created) != 0 || len(f.reported) != 0 {
		t.Fatalf("pinned mode made %v, reported %v", f.created, f.reported)
	}
	if _, ok := f.notes["other"]; ok {
		t.Fatal("pinned mode looked after a home it does not pin")
	}
	// a pinned home's halt: its line goes to the channel found by name
	set.Observe(Record{V: 1, Channel: "pinned", State: Halted, By: "admin", At: 7,
		Bindings: map[string]string{Product: "pinned"}, ChatIDs: map[string]string{}})
	k.Once(context.Background())
	if len(f.lines) != 1 || !strings.HasPrefix(f.lines[0], "foundbyname0123456789abcde|") {
		t.Fatalf("lines %v", f.lines)
	}
}

func at(t0 time.Time, d time.Duration) func() time.Time { return func() time.Time { return t0.Add(d) } }

func TestKeeperDroppedBindingOfAForeignHomeIsNoted(t *testing.T) {
	f := newFakes()
	s := caught(bound("a", Active, mmID))
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)
	if f.notes["a"].Channel != mmID {
		t.Fatalf("the note did not remember the channel: %+v", f.notes["a"])
	}
	s.Observe(rec("a", Active, false, "")) // bindings {} and chat_ids {}
	k.Once(ctx)
	if len(f.lines) != 0 {
		t.Fatalf("lines %v", f.lines)
	}
	if f.notes["a"].State != unbound {
		t.Fatalf("note %+v", f.notes["a"])
	}
}

func pinnedSet(lookup func(context.Context, string) (string, error), recs ...Record) *Set {
	set := Pinned([]string{"pinned"}, lookup)
	set.Begin()
	for _, r := range recs {
		set.Observe(r)
	}
	set.Commit()
	return set
}

func TestKeeperPinnedHaltWaitsForAFailedLookup(t *testing.T) {
	f := newFakes()
	const found = "foundbyname0123456789abcde"
	failing := true // the channel found by name is kept once found, so it fails from the start
	set := pinnedSet(func(context.Context, string) (string, error) {
		if failing {
			return "", errors.New("mm unreachable")
		}
		return found, nil
	}, bound("pinned", Active, ""))
	var buf bytes.Buffer
	k := f.keeper(set, &buf)
	ctx := context.Background()
	k.Once(ctx)
	if _, ok := f.notes["pinned"]; ok {
		t.Fatalf("noted while its channel is unknown: %+v", f.notes["pinned"])
	}
	set.Observe(Record{V: 1, Channel: "pinned", State: Halted, By: "owner", At: 7,
		Bindings: map[string]string{Product: "pinned"}, ChatIDs: map[string]string{}})
	k.Once(ctx)
	if len(f.lines) != 0 || f.notes["pinned"].State != "" {
		t.Fatalf("lines %v note %+v", f.lines, f.notes["pinned"])
	}
	if !strings.Contains(buf.String(), "mm unreachable") {
		t.Fatalf("no warning: %s", buf.String())
	}
	failing = false
	k.Once(ctx)
	if len(f.lines) != 1 || !strings.HasPrefix(f.lines[0], found+"|") {
		t.Fatalf("lines %v", f.lines)
	}
	if f.notes["pinned"].State != Halted {
		t.Fatalf("note %+v", f.notes["pinned"])
	}
}

func TestKeeperNotesTheIntentBeforeTheCreateAndAdoptsAfterAFailedNote(t *testing.T) {
	f := newFakes()
	f.failMade = true
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	ctx := context.Background()
	k.Once(ctx)
	ni, cr := f.index("note-intent"), f.index("create")
	if ni < 0 || cr < 0 || ni > cr {
		t.Fatalf("the intent is not noted before the create: %v", f.events)
	}
	intent := f.notes["a"].Intent
	if intent == "" || f.notes["a"].Made != "" {
		t.Fatalf("note %+v", f.notes["a"])
	}
	if len(f.purposes) != 1 || !strings.Contains(f.purposes[0], intent) {
		t.Fatalf("purposes %v, intent %q", f.purposes, intent)
	}
	if len(f.reported) != 0 {
		t.Fatalf("reported before the note: %v", f.reported)
	}
	k.Once(ctx)
	if len(f.created) != 1 {
		t.Fatalf("a second channel: %v", f.created)
	}
	if strings.Contains(buf.String(), "did not make") {
		t.Fatalf("a clash: %s", buf.String())
	}
	if !reflect.DeepEqual(f.reported, []string{"a|" + f.createdID}) || f.notes["a"].Made != f.createdID {
		t.Fatalf("reported %v note %+v", f.reported, f.notes["a"])
	}
}

func TestKeeperAChannelWithoutTheIntentIsAClash(t *testing.T) {
	for name, facts := range map[string]ChannelFacts{
		"another purpose": {ID: "other", Purpose: "made by hand"},
		"archived":        {ID: "other", Purpose: "The choirbus home a (bridge-mine)", DeleteAt: 9},
	} {
		t.Run(name, func(t *testing.T) {
			f := newFakes()
			f.notes["a"] = Note{Intent: "bridge-mine"}
			f.channels["a"] = facts
			var buf bytes.Buffer
			k := f.keeper(caught(bound("a", Active, "")), &buf)
			k.Once(context.Background())
			if len(f.created) != 0 || len(f.reported) != 0 || !strings.Contains(buf.String(), "did not make") {
				t.Fatalf("created %v reported %v log %s", f.created, f.reported, buf.String())
			}
		})
	}
}

func TestKeeperJoinSkipsAPersonWhoseAddFails(t *testing.T) {
	f := newFakes()
	f.own("a1", "u1")
	f.own("a2", "u2")
	f.own("a3", "u3")
	f.addErr["u2"] = errors.New("forbidden")
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	k.Once(context.Background())
	want := []string{f.createdID + "|botid", f.createdID + "|u1", f.createdID + "|u3"}
	if !reflect.DeepEqual(f.added, want) {
		t.Fatalf("added %v", f.added)
	}
	if !reflect.DeepEqual(f.reported, []string{"a|" + f.createdID}) {
		t.Fatalf("reported %v", f.reported)
	}
	if !strings.Contains(buf.String(), "not added") {
		t.Fatalf("log %s", buf.String())
	}
}

func TestKeeperJoinSkipsAPersonWhoMayNotBeAdded(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1", "a2", "a3", "a4", "a5"}
	for i, a := range f.people {
		f.own(a, fmt.Sprintf("u%d", i+1))
	}
	f.persons["u2"] = PersonFacts{AuthService: "oidc", AuthData: "u2", InTeam: true, Deleted: true}
	f.persons["u3"] = PersonFacts{AuthService: "oidc", AuthData: "u3", InTeam: true, Bot: true}
	f.persons["u4"] = PersonFacts{AuthService: "oidc", AuthData: "u4"} // not in the team
	f.bound["u5"] = "somebody-else"                                    // its proof gives another anchor
	k := f.keeper(caught(bound("a", Active, "")), nil)
	k.Once(context.Background())
	want := []string{f.createdID + "|botid", f.createdID + "|u1"}
	if !reflect.DeepEqual(f.added, want) {
		t.Fatalf("added %v", f.added)
	}
	if !reflect.DeepEqual(f.reported, []string{"a|" + f.createdID}) {
		t.Fatalf("reported %v", f.reported)
	}
}

func TestKeeperAddsLaterPeopleOnlyEveryPeopleEvery(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1"}
	f.own("a1", "u1")
	f.own("a2", "u2")
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	s := caught(bound("a", Active, ""))
	k := f.keeper(s, nil)
	k.Now = at(t0, 0)
	ctx := context.Background()
	k.Once(ctx)
	if len(f.reported) != 1 || len(f.added) != 2 {
		t.Fatalf("reported %v added %v", f.reported, f.added)
	}
	s.Observe(bound("a", Active, f.createdID)) // the login service wrote the id
	f.people = []string{"a1", "a2"}
	k.Now = at(t0, PeopleEvery-time.Minute)
	k.Once(ctx)
	if len(f.added) != 2 {
		t.Fatalf("added before PeopleEvery: %v", f.added)
	}
	k.Now = at(t0, PeopleEvery)
	k.Once(ctx)
	if len(f.added) != 5 || f.added[4] != f.createdID+"|u2" {
		t.Fatalf("added %v", f.added)
	}
	k.Once(ctx)
	if len(f.added) != 5 {
		t.Fatalf("added again at once: %v", f.added)
	}
}

// #318 (the manage page's walk): a person whose account becomes bound after
// the home's people were added (their first agent logs in) is added at once
// once the accounts tell so (PeopleAgain, from AccountsChanged), not only after
// PeopleEvery.
func TestKeeperAddsAPersonAtOnceWhenTheirAccountIsBound(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1", "a2"}
	f.own("a1", "u1") // a2 has no account record yet
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	s := caught(bound("a", Active, ""))
	k := f.keeper(s, nil)
	k.Now = at(t0, 0)
	ctx := context.Background()
	k.Once(ctx)
	s.Observe(bound("a", Active, f.createdID))
	if want := []string{f.createdID + "|botid", f.createdID + "|u1"}; !reflect.DeepEqual(f.added, want) {
		t.Fatalf("added %v", f.added)
	}
	f.own("a2", "u2") // a2's first agent logged in: its record and proof came
	k.Now = at(t0, time.Minute)
	k.Once(ctx)
	if len(f.added) != 2 {
		t.Fatalf("added before the accounts told: %v", f.added)
	}
	k.PeopleAgain()
	k.Once(ctx)
	if n := len(f.added); n != 5 || f.added[n-1] != f.createdID+"|u2" {
		t.Fatalf("added %v", f.added)
	}
	k.Once(ctx)
	if len(f.added) != 5 {
		t.Fatalf("added again without a cause: %v", f.added)
	}
}

// Run takes AccountsChanged as a cause to add the people again.
func TestKeeperRunAddsPeopleWhenTheAccountsChange(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1"}
	f.own("a1", "u1")
	s := caught(bound("a", Active, ""))
	k := f.keeper(s, nil)
	changed := make(chan struct{}, 1)
	k.AccountsChanged = changed
	k.Every = time.Hour
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); k.Run(ctx) }()
	waitFor := func(what string, cond func() bool) {
		t.Helper()
		for i := 0; i < 200; i++ {
			f.mu.Lock()
			ok := cond()
			f.mu.Unlock()
			if ok {
				return
			}
			time.Sleep(10 * time.Millisecond)
		}
		t.Fatalf("no %s", what)
	}
	// the channel made and its people added: the bot and u1
	waitFor("channel made", func() bool { return len(f.reported) == 1 && len(f.added) == 2 })
	time.Sleep(50 * time.Millisecond)
	f.mu.Lock()
	n := len(f.added)
	f.mu.Unlock()
	if n != 2 {
		t.Fatalf("added again without a cause: %d", n)
	}
	changed <- struct{}{} // the people are added again at once, within the hour of Every
	waitFor("people added again", func() bool { return len(f.added) == 4 })
	cancel()
	<-done
}

func TestKeeperHaltReasonIsDefused(t *testing.T) {
	f := newFakes()
	k := f.keeper(caught(halted("a", "owner", "first\nsecond\t`code` @channel a\u258db", 1)), nil)
	k.Once(context.Background())
	if len(f.lines) != 1 {
		t.Fatalf("lines %v", f.lines)
	}
	want := "`first second 'code' @\u200bchannel a\u258fb`"
	if !strings.Contains(f.lines[0], want) {
		t.Fatalf("line %q lacks %q", f.lines[0], want)
	}
	if strings.Contains(f.lines[0], "@channel") || strings.ContainsAny(f.lines[0], "\n\u258d") {
		t.Fatalf("not defused: %q", f.lines[0])
	}
}

func TestKeeperAnAdminsHaltInTheSameSecondPostsANewLine(t *testing.T) {
	f := newFakes()
	s := caught(halted("a", "owner", "x", 100))
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)
	s.Observe(halted("a", "admin", "x", 100))
	k.Once(ctx)
	if len(f.lines) != 2 || !strings.Contains(f.lines[0], "its owner") || !strings.Contains(f.lines[1], "an administrator") {
		t.Fatalf("lines %v", f.lines)
	}
	if f.notes["a"].By != "admin" {
		t.Fatalf("note %+v", f.notes["a"])
	}
}

func TestKeeperRetirementWithoutTheAdminTokenSaysNothingOfArchiving(t *testing.T) {
	f := newFakes()
	k := f.keeper(caught(retired("a", 5)), nil)
	k.Admin = nil
	k.Once(context.Background())
	if len(f.lines) != 1 || !strings.Contains(f.lines[0], "retired") || strings.Contains(f.lines[0], "archived") {
		t.Fatalf("lines %v", f.lines)
	}
	if len(f.archived) != 0 || f.notes["a"].Archived {
		t.Fatalf("archived %v note %+v", f.archived, f.notes["a"])
	}
}

func retiredBoundTo(home, name string) Record {
	r := retired(home, 5)
	r.Bindings[Product] = name
	return r
}

func TestKeeperCountsAnArchivedChannelAsArchived(t *testing.T) {
	f := newFakes()
	f.channels["chat-a"] = ChannelFacts{ID: mmID, DeleteAt: 12345}
	k := f.keeper(caught(retiredBoundTo("a", "chat-a")), nil)
	k.Once(context.Background())
	if len(f.archived) != 0 || f.index("archive") >= 0 || !f.notes["a"].Archived {
		t.Fatalf("archived %v note %+v events %v", f.archived, f.notes["a"], f.events)
	}
}

func TestKeeperNeverArchivesAChannelThatIsNotTheHomes(t *testing.T) {
	f := newFakes()
	f.channels["chat-a"] = ChannelFacts{ID: "zzzzzzzzzz0123456789zzzzzz"}
	var buf bytes.Buffer
	k := f.keeper(caught(retiredBoundTo("a", "chat-a")), &buf)
	k.Once(context.Background())
	if len(f.archived) != 0 || f.index("archive") >= 0 || f.notes["a"].Archived {
		t.Fatalf("archived %v note %+v", f.archived, f.notes["a"])
	}
	if !strings.Contains(buf.String(), "level=WARN") || !strings.Contains(buf.String(), "not archived") {
		t.Fatalf("log %s", buf.String())
	}
}

func TestKeeperReportsNothingWhenTheAccountsGoAwayMidPass(t *testing.T) {
	f := newFakes()
	f.caughtQ = []bool{true, false} // before the join, after it
	k := f.keeper(caught(bound("a", Active, "")), nil)
	ctx := context.Background()
	k.Once(ctx)
	if len(f.created) != 1 || len(f.reported) != 0 {
		t.Fatalf("created %v reported %v", f.created, f.reported)
	}
	k.Once(ctx)
	if len(f.created) != 1 || len(f.reported) != 1 {
		t.Fatalf("created %v reported %v", f.created, f.reported)
	}
}

func TestKeeperLogsTheSameTroubleAgainOnceItWasCleared(t *testing.T) {
	f := newFakes()
	f.reportErr = errors.New("login down")
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	ctx := context.Background()
	k.Once(ctx)
	k.Once(ctx)
	if n := strings.Count(buf.String(), "login down"); n != 1 {
		t.Fatalf("logged %d times: %s", n, buf.String())
	}
	f.reportErr = nil
	k.Once(ctx) // a pass that succeeds clears the warning
	f.reportErr = errors.New("login down")
	k.Once(ctx)
	if n := strings.Count(buf.String(), "login down"); n != 2 {
		t.Fatalf("logged %d times: %s", n, buf.String())
	}
}

func TestKeeperChecksTheDirectorysIDBeforeActingOnIt(t *testing.T) {
	f := newFakes()
	const mistyped = "mistyped01234567890abcdefg"
	set := Directory(func(context.Context, string) (string, error) { return "therealone0123456789abcdef", nil })
	set.Begin()
	set.Observe(bound("web-app", Halted, mistyped))
	set.Commit()
	var buf bytes.Buffer
	k := f.keeper(set, &buf)
	k.Once(context.Background())
	if len(f.lines)+len(f.added) != 0 {
		t.Fatalf("acted on an id that is not the team's channel: lines %v added %v", f.lines, f.added)
	}
	if !strings.Contains(buf.String(), "is not the team's channel") {
		t.Fatalf("no warning: %s", buf.String())
	}
}

func TestKeeperLeavesAReservedNameAlone(t *testing.T) {
	f := newFakes()
	k := f.keeper(caught(bound("presence", Active, "")), nil)
	k.Once(context.Background())
	if len(f.created)+len(f.reported)+len(f.notes) != 0 {
		t.Fatalf("looked after a home named presence: created %v reported %v", f.created, f.reported)
	}
}

// ADR-016 decision 4: the keeper posts no line and adds no people into an open channel of a home that is not public.
func TestKeeperPostsNothingIntoAnOpenChannelOfAHomeThatIsNotPublic(t *testing.T) {
	f := newFakes()
	f.people = []string{"anchor1"}
	f.own("anchor1", "u1")
	open := true
	f.adminOpen = true // the admin token reads the same channel (#1179): one cache for both
	s := caught(bound("a", Active, mmID))
	s.WithOpen(func(context.Context, string) (bool, error) { return open, nil })
	k := f.keeper(s, nil)
	ctx := context.Background()
	k.Once(ctx)
	s.Observe(halted("a", "owner", "maintenance", 100))
	k.Once(ctx)
	if len(f.lines) != 0 {
		t.Fatalf("a halt line into an open channel of a home that is not public: %v", f.lines)
	}
	if _, err := k.join(ctx, "a", mmID); !errors.Is(err, ErrOpenChannel) {
		t.Fatalf("people joined into an open channel: %v", err)
	}
	// the channel is private (or the reading ran out): the keeper writes again
	open = false
	s.ChannelChanged(mmID)
	k.line(ctx, "a", mmID, "x")
	if len(f.lines) != 1 {
		t.Fatalf("no line after the channel became private: %v", f.lines)
	}
}

// #1179: the bridge bot cannot read a private channel it is not in yet (Mattermost answers 403),
// so the keeper reads a new home's channel type with the admin token before it joins the bot:
// the channel gets its bot and people, and the check that it is not open (ADR-016 decision 4)
// still runs before anyone is added.
func TestKeeperReadsANewPrivateChannelsTypeWithTheAdminToken(t *testing.T) {
	f := newFakes()
	f.own("a1", "u1")
	s := caught(bound("web-app", Active, ""))
	s.WithOpen(func(context.Context, string) (bool, error) {
		return false, errors.New("GET /api/v4/channels/x: 403 Forbidden") // the bot, not in the channel
	})
	k := f.keeper(s, nil)
	k.Once(context.Background())
	got := [][]string{f.added, f.reported}
	want := [][]string{{f.createdID + "|botid", f.createdID + "|u1"}, {"web-app|" + f.createdID}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("added and reported %v, events %v", got, f.events)
	}
	var order []string // the admin token's type reads and the bot's join, in order
	for _, e := range f.events {
		if strings.HasPrefix(e, "type ") || e == "add botid" {
			order = append(order, e)
		}
	}
	if !reflect.DeepEqual(order, []string{"type " + f.createdID, "add botid"}) {
		t.Fatalf("the type is not read once with the admin token before the bot joins: %v", f.events)
	}
}

// The admin token's read keeps ADR-016 decision 4: a channel it reads as open, or a read that
// fails, gets neither the bot nor people, and no chat id is reported.
func TestKeeperJoinsNobodyWhenTheAdminTokenReadsAnOpenChannel(t *testing.T) {
	for _, x := range []struct {
		name string
		open bool
		err  error
		want error // what join answers
	}{
		{name: "open", open: true, want: ErrOpenChannel},
		{name: "unread", err: errRead, want: errRead},
	} {
		t.Run(x.name, func(t *testing.T) {
			f := newFakes()
			f.own("a1", "u1")
			f.adminOpen, f.adminOpErr = x.open, x.err
			k := f.keeper(caught(bound("web-app", Active, "")), nil)
			k.Once(context.Background())
			if len(f.added) != 0 || len(f.reported) != 0 {
				t.Fatalf("added %v, reported %v", f.added, f.reported)
			}
			_, err := k.join(context.Background(), "web-app", f.createdID)
			if !errors.Is(err, x.want) {
				t.Fatalf("join: %v", err)
			}
		})
	}
}

// The creator who is not in the channel gets a reason, not silence (#1192, RT-6.50 step 12).
// RT-6.42 step 3 (the binding by proof decides who lands in the channel), RT-6.50 step 12.
func TestKeeperReportsWhoItCouldNotAddAndWhy(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1", "a2", "a3", "a4", "a5", "a6", "a7"}
	f.own("a1", "u1")                  // added
	f.counts = map[string]int{"a3": 2} // two accounts, so none is taken
	f.own("a4", "u4")                  // deactivated
	f.persons["u4"] = PersonFacts{AuthService: "oidc", AuthData: "u4", InTeam: true, Deleted: true}
	f.own("a5", "u5") // not in the team
	f.persons["u5"] = PersonFacts{AuthService: "oidc", AuthData: "u5"}
	f.own("a6", "u6") // a bot
	f.persons["u6"] = PersonFacts{AuthService: "oidc", AuthData: "u6", InTeam: true, Bot: true}
	f.own("a7", "u7") // Mattermost refuses the add
	f.addErr["u7"] = errors.New("forbidden")
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	k.Once(context.Background())
	want := PeopleReport{Added: 1, Missing: []Gap{
		{"a2", WhyNoAccount}, {"a3", WhyAmbiguous}, {"a4", WhyDeactivated},
		{"a5", WhyNotInTeam}, {"a6", WhyBot}, {"a7", WhyAddFailed},
	}}
	if len(f.reports) != 1 || !reflect.DeepEqual(f.reports[0], want) {
		t.Fatalf("reports %+v", f.reports)
	}
	if !strings.Contains(buf.String(), "level=WARN") || !strings.Contains(buf.String(), "a2: no_account") {
		t.Fatalf("log %s", buf.String())
	}
}

// A later pass tells the login service only what changed, and only once the records settled.
func TestKeeperReportsALaterChangeOnceAndWaitsForPendingAccounts(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1", "a2"}
	f.own("a1", "u1")
	f.pending = map[string]bool{"a2": true}
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	s := caught(bound("a", Active, ""))
	k := f.keeper(s, nil)
	k.Now = at(t0, 0)
	ctx := context.Background()
	k.Once(ctx) // the channel is made and its id reported; a2 may still be bound: no people report yet
	s.Observe(bound("a", Active, f.createdID))
	if len(f.reported) != 1 || len(f.reports) != 0 {
		t.Fatalf("reported %v reports %+v", f.reported, f.reports)
	}
	k.Now = at(t0, 20*time.Minute)
	k.Once(ctx)
	if len(f.reports) != 0 {
		t.Fatalf("a gap that may still close was reported: %+v", f.reports)
	}
	f.own("a2", "u2") // a2 logs in to Mattermost and the sweep settled
	f.pending = nil
	k.PeopleAgain()
	k.Once(ctx)
	if len(f.reports) != 1 || f.reports[0].Added != 2 || len(f.reports[0].Missing) != 0 {
		t.Fatalf("reports %+v", f.reports)
	}
	k.Once(ctx) // same result: nothing more is sent
	if len(f.reports) != 1 {
		t.Fatalf("reported again without a change: %+v", f.reports)
	}
	f.pending = map[string]bool{"a2": true}
	f.owners["a2"], f.counts = "", map[string]int{"a2": 0} // the account went away again; its anchor is pending
	k.PeopleAgain()
	k.Once(ctx)
	if len(f.reports) != 1 {
		t.Fatalf("a gap that may still close was reported: %+v", f.reports)
	}
}

// A failing people report never keeps the chat id back: a login service of an older release
// refuses a request above 256 bytes, and the home must still get its id (#1192 review).
func TestKeeperReportsTheIDAloneBeforeThePeople(t *testing.T) {
	f := newFakes()
	f.people = []string{"a1", "a2", "a3", "a4"}
	f.own("a1", "u1")
	f.peopleErr = errors.New("request too large")
	var buf bytes.Buffer
	k := f.keeper(caught(bound("a", Active, "")), &buf)
	k.Once(context.Background())
	if len(f.reported) != 1 || !strings.HasPrefix(f.reported[0], "a|") {
		t.Fatalf("the id was not reported alone: %v", f.reported)
	}
	if !strings.Contains(buf.String(), "the people of the channel are not reported") {
		t.Fatalf("log %s", buf.String())
	}
}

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

// RT-6.61 step 7: an unread answer enters its direct members and removes nobody, also not a
// person an earlier answer brought through a group: the keeper has no removal at all.
func TestKeeperAnUnreadAnswerRemovesNobody(t *testing.T) {
	f := newFakes()
	f.own("a1", "u1")
	f.own("g1", "ug1")
	t0 := time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	f.answers = []PeopleAnswer{{Anchors: []string{"a1", "g1"}}, {Anchors: []string{"a1"}, GroupsUnread: true}}
	k, _ := provisioned(t, f, nil, at(t0, 0))
	f.events = nil
	k.Now = at(t0, PeopleEvery)
	k.Once(context.Background())
	var adds []string
	for _, e := range f.events {
		if strings.HasPrefix(e, "add ") {
			adds = append(adds, e)
		}
	}
	if want := []string{"add botid", "add u1"}; !reflect.DeepEqual(adds, want) {
		t.Fatalf("the direct members not entered: %v", f.events)
	}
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
	if f.asked != 3 || len(f.reports) != 1 || len(f.reports[0].Missing) != 2 {
		t.Fatalf("asked %d, reports %+v", f.asked, f.reports)
	}
	if n := strings.Count(logs.String(), "not in its channel"); n != 1 {
		t.Fatalf("warned %d times: %s", n, logs.String())
	}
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
