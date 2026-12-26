package homes

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"time"
)

// The Mattermost side of the directory's homes (#318, ADR-023 points 4 and
// 6), carried out by the Keeper:
//
//   - A new home bound to mattermost without a chat id (RT-6.50 step 2): the
//     bridge notes an intent, makes a private channel of the binding's name
//     with the admin token (its purpose names the intent, so a crash between
//     the create and the note finds it again), joins its own bot, adds the
//     home's people (below) and reports the id to the login service, which
//     writes chat_ids once. A channel of that name the bridge did not make is
//     never taken over: the home waits, and the log names the clash once.
//   - The people of a carried home are added again every PeopleEvery, and at
//     once when an account becomes bound anew (AccountsChanged), never
//     removed (ADR-016 decision 5): the owner and members the login service
//     names, each by the account its record binds with the binding's proof
//     (as a person's post is bound, #266), in the team, active and no bot.
//   - A halt: one line in the channel saying who halted it and why. Nothing is
//     carried until the lift, which gets a line too. The home's mandate is
//     ended by the login service (ADR-029), and the bridge serves no record
//     for a home it does not carry.
//   - A retirement: a line, and the channel is archived.
//   - A binding dropped: the last channel id known is kept in the note, since
//     a dropped binding takes the chat id with it.
//
// What it did is noted per home in the bridge's bucket (Note), so
// a restart repeats nothing.

// ChannelFacts are what the keeper reads of a channel.
type ChannelFacts struct {
	ID       string
	Purpose  string
	DeleteAt int64
}

// PersonFacts are what the keeper reads of an account with the admin token.
type PersonFacts struct {
	AuthService, AuthData string
	Deleted, Bot, InTeam  bool
}

// MemberFacts are what the keeper reads of a member of a home's channel with the admin token:
// the account, how it logs in (the binding's proof, as in PersonFacts) and whether it is a bot.
type MemberFacts struct {
	UserID, AuthService, AuthData string
	Bot                           bool
}

// MaxChannelMembers is how many members of a home's channel the keeper reads at most; a channel
// with more counts as not read (members_read false), never as read in part (#1429).
const MaxChannelMembers = 2000

// MaxNotOfHome is how many people one report names as not of the home: with MaxGaps gaps beside
// them the report stays within the 32 KiB a login service takes per request (#1429).
const MaxNotOfHome = 100

// Admin is what the admin token does in Mattermost.
type Admin interface {
	HomeChannel(ctx context.Context, name string) (ChannelFacts, bool, error)
	CreatePrivateChannel(ctx context.Context, name, display, purpose string) (string, error)
	AddMember(ctx context.Context, channelID, userID string) error
	// ChannelOpen: whether the channel is open to the team (anything but type P), read with the
	// admin token, which reads a private channel the bridge bot is not in yet (#1179).
	ChannelOpen(ctx context.Context, channelID string) (bool, error)
	// ChannelMembers are the channel's members, every page up to MaxChannelMembers; an error when
	// they cannot be read or there are more (#1429).
	ChannelMembers(ctx context.Context, channelID string) ([]MemberFacts, error)
	ArchiveChannel(ctx context.Context, channelID string) error
	Person(ctx context.Context, userID string) (PersonFacts, error)
}

// Poster writes a line in a channel as the bridge bot.
type Poster interface {
	Create(ctx context.Context, channelID, text, rootID string, props map[string]any) (string, error)
}

// LoginService is the login service's two requests for the bridge.
type LoginService interface {
	ReportChatID(ctx context.Context, home, id string) error
	// ReportPeople reports the channel's id and who the bridge added and who it could not (#1192).
	ReportPeople(ctx context.Context, home, id string, rep PeopleReport) error
	People(ctx context.Context, home string) (PeopleAnswer, error)
}

// PeopleAnswer is the login service's members answer for a home: the owner and the members as
// anchors, each once, and whether the people of the home's Keycloak groups could not be read in
// time (groups_unread, RT-6.61 step 7): then the anchors are the owner and the direct members only.
// TooLarge are the groups past the login service's bound per group (too_large, #1432): they
// dropped out alone, and the anchors hold the other groups' people unless UnreadOther
// (groups_unread_other) says a group was unread for another reason too. A login service before
// 0.132.0 sends neither.
type PeopleAnswer struct {
	Anchors      []string
	GroupsUnread bool
	TooLarge     []string
	UnreadOther  bool
}

// fullRead says the answer holds every person of the home: no group unread, none too large. Only
// then is the channel compared (notOfHome), or people of a group too large would be named not of
// the home (#1432).
func (p PeopleAnswer) fullRead() bool {
	return !p.GroupsUnread && len(p.TooLarge) == 0
}

// retryHelps says a retry soon may read what this answer lacks (RT-6.61 step 7). With too_large,
// the login service's groups_unread is set for older bridges as well, so groups_unread_other says
// whether a group was unread for another reason: a group too large stays too large on every read,
// so too_large alone keeps the home on PeopleEvery. Without too_large (a login service before
// 0.132.0 among them), groups_unread as before.
func (p PeopleAnswer) retryHelps() bool {
	if len(p.TooLarge) == 0 {
		return p.GroupsUnread
	}
	return p.UnreadOther
}

// Why a person is not in the home's channel, as the login service words it (directory.ChatGap).
const (
	WhyNoAccount   = "no_account"
	WhyAmbiguous   = "ambiguous"
	WhyNotInTeam   = "not_in_team"
	WhyDeactivated = "deactivated"
	WhyBot         = "bot"
	WhyAddFailed   = "add_failed"
)

// MaxGaps is how many people one report names (the login service takes no more).
const MaxGaps = 200

// Gap is a person of the home the bridge could not add, by anchor, and why.
type Gap struct {
	Anchor string `json:"anchor"`
	Why    string `json:"why"`
}

// PeopleReport is the outcome of one pass over a home's people: how many are in its channel
// (added now, or already in), and who is not. NotOfHome are the people in the channel who are
// not of the home, by anchor, sorted, at most MaxNotOfHome (#1429, ADR-043 point 10): in a channel
// the bridge was given they may never have belonged, so nothing says they left. Unbound is how
// many accounts in the channel are bound to no person (no bus identity: a plain Mattermost login,
// or one whose identity was removed), bots not counted; they read the channel too, but have no
// anchor to name. MembersRead says the channel's members were read and compared with a full read
// of the home's people; without it NotOfHome and Unbound say nothing (and a bridge of an older
// release sends none of the three).
type PeopleReport struct {
	Added       int      `json:"added"`
	Missing     []Gap    `json:"missing"`
	NotOfHome   []string `json:"not_of_home,omitempty"`
	Unbound     int      `json:"unbound,omitempty"`
	MembersRead bool     `json:"members_read,omitempty"`

	groupsUnread bool // the answer said groups_unread and a retry may read more (retryHelps); not reported
}

// same says the two reports name the same people: a report that is the same is not sent again.
func (r PeopleReport) same(o PeopleReport) bool {
	return r.Added == o.Added && r.MembersRead == o.MembersRead && r.Unbound == o.Unbound &&
		slices.Equal(r.Missing, o.Missing) && slices.Equal(r.NotOfHome, o.NotOfHome)
}

// channelCount is what the comparison of a channel's members with the home's people gives.
type channelCount struct {
	others  []string // anchors of people not of the home
	unbound int      // accounts bound to no person, bots left out
	read    bool     // compared at all
}

// add counts one member: person says it is no bot, anchor is the person its account is bound to
// ("" for none), anchors are the home's people.
func (c *channelCount) add(anchor string, person bool, anchors []string) {
	switch {
	case !person:
	case anchor == "":
		c.unbound++
	case slices.Contains(anchors, anchor):
	case !slices.Contains(c.others, anchor):
		c.others = append(c.others, anchor)
	}
}

// into puts the count into the report, the people not of the home sorted and bounded.
func (c channelCount) into(rep *PeopleReport) {
	slices.Sort(c.others)
	rep.NotOfHome = c.others[:min(len(c.others), MaxNotOfHome)]
	rep.Unbound, rep.MembersRead = c.unbound, c.read
}

// Accounts are the login service's account records (inbound.Accounts): the
// Mattermost user an anchor's record names, and the anchor an account is
// bound to while it logs in as its proof says.
type Accounts interface {
	Owner(anchor string) string
	Count(anchor string) int // how many accounts are bound to the anchor: 0, 1, or several (Owner says "")
	Pending(anchor string) bool
	Bound(userID, authService, authData string) string
	CaughtUp() bool
}

// Note is what the bridge did for a home: the Mattermost channel it made for
// it (never one it did not make) and the intent noted before the create, the
// last channel id known, and the state whose effects it carried out last
// (with the act's time and who), so a restart posts no line twice and
// archives nothing twice.
type Note struct {
	Made     string `json:"made,omitempty"`
	Intent   string `json:"intent,omitempty"`
	Channel  string `json:"channel,omitempty"`
	State    string `json:"state,omitempty"`
	At       int64  `json:"at,omitempty"`
	By       string `json:"by,omitempty"`
	Archived bool   `json:"archived,omitempty"` // a retired home's channel is archived
}

// Notes keep what the keeper did per home (store.KV, key h.<home>).
type Notes interface {
	HomeNote(ctx context.Context, home string) (Note, bool, error)
	SetHomeNote(ctx context.Context, home string, n Note) error
}

// PeopleEvery is how often a carried home's people are added again.
const PeopleEvery = 15 * time.Minute

// A members answer with groups_unread (RT-6.61 step 7) is asked again soon: the login service
// reads the home's groups on in the background and keeps what it read for a minute, which a
// pass every PeopleEvery never reaches.
const (
	// groupReadFor is how long the login service's background read of a group may take
	// (homegroups.ReadTimeout in services/auth).
	groupReadFor = 30 * time.Second
	// groupCacheFor is how long it then serves what it read (homegroups.CacheFor).
	groupCacheFor = 60 * time.Second
	// UnreadRetryEvery is the wait before a home whose answer said groups_unread is asked again:
	// well within groupCacheFor, so a read that ended is fetched while it is cached.
	UnreadRetryEvery = 10 * time.Second
	// UnreadRetries is how often such a home is asked again before PeopleEvery is its rhythm
	// again: 6 × 10 s = 60 s covers a read of up to groupReadFor.
	UnreadRetries = 6
)

// Keeper carries out the directory's homes in Mattermost (RT-6.50 steps 2 and
// 8). One replica runs, as for the bridge's other records.
type Keeper struct {
	Set      *Set
	Admin    Admin // nil without the admin token: no channel is made, nothing archived, nobody added
	Bot      Poster
	BotID    string // the bridge bot's user id, joined to a channel it makes
	Dir      LoginService
	Accounts Accounts
	Notes    Notes
	Log      *slog.Logger
	Every    time.Duration    // the retry of what failed; default a minute
	Now      func() time.Time // the clock of PeopleEvery; default time.Now
	// RetryEvery is the wait before a home whose answer said groups_unread is asked again;
	// default UnreadRetryEvery.
	RetryEvery time.Duration
	// AccountsChanged tells that an account became bound anew (inbound.Accounts.Watch):
	// every carried home's people are added again at once, not only every PeopleEvery,
	// so a person whose first agent logs in is in their homes' channels seconds later
	// (the manage page's walk, #318). nil: only PeopleEvery.
	AccountsChanged <-chan struct{}

	mu         sync.Mutex
	warned     map[string]string       // home -> the last warning, logged once
	aligned    map[string]time.Time    // home -> when its people were last added
	reported   map[string]PeopleReport // home -> the last people report the login service took
	gapsLogged map[string]string       // home -> the last "not in the channel" warning, logged once
	retries    map[string]int          // home -> the retry due after a groups_unread answer, 1..UnreadRetries
	stayed     map[string]bool         // home -> "stayed unread" logged, until an answer reads its groups
}

// Run follows the records until ctx ends: at each change and every Every.
func (k *Keeper) Run(ctx context.Context) {
	every := k.Every
	if every <= 0 {
		every = time.Minute
	}
	tick := time.NewTicker(every)
	defer tick.Stop()
	watch := k.Set.Watch()
	for {
		k.Once(ctx)
		select {
		case <-ctx.Done():
			return
		case <-watch:
		case <-tick.C:
		case <-k.retryAfter():
		case <-k.AccountsChanged:
			k.PeopleAgain()
		}
	}
}

// PeopleAgain makes every carried home's people due at the next pass.
func (k *Keeper) PeopleAgain() {
	k.mu.Lock()
	defer k.mu.Unlock()
	k.aligned = nil
}

// Once goes over every record once.
func (k *Keeper) Once(ctx context.Context) {
	if !k.Set.CaughtUp() {
		return
	}
	for home, rec := range k.Set.Records() {
		if ctx.Err() != nil {
			return
		}
		if err := k.one(ctx, home, rec); err != nil {
			k.warn(home, err.Error())
		} else {
			k.cleared(home)
		}
	}
}

// warn logs a home's trouble once until it changes.
func (k *Keeper) warn(home, msg string) {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.warned == nil {
		k.warned = map[string]string{}
	}
	if k.warned[home] == msg {
		return
	}
	k.warned[home] = msg
	k.Log.Warn("homes: "+msg, "home", home)
}

// cleared forgets a home's warning once a pass went through, so the same
// trouble later is logged again.
func (k *Keeper) cleared(home string) {
	k.mu.Lock()
	defer k.mu.Unlock()
	delete(k.warned, home)
}

func (k *Keeper) now() time.Time {
	if k.Now != nil {
		return k.Now()
	}
	return time.Now()
}

// unbound is the keeper's own state of a home whose binding to mattermost
// was dropped.
const unbound = "unbound"

func (k *Keeper) one(ctx context.Context, home string, rec Record) error {
	if !k.Set.Wants(home) {
		return nil
	}
	note, had, err := k.Notes.HomeNote(ctx, home)
	if err != nil {
		return fmt.Errorf("the note cannot be read: %w", err)
	}
	state, skip := stateOf(rec, note, had)
	if skip {
		return nil
	}
	cid, err := k.channel(ctx, home, note)
	if err != nil {
		return err // never noted as done while its channel is unknown
	}
	if state == note.State && rec.At == note.At && rec.By == note.By {
		return k.again(ctx, home, rec, note, cid)
	}
	if cid != "" {
		note.Channel = cid
	}
	if err := k.effects(ctx, home, state, rec, note, cid); err != nil {
		return err
	}
	note.State, note.At, note.By, note.Archived = state, rec.At, rec.By, false
	if err := k.Notes.SetHomeNote(ctx, home, note); err != nil {
		return fmt.Errorf("the note cannot be written: %w", err)
	}
	return k.pending(ctx, home, rec, &note, cid)
}

// again is a pass over a state already carried out: the channel id noted
// when it is new, then what the state still needs.
func (k *Keeper) again(ctx context.Context, home string, rec Record, note Note, cid string) error {
	if cid != "" && cid != note.Channel {
		note.Channel = cid
		if err := k.Notes.SetHomeNote(ctx, home, note); err != nil {
			return fmt.Errorf("the note cannot be written: %w", err)
		}
	}
	return k.pending(ctx, home, rec, &note, cid)
}

// stateOf is the keeper's state of a record, and whether there is nothing to
// do: a home that lives on NATS alone, never the bridge's, or a retired one
// whose channel is archived already (found by name no more).
func stateOf(rec Record, note Note, had bool) (state string, skip bool) {
	if !had && !rec.Bound() {
		return "", true
	}
	state = rec.State
	if state == Active && !rec.Bound() {
		state = unbound
	}
	return state, state == Retired && note.State == Retired && note.Archived
}

// channel is the home's Mattermost channel: the directory's, the one found by
// name in pinned mode, the last one known or the one the bridge made; "" when
// none was ever known. A lookup that fails is an error, retried.
func (k *Keeper) channel(ctx context.Context, home string, note Note) (string, error) {
	id, err := k.Set.KnownChannel(ctx, home)
	switch {
	case err != nil:
		return "", fmt.Errorf("the home's channel is not found: %w", err)
	case id != "":
		return id, nil
	case note.Channel != "":
		return note.Channel, nil
	}
	return note.Made, nil
}

// effects carries out a new state once: its line.
func (k *Keeper) effects(ctx context.Context, home, state string, rec Record, note Note, cid string) error {
	switch state {
	case Active:
		if note.State == Halted && cid != "" {
			k.line(ctx, home, cid, "The halt is lifted: this home is carried between NATS and Mattermost again.")
		}
	case Halted:
		k.line(ctx, home, cid, haltLine(rec))
	case Retired:
		k.line(ctx, home, cid, k.retireLine(rec))
	}
	return nil
}

// pending is what a home's state still needs once its lines are out: a new
// bound home its channel, a carried one its people, a retired one the
// archiving.
func (k *Keeper) pending(ctx context.Context, home string, rec Record, note *Note, cid string) error {
	switch {
	case note.State == Active && rec.ChatID() == "" && !k.Set.IsPinned():
		// pinned homes keep their channels found by name, as before
		return k.provision(ctx, home, rec, note)
	case note.State == Active && cid != "" && k.Admin != nil && k.due(home):
		rep, err := k.join(ctx, home, cid)
		if err != nil {
			return err
		}
		k.mark(home, rep.groupsUnread)
		if !k.Set.IsPinned() { // a pinned home's channel id is not the directory's to hold
			k.reportPeople(ctx, home, cid, rep)
		}
	case note.State == Retired && !note.Archived && cid != "" && k.Admin != nil:
		return k.archive(ctx, home, rec, note, cid)
	}
	return nil
}

func (k *Keeper) due(home string) bool {
	k.mu.Lock()
	defer k.mu.Unlock()
	at, ok := k.aligned[home]
	if !ok {
		return true
	}
	wait := PeopleEvery
	if k.retries[home] > 0 {
		wait = k.retryEvery()
	}
	return k.now().Sub(at) >= wait
}

// mark notes that a home's people were added now, from an answer that said groups_unread or not.
func (k *Keeper) mark(home string, unread bool) {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.aligned == nil {
		k.aligned = map[string]time.Time{}
	}
	k.aligned[home] = k.now()
	k.retryUnread(home, unread)
}

// retryUnread keeps the retries of a home whose answer said groups_unread (RT-6.61 step 7), under
// k.mu: asked again after RetryEvery, up to UnreadRetries times, then every PeopleEvery again,
// and logged once until an answer reads its groups. Each answer after PeopleEvery that says
// groups_unread starts the retries anew, so a group whose read outlasts the 2 s of a request
// reaches the channel from the login service's cache. An answer that reads them ends them.
func (k *Keeper) retryUnread(home string, unread bool) {
	if !unread {
		delete(k.retries, home)
		delete(k.stayed, home)
		return
	}
	if k.retries == nil {
		k.retries, k.stayed = map[string]int{}, map[string]bool{}
	}
	if n := k.retries[home]; n < UnreadRetries {
		k.retries[home] = n + 1
		return
	}
	delete(k.retries, home)
	if !k.stayed[home] {
		k.stayed[home] = true
		k.Log.Warn("homes: the home's Keycloak groups stayed unread after the retries; "+
			"only its direct members are added, asked again every PeopleEvery",
			"home", home, "retries", UnreadRetries, "every", PeopleEvery)
	}
}

// retrying says a retry after a groups_unread answer is still to come for the home: its pass
// neither reports nor warns, since its report lacks the groups' people, and the last report
// stands (RT-6.61 step 7). The answer of the last retry reports.
func (k *Keeper) retrying(home string) bool {
	k.mu.Lock()
	defer k.mu.Unlock()
	return k.retries[home] > 0
}

func (k *Keeper) retryEvery() time.Duration {
	if k.RetryEvery > 0 {
		return k.RetryEvery
	}
	return UnreadRetryEvery
}

// retryAfter wakes Run for a home's retry after a groups_unread answer; nil (never) when none
// is due. Run's select ends at ctx's end, so a shutdown ends the retries. A retry a minute
// overdue is of a home no pass joins any more (halted, dropped) and is dropped.
func (k *Keeper) retryAfter() <-chan time.Time {
	k.mu.Lock()
	defer k.mu.Unlock()
	for home := range k.retries {
		if at, ok := k.aligned[home]; !ok || k.now().Sub(at) > k.retryEvery()+time.Minute {
			delete(k.retries, home)
		}
	}
	if len(k.retries) == 0 {
		return nil
	}
	return time.After(k.retryEvery())
}

// archive archives a retired home's channel once it is the team's channel of
// the binding's name (an id the directory holds is never trusted alone), and
// counts one archived already (by hand) as done.
func (k *Keeper) archive(ctx context.Context, home string, rec Record, note *Note, cid string) error {
	facts, found, err := k.Admin.HomeChannel(ctx, k.Set.ChatName(home))
	if err != nil {
		return fmt.Errorf("the retired home's channel is not read: %w", err)
	}
	if !found || facts.ID != cid {
		return fmt.Errorf("the retired home's channel %s is not the team's channel %q: not archived", cid,
			k.Set.ChatName(home))
	}
	if facts.DeleteAt == 0 {
		if err := k.Admin.ArchiveChannel(ctx, cid); err != nil {
			return fmt.Errorf("the retired home's channel is not archived: %w", err)
		}
		k.Log.Info("homes: a retired home's channel archived", "home", home, "channel", cid)
	}
	note.Archived = true
	return k.Notes.SetHomeNote(ctx, home, *note)
}

// provision makes a new home's channel (ADR-023 point 4, RT-6.50 step 2).
func (k *Keeper) provision(ctx context.Context, home string, rec Record, note *Note) error {
	if k.Admin == nil {
		return errors.New("bound to mattermost without a chat id, and the bridge has no admin token " +
			"(CB_BRIDGE_MM_ADMIN_TOKEN_FILE) to make its channel")
	}
	if !k.Accounts.CaughtUp() {
		return nil // the people are mapped by the account records: wait for them
	}
	id := note.Made
	if id == "" {
		var err error
		if id, err = k.make(ctx, home, rec, note); err != nil {
			return err
		}
	}
	rep, err := k.join(ctx, home, id)
	if err != nil {
		return err
	}
	if !k.Accounts.CaughtUp() {
		return nil // the records went away mid-pass: report once the people are added
	}
	// The id goes alone first: a login service of an older release limits a request to 256 bytes
	// and would refuse the whole request for a long people report, and the home would never get
	// its chat id. The people follow in a request of their own whose failure is only a warning.
	if err := k.Dir.ReportChatID(ctx, home, id); err != nil {
		return fmt.Errorf("the channel's id is not reported: %w", err)
	}
	k.mark(home, rep.groupsUnread)
	k.Log.Info("homes: the channel's id reported to the login service", "home", home, "channel", id,
		"people", rep.Added, "not_added", len(rep.Missing))
	k.reportPeople(ctx, home, id, rep)
	return nil
}

// make creates the channel, or finds the one an earlier pass made before its
// note was written (its purpose names this note's intent).
func (k *Keeper) make(ctx context.Context, home string, rec Record, note *Note) (string, error) {
	facts, found, err := k.Admin.HomeChannel(ctx, rec.ChatName())
	if err != nil {
		return "", err
	}
	var id string
	switch {
	case found && note.Intent != "" && facts.DeleteAt == 0 && strings.Contains(facts.Purpose, note.Intent):
		id = facts.ID
	case found:
		return "", fmt.Errorf("a Mattermost channel %q (%s) exists that the bridge did not make; the home "+
			"waits until an administrator sets its id (authd dir chat-id) or that channel is renamed",
			rec.ChatName(), facts.ID)
	default:
		if note.Intent == "" {
			note.Intent = intent()
			if err := k.Notes.SetHomeNote(ctx, home, *note); err != nil {
				return "", fmt.Errorf("the intent cannot be noted: %w", err)
			}
		}
		purpose := "The choirbus home " + home + " (" + note.Intent + ")"
		if id, err = k.Admin.CreatePrivateChannel(ctx, rec.ChatName(), home, purpose); err != nil {
			return "", err
		}
	}
	note.Made, note.Channel = id, id
	if err := k.Notes.SetHomeNote(ctx, home, *note); err != nil {
		return "", fmt.Errorf("the note of the channel made (%s) cannot be written: %w", id, err)
	}
	k.Log.Info("homes: a private channel made for a new home", "home", home, "channel", id)
	return id, nil
}

func intent() string {
	b := make([]byte, 8)
	_, _ = rand.Read(b)
	return "bridge-" + hex.EncodeToString(b)
}

// join adds the bridge bot and the home's people; it only adds, never
// removes (ADR-016 decision 5). A person who cannot be added is noted with the
// reason and skipped: one account must not keep the home from its channel (#1192: the
// report is how the owner learns it). The check that the channel is not open
// comes first and reads the type with the admin token: the bridge bot cannot
// read a private channel before it is in it, so a new home's channel would
// never get its bot (#1179).
func (k *Keeper) join(ctx context.Context, home, channelID string) (PeopleReport, error) {
	if err := k.Set.guardOpenBy(ctx, home, channelID, k.Admin.ChannelOpen); err != nil {
		return PeopleReport{}, err // a home that is not public gets no people into an open channel
	}
	if err := k.Admin.AddMember(ctx, channelID, k.BotID); err != nil {
		return PeopleReport{}, fmt.Errorf("the bridge bot is not joined: %w", err)
	}
	people, err := k.Dir.People(ctx, home)
	if err != nil {
		return PeopleReport{}, fmt.Errorf("the home's people are not read: %w", err)
	}
	rep := PeopleReport{Missing: []Gap{}, groupsUnread: people.retryHelps()}
	for _, anchor := range people.Anchors {
		uid, why := k.person(ctx, anchor)
		if uid == "" {
			rep.Missing = append(rep.Missing, Gap{Anchor: anchor, Why: why})
			continue
		}
		if err := k.Admin.AddMember(ctx, channelID, uid); err != nil {
			k.Log.Warn("homes: a person is not added to the home's channel", "home", home, "user", uid, "error", err)
			rep.Missing = append(rep.Missing, Gap{Anchor: anchor, Why: WhyAddFailed})
			continue
		}
		rep.Added++
	}
	if len(rep.Missing) > MaxGaps {
		rep.Missing = rep.Missing[:MaxGaps]
	}
	k.notOfHome(ctx, home, channelID, people).into(&rep)
	return rep, nil
}

// notOfHome compares the channel's members with the home's people (#1429, RT-6.61 step 7):
// only with a full read of the home's people (no groups_unread, no group too_large, not empty;
// fullRead) and a full read of the channel's members, else it is not read. It names the people not of the home and counts
// the accounts bound to no person; bots and the bridge's bot are left out. Nobody is removed
// (ADR-016 decision 5).
func (k *Keeper) notOfHome(ctx context.Context, home, channelID string, people PeopleAnswer) channelCount {
	if !people.fullRead() || len(people.Anchors) == 0 {
		return channelCount{}
	}
	members, err := k.Admin.ChannelMembers(ctx, channelID)
	if err != nil {
		k.Log.Warn("homes: the members of the home's channel are not read", "home", home, "error", err)
		return channelCount{}
	}
	c := channelCount{read: true}
	for _, m := range members {
		anchor, person := k.memberPerson(m)
		c.add(anchor, person, people.Anchors)
	}
	return c
}

// memberPerson is the anchor a channel member's account is bound to ("" for none, as for an
// account whose identity record was removed), and false for a bot or the bridge's bot.
func (k *Keeper) memberPerson(m MemberFacts) (string, bool) {
	if m.Bot || m.UserID == k.BotID {
		return "", false
	}
	return k.Accounts.Bound(m.UserID, m.AuthService, m.AuthData), true
}

// person is the Mattermost account of an anchor that may be added: its record
// binds it with the binding's proof, in the team, active, no bot. Else "" and
// why not: no account bound (or not yet: see settled), several, not in the
// team, deactivated, a bot.
func (k *Keeper) person(ctx context.Context, anchor string) (uid, why string) {
	uid = k.Accounts.Owner(anchor)
	if uid == "" {
		if k.Accounts.Count(anchor) > 1 {
			return "", WhyAmbiguous
		}
		return "", WhyNoAccount
	}
	p, err := k.Admin.Person(ctx, uid)
	switch {
	case err != nil:
		return "", WhyAddFailed
	case p.Deleted:
		return "", WhyDeactivated
	case p.Bot:
		return "", WhyBot
	case !p.InTeam:
		return "", WhyNotInTeam
	case k.Accounts.Bound(uid, p.AuthService, p.AuthData) != anchor:
		return "", WhyNoAccount
	}
	return uid, ""
}

// settled says no gap of rep may still close by itself on the next sweep: no gap of the
// reason no_account for an anchor whose binding may still come (Accounts.Pending, #856).
func (k *Keeper) settled(rep PeopleReport) bool {
	for _, g := range rep.Missing {
		if g.Why == WhyNoAccount && k.Accounts.Pending(g.Anchor) {
			return false
		}
	}
	return true
}

// reportPeople tells the login service the outcome of a pass over a carried home, once it
// changed and once the account records settled: the owner's page shows it. A bridge talking
// to a login service of an older release is harmless: it ignores the field (the console then
// says "unknown"). A failure is logged and tried again at the next pass. While a retry after
// groups_unread is to come, nothing is reported (retrying).
func (k *Keeper) reportPeople(ctx context.Context, home, id string, rep PeopleReport) {
	if !k.reportable(home, rep) {
		return
	}
	k.warnGaps(home, rep)
	if k.sameReport(home, rep) {
		return
	}
	if err := k.Dir.ReportPeople(ctx, home, id, rep); err != nil {
		k.Log.Warn("homes: the people of the channel are not reported", "home", home, "error", err)
		return
	}
	k.noteReported(home, rep)
}

// reportable says whether a pass may report its people: the accounts are caught up, the
// report is settled, and no retry after groups_unread is still to come for the home.
func (k *Keeper) reportable(home string, rep PeopleReport) bool {
	return k.Accounts.CaughtUp() && k.settled(rep) && !k.retrying(home)
}

func (k *Keeper) sameReport(home string, rep PeopleReport) bool {
	k.mu.Lock()
	defer k.mu.Unlock()
	last, ok := k.reported[home]
	return ok && last.same(rep)
}

func (k *Keeper) noteReported(home string, rep PeopleReport) {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.reported == nil {
		k.reported = map[string]PeopleReport{}
	}
	k.reported[home] = rep
}

// warnGaps logs, once per change, the people of a home that are not in its channel and why
// (#1192): until now a home came up with `people: 0` and no word.
func (k *Keeper) warnGaps(home string, rep PeopleReport) {
	if len(rep.Missing) == 0 {
		return
	}
	parts := make([]string, 0, len(rep.Missing))
	for _, g := range rep.Missing {
		parts = append(parts, g.Anchor+": "+g.Why)
	}
	msg := "people of the home are not in its channel (" + strings.Join(parts, ", ") + ")"
	k.mu.Lock()
	if k.gapsLogged == nil {
		k.gapsLogged = map[string]string{}
	}
	same := k.gapsLogged[home] == msg
	k.gapsLogged[home] = msg
	k.mu.Unlock()
	if !same {
		k.Log.Warn("homes: "+msg, "home", home)
	}
}

// line posts as the bridge bot; a line that fails is logged, never retried:
// it is a notice, the state's effects do not wait for it.
func (k *Keeper) line(ctx context.Context, home, channelID, text string) {
	if channelID == "" || k.Bot == nil {
		return
	}
	if err := k.Set.guardOpen(ctx, home, channelID); err != nil {
		k.Log.Warn("homes: the line is not posted", "home", home, "error", err) // not into an open channel
		return
	}
	if _, err := k.Bot.Create(ctx, channelID, text, "", nil); err != nil {
		k.Log.Warn("homes: the line was not posted", "home", home, "error", err)
	}
}

func byWhom(by string) string {
	if by == "admin" {
		return "an administrator"
	}
	return "its owner"
}

// plain is a person's reason as the line shows it: one line, in inline code,
// so no mention notifies, no link or image renders and no sender line is
// imitated.
func plain(why string) string {
	why = strings.Join(strings.Fields(why), " ")
	why = strings.NewReplacer("`", "'", "@", "@\u200b", "\u258d", "\u258f").Replace(why)
	return "`" + why + "`"
}

func haltLine(rec Record) string {
	text := "This home is halted by " + byWhom(rec.By)
	if strings.TrimSpace(rec.Why) != "" {
		text += ": " + plain(rec.Why)
	}
	return text + ". Nothing is carried between NATS and Mattermost until the halt is lifted."
}

func (k *Keeper) retireLine(rec Record) string {
	text := "This home is retired by " + byWhom(rec.By) + "."
	if k.Admin != nil {
		return text + " Its channel is archived; its posts stay readable."
	}
	return text + " Nothing is carried between NATS and Mattermost any more."
}
