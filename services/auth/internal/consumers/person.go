package consumers

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// An operator's consumers (RT-6.43, the addition of 2026-11-25 to ADR-015,
// points 5 and 6). A person's credential has no JetStream right at all: the
// login service makes, per login, push consumers that deliver onto
// deliver.person.<login>.<what> (presence, stats, the theft notices of
// the person's own anchor, RT-6.34, the goal records, RT-6.46, the ask
// cards, #667, their own prompts and their own signed settings, #1595), the only
// subjects that credential may subscribe to, and none else. The deliver subject names no person: the
// console never derives a name; it reads it from the login's own record
// (PersonRecordSubject), which only this login's presence consumer delivers. They carry the person and the login in their
// metadata, never "agent", so neither a bye nor the brake sweep of the agents
// touches them; they end by their inactivity threshold.

// PersonInactiveThreshold: a login's consumers go 15 minutes after nobody
// listens on their deliver subject (shorter than an agent's hour).
const PersonInactiveThreshold = 15 * time.Minute

// errNotTheirs: a person's consumer of that name carries another's metadata.
var errNotTheirs = errors.New("belongs to someone else")

// ErrTooManyLogins: the person holds consumers for as many logins as allowed;
// a renewal of one of them still passes.
var ErrTooManyLogins = errors.New("consumers: too many logins of this person")

// PersonStatsHistory is how far back the stats consumer starts: the whole STATS
// history (StatsMaxAge), for the console's time range up to 12 months (#284).
const PersonStatsHistory = StatsMaxAge

// Metadata keys of a person's consumers.
const (
	metaPerson      = "person"
	metaPersonLogin = "person_login"
	// metaMember marks a member's presence consumer (ADR-035, #1329): only one that carries it is
	// adjusted between two renewals; an operator's, which carries the same other keys, never is.
	metaMember = "member"
)

// PersonDeliverToken is the second token of every person's deliver subject.
// No agent's name can be it: the login service refuses a name equal to a
// reserved token (callout.reservedNames, "person" among them) and one with
// the person prefix; a hash alone never is one.
const PersonDeliverToken = "person"

var (
	// A person's name: the person prefix and the anchor with "." as "~".
	personRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_~-]{0,127}$`)
	// A login: its whole public key, lower-cased (a user key: "u" and 55
	// of base32), so no operator can grind a key whose token is another's.
	personLoginRE = regexp.MustCompile(`^u[a-z2-7]{55}$`)
)

// PersonConsumerNames are the two consumers of a person's login, on
// PRESENCE and on STATS. Service-side only: the console needs no name.
func PersonConsumerNames(person, login string) (presence, stats string) {
	return person + "_" + login + "_presence", person + "_" + login + "_stats"
}

// PersonNoticesName is the login's third consumer, on the notices bucket
// (RT-6.34). Service-side only, like the other two.
func PersonNoticesName(person, login string) string {
	return person + "_" + login + "_notices"
}

// PersonGoalsName is the login's goals consumer, on GOALS (RT-6.46 step 4).
// Service-side only, like the others.
func PersonGoalsName(person, login string) string {
	return person + "_" + login + "_goals"
}

// PersonDeliver is the deliver subject of one of a login's consumers
// ("presence", "stats", "notices", "goals", "askcards", "prompts" or "trust"): deliver.person.<login>.<what>.
func PersonDeliver(login, what string) string {
	return DeliverPrefix + "." + PersonDeliverToken + "." + login + "." + what
}

// PersonRecordSubject is the login's own record on PRESENCE:
// <presence>.person.<login>.v1, the person's name and anchor, written by the
// login service at each issue. Only this login's presence consumer filters
// on it: no agent's or other login's filter matches it (person_test.go).
func PersonRecordSubject(presence, login string) string {
	return presence + "." + PersonDeliverToken + "." + login + ".v1"
}

// ServiceStatusToken is the second token of the central services' status
// records (RT-6.66): <presence>.service.<service>.v1, four tokens, so the
// three-token <presence>.*.* of every presence consumer does not match them.
const ServiceStatusToken = "service"

// ServiceStatusSubject is the status record of one central service ("auth",
// "bridge") on PRESENCE (RT-6.66): written by that service alone, read by the
// operators' presence consumers (personFilters) and by nobody else.
func ServiceStatusSubject(presence, service string) string {
	return presence + "." + ServiceStatusToken + "." + service + ".v1"
}

// ServiceStatusFilter is the one filter that delivers the status records, an
// operator's (personFilters); no agent's, member's, bridge's or metrics
// consumer carries it (status_test.go).
func ServiceStatusFilter(presence string) string {
	return ServiceStatusSubject(presence, "*")
}

// MachineToken is the machine record's token (#1623): the agent states on
// which machine it runs, in <presence>.machine.<owner token>.<agent>. Display
// only: no right, filter or decision ever follows from the value.
const MachineToken = "machine"

// MachineSubject is the machine record of one agent (#1623), on PRESENCE.
func MachineSubject(presence, ownerToken, agent string) string {
	return presence + "." + MachineToken + "." + ownerToken + "." + agent
}

// MachineFilter is the one filter that delivers every machine record, an
// operator's (personFilters). A member's reader carries the exact subjects of
// their own agents alone (memberFilters); no agent's, bridge's or metrics
// consumer carries one, whose presence filters have three tokens.
func MachineFilter(presence string) string {
	return presence + "." + MachineToken + ".*.*"
}

// personFilters: the login's own record, every agent's presence and
// attestation, every machine record (#1623), the central services' status
// records (RT-6.66), and for each visible channel its crown claims,
// memberships, ask records and, beside the ask hint, the refused-answer
// record (#1881, RT-6.56 step 5b), role wishes and role record (RT-6.70
// step 3). The theft notices come on a consumer of their own, from the
// notices bucket (RT-6.34), not from PRESENCE. No two filters overlap (NATS
// refuses such a consumer): the four-token ones differ in their second token
// (ask, askhint, askrefused among them).
func (m *Manager) personFilters(login string, channels []string) []string {
	p := m.cfg.Presence
	f := []string{PersonRecordSubject(p, login), p + ".*.*", p + ".attest.*.v1", ServiceStatusFilter(p), MachineFilter(p)}
	for _, ch := range channels {
		f = append(f, m.homePresence(ch)...)
	}
	return f
}

// homePresence are the filters of a person's presence consumer for one home: its crown claims,
// memberships, ask records, ask hints and refused-answer records (#1881, RT-6.56 step 5b), and the
// steering roles' wishes and records (RT-6.70).
func (m *Manager) homePresence(ch string) []string {
	p := m.cfg.Presence
	return []string{p + ".crown." + ch + ".*", p + ".member." + ch + ".*", p + ".ask." + ch + ".*", p + ".askhint." + ch + ".*",
		p + ".askrefused." + ch + ".*", // a refused signed answer, beside the ask hint
		p + ".wish." + ch + ".>", p + ".role." + ch + ".*"}
}

// EnsurePerson makes or keeps the consumers of one login of a person. At a
// renewal with the same visible channels both are kept with their position;
// when the channels changed, the presence consumer is made anew and
// delivers the last message per subject again. A consumer of that name that
// belongs to someone else is an error, the notices consumer's too; so is a
// failure of the presence or the stats consumer, never another failure of the
// notices consumer (ensureNotices). A new login of a person who already
// holds maxLogins others is refused with ErrTooManyLogins: without the cap one
// operator could fill the streams with consumers, each staying 15 minutes.
// The consumers are kept in memory: a server restart drops them with the
// connections, and the reconnect's callout makes them again.
//
// id is the person's anchor, whose subject token names their own theft
// notices (RT-6.34), and their Keycloak `sub`: every consumer carries both in
// its metadata, so the emergency brake's sweep finds them (#336).
func (m *Manager) EnsurePerson(ctx context.Context, person string, id Identity, login string, channels []string, maxLogins int) error {
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) {
		return fmt.Errorf("consumers: person %q or login %q is not valid", person, login)
	}
	channels = slices.Clone(channels)
	slices.Sort(channels)
	channels = slices.Compact(channels)
	for _, ch := range channels {
		if !channelRE.MatchString(ch) {
			return fmt.Errorf("consumers: channel %q is not valid", ch)
		}
	}
	unlock := m.lock("person\x00" + person) // one person's logins one at a time: the cap holds
	defer unlock()
	presName, statsName := PersonConsumerNames(person, login)
	if err := m.capLogins(ctx, person, login, maxLogins); err != nil {
		return err
	}
	meta := func() map[string]string {
		return id.into(map[string]string{metaPerson: person, metaPersonLogin: login})
	}
	filters := m.personFilters(login, channels)
	pres := &nats.ConsumerConfig{
		Durable: presName, DeliverSubject: PersonDeliver(login, "presence"),
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverLastPerSubjectPolicy,
		FilterSubjects: filters, InactiveThreshold: PersonInactiveThreshold, Metadata: meta(),
		MemoryStorage: true,
	}
	pres.Metadata[metaChannels] = strings.Join(channels, ",")
	if err := m.ensurePersonConsumer(ctx, PresenceStream, pres, person); err != nil {
		return err
	}
	start := m.cfg.Now().Add(-PersonStatsHistory)
	stats := &nats.ConsumerConfig{
		Durable: statsName, DeliverSubject: PersonDeliver(login, "stats"),
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverByStartTimePolicy, OptStartTime: &start,
		InactiveThreshold: PersonInactiveThreshold, Metadata: meta(), MemoryStorage: true,
	}
	if err := m.ensurePersonConsumer(ctx, StatsStream, stats, person); err != nil {
		return err
	}
	return m.ensureNotices(ctx, person, ownerToken(id.Anchor), login, meta())
}

// MemberAgent is one agent of a member's sphere (ADR-035 point 2): its NATS name and its owner's
// anchor, as the login service's trust index holds them.
type MemberAgent struct {
	Name  string
	Owner string
}

// MemberSphere is what a member's presence consumer reads (ADR-035 point 3): the homes of the
// sphere, its running agents and, after them, those whose last credential ended within the answer
// grace (#1547), for their last presence and attestation. Anchor is the member's own anchor
// (#1623): only the machine records of the agents it owns are read, never those of the sphere's
// other agents.
type MemberSphere struct {
	Homes  []string
	Agents []MemberAgent
	Ended  []MemberAgent
	Anchor string
}

// memberFilters: the login's own record; for each agent, running ones first, then the ended ones
// (#1547), its exact presence subject
// <presence>.<owner token>.<agent> and its attestation <presence>.attest.<agent>.v1; of the
// agents the member owns alone (the sphere's Anchor) also its machine record
// <presence>.machine.<owner token>.<agent> (#1623); for each home its crown claims, memberships,
// ask records and, beside the ask hint, the refused-answer record (#1881, RT-6.56 step 5b), role
// wishes and role record (RT-6.70 step 3). Exact subjects for the agents, never <presence>.*.* nor
// <presence>.<owner>.*: no two filters may overlap (NATS refuses such a consumer), and every
// three-token filter here is a literal. An agent or owner that is no subject token, and a home
// that is no channel token, is left out, never widened to a wildcard.
func (m *Manager) memberFilters(login string, sp MemberSphere) []string {
	p := m.cfg.Presence
	f := []string{PersonRecordSubject(p, login)}
	seen := map[string]bool{f[0]: true}
	add := func(subjects ...string) {
		for _, s := range subjects {
			if !seen[s] { // each once, in this order: an agent or home named twice adds nothing
				seen[s] = true
				f = append(f, s)
			}
		}
	}
	dropped := 0
	for _, a := range slices.Concat(sp.Agents, sp.Ended) {
		tok := ownerToken(a.Owner)
		if tok == "-" || !agentRE.MatchString(a.Name) || a.Name == PersonDeliverToken {
			dropped++
			continue
		}
		owned := []string{p + "." + tok + "." + a.Name}
		if sp.Anchor != "" && a.Owner == sp.Anchor { // #1623: own agents' machines alone
			owned = append(owned, MachineSubject(p, tok, a.Name))
		}
		add(append(owned, p+".attest."+a.Name+".v1")...)
	}
	for _, ch := range sp.Homes {
		if !channelRE.MatchString(ch) {
			dropped++
			continue
		}
		add(m.homePresence(ch)...)
	}
	if dropped > 0 && m.log != nil {
		// the count only: a value that is no subject token is not written to the log either
		m.log.Warn("consumers", "event", "a member's sphere values that are no subject token left out", "dropped", dropped)
	}
	return f
}

// EnsureMember makes or keeps the consumers of one login of a member who is no operator (ADR-035
// point 3): the presence consumer on the member's filters and the theft notices of their own
// anchor, never a stats consumer (a stats consumer of this login from before is removed). The
// person's login cap counts these logins with the operator's. Everything else is EnsurePerson's:
// at a renewal with the same filters the consumer is kept, with changed ones it is made anew; a
// consumer of that name that is someone else's is an error. The filter list always holds the
// login's own record, so the consumer never reads a whole stream.
func (m *Manager) EnsureMember(ctx context.Context, person string, id Identity, login string, sp MemberSphere, maxLogins int) error {
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) {
		return fmt.Errorf("consumers: person %q or login %q is not valid", person, login)
	}
	unlock := m.lock("person\x00" + person)
	defer unlock()
	presName, statsName := PersonConsumerNames(person, login)
	if err := m.capLogins(ctx, person, login, maxLogins); err != nil {
		return err
	}
	meta := func() map[string]string {
		return id.into(map[string]string{metaPerson: person, metaPersonLogin: login})
	}
	pres := m.memberPresence(login, presName, sp, meta())
	if err := m.ensurePersonConsumer(ctx, PresenceStream, pres, person); err != nil {
		return err
	}
	if err := m.dropPersonConsumer(ctx, StatsStream, statsName, person); err != nil {
		return err
	}
	return m.ensureNotices(ctx, person, ownerToken(id.Anchor), login, meta())
}

// memberPresence is a member's presence consumer on the sphere's filters, marked as a member's.
func (m *Manager) memberPresence(login, name string, sp MemberSphere, meta map[string]string) *nats.ConsumerConfig {
	homes := slices.Compact(slices.Sorted(slices.Values(sp.Homes)))
	meta[metaMember] = "1"
	meta[metaChannels] = strings.Join(homes, ",")
	return &nats.ConsumerConfig{
		Durable: name, DeliverSubject: PersonDeliver(login, "presence"),
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverLastPerSubjectPolicy,
		FilterSubjects:    m.memberFilters(login, MemberSphere{Homes: homes, Agents: sp.Agents, Ended: sp.Ended, Anchor: sp.Anchor}),
		InactiveThreshold: PersonInactiveThreshold, Metadata: meta, MemoryStorage: true,
	}
}

// MemberLogin is a member's login whose presence consumer someone still listens on: the login
// service finds the logged-in members in JetStream itself, so a restart or another replica sees
// the same ones (#1329). Anchor is the member's own anchor from the consumer's metadata (#1623):
// the consumer made anew reads the machine records of their own agents alone.
type MemberLogin struct {
	Person, Login, Sub, Anchor string
}

// isMemberPresence says whether a consumer is a person's presence consumer with the member marker
// that someone listens on (a push consumer with a bound subscription).
func isMemberPresence(ci *nats.ConsumerInfo) bool {
	md := ci.Config.Metadata
	if md[metaPerson] == "" || md[metaAgent] != "" {
		return false
	}
	return md[metaMember] == "1" && ci.PushBound
}

// MemberLogins lists the members' presence consumers that carry the member marker and have a
// listener on their deliver subject. One without the marker is from before 0.131.0's last
// renewal and becomes right at its next one; an operator's never has it.
func (m *Manager) MemberLogins(ctx context.Context) ([]MemberLogin, error) {
	cis, err := m.list(ctx, PresenceStream)
	if err != nil {
		return nil, err
	}
	var out []MemberLogin
	for _, ci := range cis {
		md := ci.Config.Metadata
		if !isMemberPresence(ci) || md[metaSub] == "" {
			continue
		}
		out = append(out, MemberLogin{Person: md[metaPerson], Login: md[metaPersonLogin], Sub: md[metaSub], Anchor: md[metaAnchor]})
	}
	return out, nil
}

// RefreshMember makes one member login's presence consumer anew on the sphere `read` returns,
// between two renewals (#1329). The sphere is read under the person's lock, so an older read never
// overwrites a newer one. It makes nothing that is not there: a consumer that is gone, is no
// member's, has no listener any more (a new one would start its 15 minutes again) or already has the
// filters is left alone. A new consumer reads the last record of each subject again, so nothing
// written before is lost; if it cannot be made after the old one is deleted, it tries once more and
// logs a warning, and the next renewal makes it. It says whether it made one.
func (m *Manager) RefreshMember(ctx context.Context, person, login string, read func(context.Context) (MemberSphere, error)) (bool, error) {
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) {
		return false, fmt.Errorf("consumers: person %q or login %q is not valid", person, login)
	}
	unlock := m.lock("person\x00" + person)
	defer unlock()
	name, _ := PersonConsumerNames(person, login)
	ci, err := m.memberConsumer(ctx, name, person)
	if err != nil || ci == nil {
		return false, err
	}
	sp, err := read(ctx)
	if err != nil {
		return false, err
	}
	meta := maps.Clone(ci.Config.Metadata)
	want := m.memberPresence(login, name, sp, meta)
	if samePerson(ci.Config, *want) {
		return false, nil
	}
	err = m.makeMemberAgain(ctx, want, person)
	return err == nil, err
}

// memberConsumer is the member's presence consumer of that name that RefreshMember may touch: nil
// when it is gone or is no member's with a listener, an error only when JetStream fails.
func (m *Manager) memberConsumer(ctx context.Context, name, person string) (*consumerInfo, error) {
	ci, err := m.info(ctx, PresenceStream, name)
	if err != nil || ci == nil {
		return nil, err
	}
	if ci.Config.Metadata[metaPerson] != person || !isMemberPresence(&ci.ConsumerInfo) {
		return nil, nil
	}
	return ci, nil
}

// makeMemberAgain makes the consumer anew (the old one is deleted first) and tries once more when
// that fails, with a warning: a member without presence waits for her next renewal otherwise.
func (m *Manager) makeMemberAgain(ctx context.Context, want *nats.ConsumerConfig, person string) error {
	err := m.ensurePersonConsumerOnce(ctx, PresenceStream, want, person)
	if err != nil {
		m.log.Warn("consumers", "event", "member consumer not made again, once more", "person", person, "reason", err.Error())
		err = m.ensurePersonConsumerOnce(ctx, PresenceStream, want, person)
	}
	return err
}

// PersonGoalsHistory is how far back the goals consumer starts: the whole GOALS stream, the
// updates the console draws a goal's trend and pace from (RT-6.43 step 13).
const PersonGoalsHistory = GoalsMaxAge

// EnsurePersonGoals makes or keeps the login's goals consumer on GOALS: the records of the
// last PersonGoalsHistory for exactly the channels it is handed, the ones the login's
// presence consumer reads and nothing wider (RT-6.46 step 4), delivered on
// deliver.person.<login>.goals. It says whether
// this login made or checked it with no error swallowed: only then may the credential read
// that subject (callout). None without the GOALS stream (GoalsOn) or without a channel (a
// consumer with no filter would read every home); with no channel an existing consumer of
// this person's own is deleted, so an older credential still connected stops receiving the
// homes the person left (at most its 15 minutes). A channel the person left changes the
// filters, so the consumer is made anew and its record is gone at the next login. A consumer
// of that name that is someone else's refuses the login; any other failure is logged like an
// agent's (goalsSoft) and the next login tries again. The consumers made before a login that
// is refused later stay until their inactive threshold ends them, as EnsurePerson's do.
// The person's lock is held here and again in EnsurePerson, one after the other: two logins
// of one person with different channel lists can end with the wider list until the next
// renewal, as the presence consumer can. Reading 90 days of the public channels' records is a
// push without flow control, like the stats consumer's history; the stream holds at most 1000
// records of 32 KiB per home.
func (m *Manager) EnsurePersonGoals(ctx context.Context, person string, id Identity, login string, channels []string) (bool, error) {
	return m.ensurePersonRecords(ctx, personRecords{
		stream: GoalsStream, what: "goals", on: m.GoalsOn, soft: m.goalsSoft, history: PersonGoalsHistory,
		filter: func(ch string) string { return m.cfg.Goals + "." + ch + ".v1" },
	}, person, id, login, channels)
}

// PersonAskCardsName is the login's askcards consumer, on ASKCARDS (#667).
// Service-side only, like the others.
func PersonAskCardsName(person, login string) string {
	return person + "_" + login + "_askcards"
}

// EnsurePersonAskCards makes or keeps the login's askcards consumer on ASKCARDS (#667, RT-6.43 step 3):
// the cards of exactly the channels it is handed, the ones whose ask records the login's
// presence consumer reads (<presence>.ask.<ch>.*, personFilters) and nothing wider, each
// as <askcards>.<ch>.*.*, from a day back (AskCardsMaxAge: the whole stream), delivered on
// deliver.person.<login>.askcards. It says whether this login made or checked it with no
// error swallowed: only then may the credential read that subject (callout). Everything
// else is EnsurePersonGoals's: none without the ASKCARDS stream (AskCardsOn) or without a
// channel, where an existing consumer of this person's own is deleted; a channel the
// person no longer sees makes the consumer anew; a consumer of that name that is someone
// else's refuses the login, any other failure is logged (askCardsSoft) and the next login
// tries again.
func (m *Manager) EnsurePersonAskCards(ctx context.Context, person string, id Identity, login string, channels []string) (bool, error) {
	return m.ensurePersonRecords(ctx, personRecords{
		stream: AskCardsStream, what: "askcards", on: m.AskCardsOn, soft: m.askCardsSoft, history: AskCardsMaxAge,
		filter: func(ch string) string { return m.cfg.AskCards + "." + ch + ".*.*" },
	}, person, id, login, channels)
}

// PersonPromptsName is the login's prompts consumer, on PROMPTS (console
// permission prompts, ADR-015 amendment). Service-side only, like the others.
func PersonPromptsName(person, login string) string {
	return person + "_" + login + "_prompts"
}

// PromptsHistory is how far back a login's prompts consumer starts: the whole stream.
const PromptsHistory = PromptsMaxAge

// PersonPromptsFilter is the one subject a login's prompts consumer reads:
// <prompt>.<the login's own anchor token>.*. Never a wildcard anchor; "" for an
// anchor that is no subject token ("-" or empty), which gets no consumer.
func PersonPromptsFilter(prefix, anchor string) string {
	tok := ownerToken(anchor)
	if anchor == "" || tok == "-" {
		return ""
	}
	return prefix + "." + tok + ".*"
}

// EnsurePersonPrompts makes or keeps the login's prompts consumer on PROMPTS
// (console permission prompts, ADR-015 amendment, RT-6.43): exactly one filter,
// <prompt>.<this login's own anchor token>.*, taken from the login's own record
// (id.Anchor), never from a request; from the start of the stream (35 minutes),
// delivered on deliver.person.<login>.prompts. It says whether this login made
// or checked it with no error swallowed: only then may the credential read that
// subject (callout). None without the PROMPTS stream (PromptsOn) or for an
// anchor whose token is "-" or empty, where an existing consumer of this
// person's own is deleted; a consumer of that name that is someone else's
// refuses the login, any other failure is logged (promptsSoft).
func (m *Manager) EnsurePersonPrompts(ctx context.Context, person string, id Identity, login string) (bool, error) {
	start := m.cfg.Now().Add(-PromptsHistory)
	return m.ensurePersonOwn(ctx, personOwn{
		stream: PromptsStream, on: m.PromptsOn, soft: m.promptsSoft, filter: PersonPromptsFilter(m.cfg.Prompts, id.Anchor),
		cfg: nats.ConsumerConfig{
			Durable: PersonPromptsName(person, login), DeliverSubject: PersonDeliver(login, "prompts"),
			DeliverPolicy: nats.DeliverByStartTimePolicy, OptStartTime: &start,
		},
	}, person, id, login)
}

// personRecords is one of a login's consumers made per channel it is handed
// (EnsurePersonGoals, EnsurePersonAskCards).
type personRecords struct {
	stream  string                                                           // GOALS or ASKCARDS
	what    string                                                           // the name's and the deliver subject's last token
	on      func() bool                                                      // the stream is there
	soft    func(context.Context, string, func(context.Context) error) error // goalsSoft or askCardsSoft
	history time.Duration                                                    // how far back it starts
	filter  func(ch string) string                                           // the channel's filter
}

// ensurePersonRecords makes or keeps one of them. After a home was closed the login's next
// renewal names it no more and finds the consumer the same, since SweepChannel took the home
// out of its filters and its metadata (RT-6.50 step 8); it is made anew only when the sweep
// had to delete it.
func (m *Manager) ensurePersonRecords(ctx context.Context, r personRecords, person string, id Identity, login string,
	channels []string) (bool, error) {
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) {
		return false, fmt.Errorf("consumers: person %q or login %q is not valid", person, login)
	}
	channels = slices.Compact(slices.Sorted(slices.Values(channels)))
	for _, ch := range channels {
		if !channelRE.MatchString(ch) {
			return false, fmt.Errorf("consumers: channel %q is not valid", ch)
		}
	}
	if !r.on() {
		return false, nil
	}
	defer m.lock("person\x00" + person)()
	name := person + "_" + login + "_" + r.what
	if len(channels) == 0 {
		return false, r.soft(ctx, person, func(ctx context.Context) error {
			return m.dropPersonConsumer(ctx, r.stream, name, person)
		})
	}
	filters := make([]string, 0, len(channels))
	for _, ch := range channels {
		filters = append(filters, r.filter(ch))
	}
	start := m.cfg.Now().Add(-r.history)
	cfg := &nats.ConsumerConfig{
		Durable: name, DeliverSubject: PersonDeliver(login, r.what),
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverByStartTimePolicy, OptStartTime: &start,
		FilterSubjects: filters, InactiveThreshold: PersonInactiveThreshold,
		Metadata:      id.into(map[string]string{metaPerson: person, metaPersonLogin: login, metaChannels: strings.Join(channels, ",")}),
		MemoryStorage: true,
	}
	verified := false
	err := r.soft(ctx, person, func(ctx context.Context) error {
		err := m.ensurePersonConsumer(ctx, r.stream, cfg, person)
		verified = err == nil
		return err
	})
	return verified, err
}

// dropPersonConsumer deletes a login's consumer on stream when it is this person's own.
func (m *Manager) dropPersonConsumer(ctx context.Context, stream, name, person string) error {
	ci, err := m.info(ctx, stream, name)
	if err != nil || ci == nil || ci.Config.Metadata[metaPerson] != person || ci.Config.Metadata[metaAgent] != "" {
		return err
	}
	return m.delete(ctx, stream, ci.Name)
}

// SetNoticesOpen says whether the notices bucket is open (RT-6.35 step 6): a
// login service that starts without it calls it with false before its first
// login and with true once the bucket opened. While it is closed a person's
// login gets no notices consumer; the next login after it opened makes it.
// Open unless set.
func (m *Manager) SetNoticesOpen(open bool) { m.noNotices.Store(!open) }

// ensureNotices makes or keeps the login's consumer on the notices bucket:
// every record of the person's own anchor, the last per key, then each change
// (a new notice, a confirmation, one dropped at the cap), never another
// owner's; none for an anchor that is no subject token, such as "-" (RT-6.34).
// It is the last of the three and fails the login only when a consumer of its
// name belongs to someone else (RT-6.35 step 6): it takes at most half the
// time left, so the login's record after it keeps its time, and any other
// failure is logged, at most every notices.OffLogEvery with the number
// unlogged since; the person's next login tries again.
func (m *Manager) ensureNotices(ctx context.Context, person, anchor, login string, meta map[string]string) error {
	plain := strings.ReplaceAll(anchor, "~", ".")
	if anchor == "-" || ownerToken(plain) != anchor || m.noNotices.Load() {
		return nil
	}
	if dl, ok := ctx.Deadline(); ok {
		var cancel context.CancelFunc
		ctx, cancel = context.WithDeadline(ctx, time.Now().Add(time.Until(dl)/2))
		defer cancel()
	}
	nt := &nats.ConsumerConfig{
		Durable: PersonNoticesName(person, login), DeliverSubject: PersonDeliver(login, "notices"),
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverLastPerSubjectPolicy,
		FilterSubjects: []string{notices.Filter(plain)}, InactiveThreshold: PersonInactiveThreshold,
		Metadata: meta, MemoryStorage: true,
	}
	err := m.ensurePersonConsumer(ctx, notices.Stream, nt, person)
	if err == nil || errors.Is(err, errNotTheirs) {
		return err
	}
	m.nmu.Lock()
	now := m.cfg.Now()
	if !m.nlogged.IsZero() && now.Sub(m.nlogged) < notices.OffLogEvery {
		m.nquiet++
		m.nmu.Unlock()
		return nil
	}
	quiet := m.nquiet
	m.nlogged, m.nquiet = now, 0
	m.nmu.Unlock()
	m.log.Warn("consumers", "event", "a person's notices consumer not made; their next login tries again",
		"person", person, "unlogged", quiet, "err", err.Error())
	return nil
}

// ensurePersonConsumer keeps an existing consumer that is the same, else
// makes it (anew).
func (m *Manager) ensurePersonConsumer(ctx context.Context, stream string, want *nats.ConsumerConfig, person string) error {
	return m.remade(ctx, stream, func(ctx context.Context) error { return m.ensurePersonConsumerOnce(ctx, stream, want, person) })
}

func (m *Manager) ensurePersonConsumerOnce(ctx context.Context, stream string, want *nats.ConsumerConfig, person string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	ci, err := m.info(ctx, stream, want.Durable)
	if err != nil {
		return err
	}
	if ci != nil {
		if ci.Config.Metadata[metaPerson] != person || ci.Config.Metadata[metaAgent] != "" {
			return fmt.Errorf("consumer %s %w", want.Durable, errNotTheirs)
		}
		if samePerson(ci.Config, *want) {
			return nil
		}
		if err := m.delete(ctx, stream, want.Durable); err != nil {
			return err
		}
		m.log.Info("consumers", "event", "person consumer made anew", "person", person, "consumer", want.Durable)
	}
	if _, err := m.js.AddConsumer(stream, want, nats.Context(ctx)); err != nil {
		return fmt.Errorf("consumer %s: %w", want.Durable, err)
	}
	return nil
}

// samePerson: the existing consumer delivers where and what is wanted, and
// nothing more (no acks, no flow control, no group). A heartbeat only as wanted: the trust
// consumer's one value (PersonTrustHeartbeat), none for every other.
func samePerson(have, want nats.ConsumerConfig) bool {
	return slices.Equal(filtersOf(have), filtersOf(want)) &&
		have.DeliverSubject == want.DeliverSubject && have.AckPolicy == nats.AckNonePolicy &&
		!have.FlowControl && have.Heartbeat == want.Heartbeat && have.DeliverGroup == "" &&
		have.InactiveThreshold == want.InactiveThreshold && sameReplay(have, want) &&
		have.MemoryStorage == want.MemoryStorage &&
		sameMeta(have.Metadata, want.Metadata, metaPersonLogin, metaChannels, metaAnchor, metaSub, metaMember)
}

// sameReplay: the existing consumer replays what is wanted, how it is wanted. The start time
// is the login's now less the history, so a kept consumer's is earlier than the wanted one and
// an exact match would make it anew at every login: it differs only when it starts later (it
// would hold less history) or when only one of the two names a start.
func sameReplay(have, want nats.ConsumerConfig) bool {
	sameStart := have.OptStartTime == want.OptStartTime || // neither names one
		have.OptStartTime != nil && want.OptStartTime != nil && !have.OptStartTime.After(*want.OptStartTime)
	return sameStart && have.DeliverPolicy == want.DeliverPolicy && have.ReplayPolicy == want.ReplayPolicy &&
		have.HeadersOnly == want.HeadersOnly && have.RateLimit == want.RateLimit
}

// capLogins refuses a new login when the person's other logins on PRESENCE
// reach maxLogins (< 1: no cap). The login's own consumer counts as a renewal.
func (m *Manager) capLogins(ctx context.Context, person, login string, maxLogins int) error {
	if maxLogins < 1 {
		return nil
	}
	cis, err := m.list(ctx, PresenceStream)
	if err != nil {
		return err
	}
	others := 0
	for _, ci := range cis {
		if ci.Config.Metadata[metaPerson] != person || ci.Config.Metadata[metaAgent] != "" {
			continue
		}
		if ci.Config.Metadata[metaPersonLogin] == login {
			return nil
		}
		others++
	}
	if others >= maxLogins {
		return fmt.Errorf("%w: %d", ErrTooManyLogins, others)
	}
	return nil
}
