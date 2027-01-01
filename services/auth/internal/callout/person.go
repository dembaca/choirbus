package callout

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/nats-io/jwt/v2"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// The operator console's path (RT-6.43, the addition of 2026-11-25 to
// ADR-015, points 1 to 6): the console's server connects to NATS with its own
// key pair for one operator's login and the operator's Keycloak access token,
// bare, as the connect token (no JSON hello). A token whose `azp` is the
// console's client takes this path; every other connect token the agents'
// path, which refuses a console token, as this one refuses the bus's.
//
// The credential: named <CB_AUTH_PERSON_PREFIX><anchor> (the anchor the
// directory holds for the token's `sub`, "." written as "~"), 15 minutes,
// subscribe only on deliver.person.<login>.>, where <login> is the login's
// whole public key, lower-cased, and publish only on
// notice.confirm.<anchor>.<login>: the owner's "Seen" on their own theft
// notice, which the login service checks and keeps (RT-6.34, notices.Store;
// the owner's go of 2026-11-29), and on <bus>.ans.<home>.<anchor>, an answer
// to an ask, for each home where an agent that is the person's or trusts the
// person directly asks (issue 285, the owner's go of 2026-11-29, ask
// n1:ai-agent-bus-dev:2341; Persons.Answerable), and on <bus>.note.<home>.<anchor>,
// a remark in the same homes (#770), from any login the Keycloak session still
// renews (#1167, answerRight). The asking agent's MCP server
// checks the answer (RT-6.11, the MCP side in PR #392). No JetStream API, no inbox: what the
// person reads comes from the push consumers the login service makes for that login
// (consumers.EnsurePerson and its siblings: presence, stats, the person's own theft notices,
// goal records, ask cards, the person's own permission prompts and, from 0.134.0, the settings
// the person signed and sent to their agents' hosts, in every home: which approvals need no
// signature, whose requests their agents answer, whom they follow, #1595), so whoever takes
// over the console's server can read what the person reads, mark that person's own notices seen
// and answer and remark, as that person, on the asks of agents that trust them, and do nothing else (RISK-12,
// RISK-14). The console never derives the person's name: at each issue
// the service writes the login's own record (PersonRecord) on
// consumers.PersonRecordSubject, which only that login's consumer delivers.

// DefaultPersonPrefix starts a person's NATS name.
const DefaultPersonPrefix = "person-"

// DefaultMaxLogins: logins one person may hold at once (browsers, tabs of
// separate sessions); each holds its consumers, at most one of a kind, until 15 minutes after it ends.
const DefaultMaxLogins = 8

// maxPersonSubs: the login's subscriptions — the deliver subjects of an
// operator's seven consumers (presence, stats, notices, goals, askcards,
// prompts, trust, #1595; a member's six have no stats), the answers of the
// console's requests (deliver.person.<login>.req.>, #796) and the one thread
// read's own (deliver.person.<login>.thread.<read>, #796) — the reads run one
// at a time (the reader's lock), so an operator's worst is nine, a member's
// eight, and the tenth is a spare; the server counts them per connection, so
// a reconnect holds the same ten again (pinned by
// TestAPersonsSubscriptionsFitTheConsolesConsumersThroughAReconnect).
const maxPersonSubs = 10

// Console is the console's path in the configuration.
type Console struct {
	// ClientID is the console's Keycloak client (CB_AUTH_CONSOLE_CLIENT_ID): a
	// token's `azp` must be it and its `aud` must name it. Empty: the path
	// is off and no person's credential is issued.
	ClientID string
	// OperatorGroup must be in the token's group claim at every issue
	// (CB_AUTH_OPERATOR_GROUP), compared as the member group is (token.InGroup): a
	// top-level group with or without its leading "/", a subgroup by its full path.
	OperatorGroup string
	// PersonPrefix starts a person's name (CB_AUTH_PERSON_PREFIX).
	PersonPrefix string
	// MaxLogins bounds the logins one person holds consumers for at once
	// (CB_AUTH_PERSON_MAX_LOGINS); a new login above it is refused.
	MaxLogins int
	// Metrics turns the console's unattended metrics page on
	// (CB_AUTH_CONSOLE_METRICS, default off): the service's two consumers are
	// made at the start and kept (consumers.EnsureMetrics, #158). Nothing
	// else: the account that reads them is a static nkey of the NATS
	// configuration, subscribe-only.
	Metrics bool
}

func (c Console) withDefaults() Console {
	if c.PersonPrefix == "" {
		c.PersonPrefix = DefaultPersonPrefix
	}
	if c.MaxLogins == 0 {
		c.MaxLogins = DefaultMaxLogins
	}
	return c
}

// checkConsole: with the path on, an operators' group, and a person prefix
// that no agent's name can share: it differs from the name prefix, neither
// starts the other, and it ends in "-", so no name it makes is another
// reader's deliver token (the bridge's "bridge").
func (c Config) checkConsole() error {
	con := c.Console
	if con.ClientID == "" {
		return nil
	}
	if con.OperatorGroup == "" {
		return errors.New("callout: the operators' group must be set with the console's client")
	}
	if err := token.CheckGroup(con.OperatorGroup); err != nil {
		return fmt.Errorf("callout: the operators' %w", err)
	}
	switch {
	case con.MaxLogins < 1 || con.MaxLogins > 64:
		return fmt.Errorf("callout: at most %d logins per person: from 1 to 64", con.MaxLogins)
	case !plain(con.PersonPrefix) || !strings.HasSuffix(con.PersonPrefix, "-"):
		return fmt.Errorf("callout: person prefix %q: letters, digits, - and _, ending in -", con.PersonPrefix)
	case c.NamePrefix != "" && (strings.HasPrefix(con.PersonPrefix, c.NamePrefix) || strings.HasPrefix(c.NamePrefix, con.PersonPrefix)):
		// Without a name prefix an agent's name is its hash, which holds no "-"
		// and so never starts with a person prefix (checkName refuses one anyway).
		return fmt.Errorf("callout: person prefix %q and name prefix %q: neither may start the other", con.PersonPrefix, c.NamePrefix)
	}
	return nil
}

// PersonVerifier checks a console token against the realm
// (token.Verifier.VerifyRealm, configured for the console's client).
type PersonVerifier interface {
	VerifyRealm(ctx context.Context, raw string) (token.Identity, error)
}

// Persons is the directory's part of the path (directory.Persons).
type Persons interface {
	// Anchor is the anchor held for `sub`; false: none, no credential.
	Anchor(ctx context.Context, sub string) (string, bool, error)
	// Visible are the channels the person may see.
	Visible(ctx context.Context, sub string) ([]string, error)
	// Readable are the channels whose goal records the person may read: their
	// memberships and the public channels, not those of agents that trust them.
	Readable(ctx context.Context, sub string) ([]string, error)
	// Answerable are the homes where the person may answer an ask from the
	// console: those of the agents that are theirs or trust them directly,
	// by the trust index, never a channel the person may only read.
	Answerable(ctx context.Context, sub string) ([]string, error)
}

// PersonConsumers makes a login's consumers (consumers.Manager). The
// service's Consumers must offer it for the path to issue anything.
type PersonConsumers interface {
	// id: the person's anchor, for its own theft notices (RT-6.34), and `sub`; both go into the
	// consumers' metadata for the brake's sweep (#336).
	EnsurePerson(ctx context.Context, person string, id consumers.Identity, login string, channels []string, maxLogins int) error
}

// PersonGoalsConsumers makes a login's goals consumer (RT-6.46 step 4) and says whether this
// login made or checked it. A Consumers that offers no such method gives no login the goals.
type PersonGoalsConsumers interface {
	EnsurePersonGoals(ctx context.Context, person string, id consumers.Identity, login string, channels []string) (bool, error)
}

// PersonAskCardsConsumers makes a login's askcards consumer (#667) and says whether this login
// made or checked it. A Consumers that offers no such method gives no login the ask cards.
type PersonAskCardsConsumers interface {
	EnsurePersonAskCards(ctx context.Context, person string, id consumers.Identity, login string, channels []string) (bool, error)
}

// PersonTrustHomes is what a Persons offers beyond Persons to give a person the right to
// publish trust objects (ADR-024, RT-6.52): the homes of the agents that are theirs, for the
// person's own key at those agents' hosts. From 0.134.0 the open homes the person owns or
// belongs to count too, which a directory offers as GroupTrustHomes; one that offers only this
// gives the agents' homes alone. A directory without it grants no trust right (fail closed).
type PersonTrustHomes interface {
	TrustHomes(ctx context.Context, sub string) (owned []string, err error)
}

// PersonPromptsConsumers makes a login's prompts consumer (console permission prompts,
// ADR-015 amendment) and says whether this login made or checked it. A Consumers that offers
// no such method gives no login the prompts.
type PersonPromptsConsumers interface {
	EnsurePersonPrompts(ctx context.Context, person string, id consumers.Identity, login string) (bool, error)
}

// PersonTrustConsumers makes a login's trust consumer (the person's own signed settings, #1595)
// and says whether this login made or checked it. A Consumers that offers no such method gives no
// login its settings to read.
type PersonTrustConsumers interface {
	EnsurePersonTrust(ctx context.Context, person string, id consumers.Identity, login string) (bool, error)
}

type personHooks struct {
	verifier PersonVerifier
	dir      Persons
}

// Reasons a person's connection is refused.
var (
	ErrPersonPath  = errors.New("the console's path is not set up")
	ErrNotOperator = errors.New("not in the operators' group")
	ErrUnbound     = errors.New("no anchor in the directory for this identity")
)

// SetPersons wires the console's path: the console's token check and the
// directory. Without it a console token is refused.
func (s *Service) SetPersons(v PersonVerifier, d Persons) {
	s.cmu.Lock()
	defer s.cmu.Unlock()
	s.persons = personHooks{verifier: v, dir: d}
}

func (s *Service) personHooks() personHooks {
	s.cmu.RLock()
	defer s.cmu.RUnlock()
	return s.persons
}

// personToken says whether the connect token takes the console's path: the
// path is on, the token is no JSON hello, and its unchecked `azp` is the
// console's client. Everything is checked after that.
func (s *Service) personToken(connect string) (string, bool) {
	if s.cfg.Console.ClientID == "" || strings.HasPrefix(strings.TrimSpace(connect), "{") {
		return "", false
	}
	return connect, token.Client(connect) == s.cfg.Console.ClientID
}

// loginOf is a login's token in names and subjects: its whole public key,
// lower-cased.
func loginOf(key string) string { return strings.ToLower(key) }

// AnswerToken is the second token of an answer's subject,
// <bus>.ans.<home>.<anchor> (issue 285): a subject of its own beside the
// bridge's people subject <bus>.hu, which stays the bridge's alone. The
// sender is the last token, the person's anchor, as on <bus>.hu.
const AnswerToken = "ans"

// RemarkToken is the second token of a person's remark in an ask's thread,
// <bus>.note.<home>.<anchor> (#770, ADR-031 point 2): a subject of its own beside
// the answer's, so nothing on it is ever decoded as an answer, and on the same
// credential, for the same homes and within the same window. The sender is the
// last token, the person's anchor.
const RemarkToken = consumers.RemarkToken

// RelayToken is the second token of the bridge's report of an agent's refused
// post, <prefix>.relay.dm.<agent>.<the bridge bot's id> (RT-6.47 step 13): the
// bridge's credential publishes it, and every agent's credential denies it.
const RelayToken = "relay"

// MachineToken is the second token of the machine record's subject,
// <presence>.machine.<owner token>.<agent> (#1623): the agent's own statement
// of which machine it runs on, display only.
const MachineToken = consumers.MachineToken

// MaxAnswer is a person's payload limit: an answer is at most 1024 bytes
// (the MCP server's decode_console_answer refuses more, RT-6.11, PR #392),
// and a confirmation at most notices.MaxRequest (128), which the notices
// service checks itself. NATS holds one payload limit per connection, so it
// is the larger of the two, the smallest that covers both.
const MaxAnswer = 1024

// MaxPersonPayload is a person's payload limit since a remark (#770, ADR-031 point 2): a
// remark's body is at most 8 KiB, and NATS holds one payload limit per connection, so the
// answer's decoders keep MaxAnswer while a captured console can store answer and
// confirmation bodies of up to this size on the BUS stream (RISK-12, RISK-14). It is the
// limit that signed approvals plan for the answer's format v2 (ADR-022 point 4).
const MaxPersonPayload = 8 * 1024

// The fresh-login window of the trust right (RT-6.52 step 10a, #628, the addition to
// ADR-015): a person's credential carries a trust subject only while the Keycloak
// login it comes from (the token's `auth_time`, which a refresh keeps) is
// less than AnswerLoginWindow old, or at most AnswerLoginSkew ahead of this
// service's clock, and it ends when the window does. The answer and remark
// rights had the same window until 0.127.0; they have none since (#1167, the
// owner's decisions of 2026-12-16 and 2026-12-17). The console's answers.LOGIN_FRESH_SEC and LOGIN_SKEW_SEC are the
// same numbers (a test reads both sides).
const (
	AnswerLoginWindow = 600 * time.Second
	AnswerLoginSkew   = 60 * time.Second
)

// answerRight is what a person's credential may answer and remark on: the
// homes of the directory's answerable ones that are channel tokens, the
// credential's expiry (Lifetime from now) and the right's end (Unix seconds):
// with at least one home the right ends with the credential, else 0. No fresh
// login is asked for since 0.127.0 (#1167, the owner's decision of 2026-12-16 in
// the bus thread yij7o31yuibeppodmeqkmunuha): a 👍 in the chat asks for none
// either, and an approval that needs more is signed with a passkey (RT-6.56).
// The remark right (#770, ADR-031 point 1) follows it in the same homes, also
// without the window (the owner's decision of 2026-12-17, bus thread
// n1:ai-agent-bus-dev:24800); only the trust right keeps it (RT-6.52 step 10a).
// The right is read at every issue, so it lasts as long as the console renews
// the credential, that is as long as the Keycloak session gives it tokens.
func answerRight(homes []string, now time.Time) (granted []string, exp, until int64) {
	exp = now.Add(Lifetime).Unix()
	granted = slices.DeleteFunc(slices.Clone(homes), func(h string) bool { return checkToken(h) != nil })
	if len(granted) == 0 {
		return nil, exp, 0
	}
	return granted, exp, exp
}

// loginWindow is the end of the fresh-login window of the trust right (RT-6.52 step 10a); the
// answer and remark rights' too until 0.127.0: ok only for a token with `auth_time` less than AnswerLoginWindow old and at
// most AnswerLoginSkew ahead of now. A token without `auth_time` never has one (fail closed) and
// says so in the log.
func (s *Service) loginWindow(id token.Identity, now time.Time) (end time.Time, ok bool) {
	if id.AuthTime.IsZero() {
		s.log.Warn("auth callout", "event", "console token without auth_time: no trust right", "sub", id.Subject)
		return time.Time{}, false
	}
	end = id.AuthTime.Add(AnswerLoginWindow)
	if now.Sub(id.AuthTime) < -AnswerLoginSkew || !now.Before(end) {
		return time.Time{}, false
	}
	return end, true
}

// TrustSubject is the subject the owner of an agent in home publishes a trust object on:
// <trust>.<home>.<anchor token>, the sender the last token (ADR-024, RT-6.52).
func TrustSubject(trust, home, tok string) string { return trust + "." + home + "." + tok }

// AnswerSubject is the subject a person with the anchor token tok answers on
// in home.
func AnswerSubject(bus, home, tok string) string {
	return bus + "." + AnswerToken + "." + home + "." + tok
}

// RemarkSubject is the subject a person with the anchor token tok writes a remark on
// in home (#770): the answer's homes and window, its own token.
func RemarkSubject(bus, home, tok string) string {
	return bus + "." + RemarkToken + "." + home + "." + tok
}

// trustOn says whether the TRUST stream is there (the consumer management's TrustOn): until
// it is, or without consumer management, no credential carries a trust right.
func (s *Service) trustOn() bool {
	t, ok := s.consumerHook().(interface{ TrustOn() bool })
	return ok && t.TrustOn()
}

// trustRight is the homes a person may publish trust objects in (ADR-024 and its amendment of
// 2026-12-31, RT-6.52): on their own subject of each of owned, prefix the stream's subject
// prefix. owned are the homes of their own agents and, from 0.134.0, the open homes they own or
// belong to (trustHomesOf). Never another person's subject, and <trust>.in.<home>.* is in
// no credential since 0.123.0. Empty when the Persons offers no PersonTrustHomes, the login is not
// fresh, or the TRUST stream is off.
type trustRight struct {
	prefix string
	owned  []string
}

// trustRightOf reads the person's homes and applies the fresh-login window: the right is
// there only for a fresh login, and the credential expires with the window when it is. exp is
// the credential's expiry so far; the new one and the right's homes come back. The stream not
// being there (trustOn false) grants nothing.
func (s *Service) trustRightOf(ctx context.Context, dir Persons, id token.Identity, now time.Time, exp int64,
	trustOn bool) (tr trustRight, newExp int64, err error) {
	th, ok := dir.(PersonTrustHomes)
	if !ok || !trustOn {
		return trustRight{}, exp, nil
	}
	owned, cut, err := TrustHomes(ctx, th, whoOf(id))
	if err != nil {
		return trustRight{}, exp, fmt.Errorf("%w: trust homes: %v", token.ErrDirectory, err)
	}
	if len(owned) == 0 {
		return trustRight{}, exp, nil
	}
	end, ok := s.loginWindow(id, now)
	if !ok {
		return trustRight{}, exp, nil
	}
	if cut {
		s.log.Warn("auth callout", "event", "trust homes cut: the homes beyond the bound get no trust right",
			"sub", id.Subject, "homes", len(owned))
	}
	return trustRight{prefix: s.cfg.Subjects.Trust, owned: owned}, min(exp, end.Unix()), nil
}

// personRights is what a person's credential may publish in which homes: answers and
// remarks in homes, trust objects (a fresh login's) in trust's, role wishes for wish's targets,
// and the chat link request of this login (#796) (personPermissions).
type personRights struct {
	homes []string
	trust trustRight
	wish  wishRight
	req   string // the request subjects' prefix, for the chat link request
}

// personRightsOf reads an operator's rights at this issue, with the credential's expiry and the
// answer right's end (answerUntil): 0 without an answerable home, else the credential's end, which
// the trust right may cut. A directory read that fails is the error, which refuses the credential.
func (s *Service) personRightsOf(ctx context.Context, dir Persons, id token.Identity, now time.Time) (r personRights,
	exp, answerUntil int64, err error) {
	// Read at every issue, so the right follows the trust index at each
	// renewal (15 minutes at most): a trust an agent's host dropped is gone
	// with the person's next credential. Not for an ended agent: its record, with
	// the trust its last credential had, counts until AnswerGrace past that one.
	homes, err := dir.Answerable(ctx, id.Subject)
	if err != nil {
		return r, 0, 0, fmt.Errorf("%w: answerable homes: %v", token.ErrDirectory, err)
	}
	// No fresh login for an answer or a remark since 0.127.0 (#1167): the right lasts the
	// credential's life.
	r.homes, exp, answerUntil = answerRight(homes, now)
	// The right to publish trust objects (ADR-024, RT-6.52): a fresh login, the homes of the
	// person's own agents and the open homes they own or belong to; it may end the credential sooner, and the answer right with it.
	if r.trust, exp, err = s.trustRightOf(ctx, dir, id, now, exp, s.trustOn()); err != nil {
		return r, 0, 0, err
	}
	// The role wish (RT-6.70 step 2): the own agents in the homes the person owns, at any time in
	// the login, bound to neither the fresh-login window nor the trust right.
	if r.wish, err = s.wishRightOf(ctx, dir, id.Subject); err != nil {
		return r, 0, 0, err
	}
	// The chat link request of this login (#796).
	r.req = s.cfg.Subjects.Req
	return r, exp, min(answerUntil, exp), nil
}

// allowEach allows subject(h) for each home h that is a channel token.
func allowEach(list *jwt.StringList, homes []string, subject func(h string) string) {
	for _, h := range homes {
		if checkToken(h) == nil {
			list.Add(subject(h))
		}
	}
}

// personPermissions: publish only the login's own confirmation subject
// (RT-6.34), an answer under the person's own anchor in each of homes
// (issue 285; channel tokens, no wildcard) and a remark in each of them
// (#770, ADR-031 point 1), a trust object in each home of the trust right
// (a fresh login's, RT-6.52) and the two role wishes for each own agent in a home
// the person owns (RT-6.70 step 2); an allow list, so every other subject is refused, and no deny, which would win over it. Subscribe only on
// the login's deliver subjects.
func personPermissions(bus, tok, login string, r personRights) jwt.Permissions {
	var p jwt.Permissions
	p.Pub.Allow.Add(notices.ConfirmSubject(tok, login))
	allowEach(&p.Pub.Allow, r.homes, func(h string) string { return AnswerSubject(bus, h, tok) })
	allowEach(&p.Pub.Allow, r.homes, func(h string) string { return RemarkSubject(bus, h, tok) })
	for _, h := range r.trust.owned {
		p.Pub.Allow.Add(TrustSubject(r.trust.prefix, h, tok))
	}
	allowWishes(&p.Pub.Allow, r.wish, tok)
	if r.req != "" {
		// the console's read of a home's posts asks the bridge for the chat links of the
		// ids it shows (#796): one request subject of this login's own, under the person's
		// anchor — the credential fixes it, and the bridge checks it against the home's
		// owner and members — answered on deliver.person.<login>.req.<request id>,
		// which the login already subscribes.
		p.Pub.Allow.Add(r.req + ".chatlinks." + tok + "." + login)
	}
	p.Sub.Allow.Add(DeliverPrefix + "." + consumers.PersonDeliverToken + "." + login + ".>")
	return p
}

// PersonRecord is the login's own record: who the credential is for, as the
// console shows it and compares an ask's `human` with.
type PersonRecord struct {
	V int `json:"v"`
	// Name is the person's NATS name, <CB_AUTH_PERSON_PREFIX><anchor>.
	Name string `json:"name"`
	// Anchor is the anchor in its subject form ("." as "~").
	Anchor string `json:"anchor"`
	IAT    int64  `json:"iat"`
	Exp    int64  `json:"exp"`
	// AnswerUntil is when the credential's answer right ends (Unix seconds,
	// RT-6.43 step 2, #628): its Exp when it carries one, else 0. The console
	// refuses an answer from then on without publishing it.
	AnswerUntil int64 `json:"answer_until"`
	// AnswerGrace is how long after an agent's credential ended this person may still answer
	// that agent's asks (seconds, #1547, RISK-56): directory.AnswerGrace when the credential
	// carries an answer right in at least one home, else 0. A console before 0.133.0 refuses a
	// record with this field, so the login service rolls it out after the console.
	AnswerGrace int64 `json:"answer_grace"`
}

// answerGraceOf is the record's AnswerGrace: the grace with an answer right (answerUntil set,
// which answerRight gives only with a home), else 0.
func answerGraceOf(answerUntil int64) int64 {
	if answerUntil == 0 {
		return 0
	}
	return int64(directory.AnswerGrace / time.Second)
}

// personConsumers makes an operator's consumers: presence, stats and notices, then the ones a login
// can go on without (optionalConsumers). It writes into the credential, so it runs before that is
// encoded.
func (s *Service) personConsumers(ctx context.Context, uc *jwt.UserClaims, person string, id consumers.Identity, login string,
	channels, readable []string) error {
	c := s.consumerHook()
	if c != nil {
		pc, ok := c.(PersonConsumers)
		if !ok {
			return ErrPersonPath
		}
		if err := pc.EnsurePerson(ctx, person, id, login, channels, s.cfg.Console.MaxLogins); err != nil {
			return fmt.Errorf("consumers could not be made: %w", err)
		}
	}
	return optionalConsumers(ctx, c, uc, person, id, login, readable, channels)
}

// optionalConsumers makes the consumers a console login can go on without, an operator's and a
// member's alike: its goal records (RT-6.46 step 4) of the channels goals, its ask cards (#667) of
// the channels cards, its own permission prompts (ADR-015 amendment) and its own signed settings
// (#1595). For each one this login did not make or check (the rights or the stream lost, no channel,
// or a Consumers without it, c nil too) it denies the credential the deliver subject: a consumer it
// could not remove or update may still carry a home the person has left. A consumer of such a name
// that is someone else's is the error, which refuses the login.
func optionalConsumers(ctx context.Context, c Consumers, uc *jwt.UserClaims, person string, id consumers.Identity, login string,
	goals, cards []string) error {
	for _, o := range []struct {
		what   string
		ensure func() (bool, error)
	}{
		{"goals", func() (bool, error) { return personGoals(ctx, c, person, id, login, goals) }},
		{"askcards", func() (bool, error) { return personAskCards(ctx, c, person, id, login, cards) }},
		{"prompts", func() (bool, error) { return personPrompts(ctx, c, person, id, login) }},
		{"trust", func() (bool, error) { return personTrust(ctx, c, person, id, login) }},
	} {
		made, err := o.ensure()
		if err != nil {
			return fmt.Errorf("consumers could not be made: %w", err)
		}
		if !made {
			uc.Permissions.Sub.Deny.Add(consumers.PersonDeliver(login, o.what))
		}
	}
	return nil
}

// personGoals makes the login's goals consumer when c offers it (PersonGoalsConsumers).
func personGoals(ctx context.Context, c Consumers, person string, id consumers.Identity, login string, readable []string) (bool, error) {
	pg, ok := c.(PersonGoalsConsumers)
	if !ok {
		return false, nil
	}
	return pg.EnsurePersonGoals(ctx, person, id, login, readable)
}

// personAskCards makes the login's askcards consumer (#667) for the channels it sees when c
// offers it (PersonAskCardsConsumers).
func personAskCards(ctx context.Context, c Consumers, person string, id consumers.Identity, login string, channels []string) (bool, error) {
	pa, ok := c.(PersonAskCardsConsumers)
	if !ok {
		return false, nil
	}
	return pa.EnsurePersonAskCards(ctx, person, id, login, channels)
}

// personPrompts makes the login's prompts consumer (console permission prompts) from the
// login's own anchor when c offers it (PersonPromptsConsumers).
func personPrompts(ctx context.Context, c Consumers, person string, id consumers.Identity, login string) (bool, error) {
	pp, ok := c.(PersonPromptsConsumers)
	if !ok {
		return false, nil
	}
	return pp.EnsurePersonPrompts(ctx, person, id, login)
}

// personTrust makes the login's trust consumer (#1595) from the login's own anchor when c offers it
// (PersonTrustConsumers).
func personTrust(ctx context.Context, c Consumers, person string, id consumers.Identity, login string) (bool, error) {
	pt, ok := c.(PersonTrustConsumers)
	if !ok {
		return false, nil
	}
	return pt.EnsurePersonTrust(ctx, person, id, login)
}

// visibleAndReadable reads the channels the person may see and, of them, those whose goal
// records it may read (memberships and public channels).
func visibleAndReadable(ctx context.Context, dir Persons, who directory.Who) (channels, readable []string, err error) {
	if channels, err = visibleOf(ctx, dir, who); err != nil {
		return nil, nil, fmt.Errorf("%w: channels: %v", token.ErrDirectory, err)
	}
	if readable, err = readableOf(ctx, dir, who); err != nil {
		return nil, nil, fmt.Errorf("%w: readable channels: %v", token.ErrDirectory, err)
	}
	return channels, readable, nil
}

// personAnchor is the anchor the directory holds for the person and its
// subject token; ErrUnbound without one. The brake holds a person as it holds
// their agents (RT-6.43 step 1, #336): by the `sub` and the anchor (a person
// here always has one); before anything is written.
func (s *Service) personAnchor(ctx context.Context, dir Persons, id token.Identity) (anchor, tok string, err error) {
	anchor, ok, err := dir.Anchor(ctx, id.Subject)
	if err != nil {
		return "", "", fmt.Errorf("%w: anchor: %v", token.ErrDirectory, err)
	}
	tok = ownerToken(anchor)
	if !ok || tok == "-" {
		return anchor, "", ErrUnbound
	}
	if by := s.brake.Holds(id.Subject, anchor); by != "" {
		s.logHold(by, id, anchor)
		return anchor, "", ErrStopped
	}
	return anchor, tok, nil
}

// enrolPerson is the person's anchor, written as an agent's login writes it
// (#856, RT-6.43 step 1): since ADR-032 no import makes a person known, so an
// operator who never logged an agent in is known from their first console
// login. The same checks as the agents' path: the bus's member group (no realm role,
// #1191: the group says who uses the bus; Keycloak alone says who holds an offline
// token, on the agents' path), a usable username, the brake by `sub` and then by the anchor, a pending claim
// redeemed by Anchors.Anchor, and the account index's held-name rule. Without a directory that writes
// (anchorHook nil, unit tests) it only reads, as before.
func (s *Service) enrolPerson(ctx context.Context, dir Persons, id token.Identity) (anchor, tok string, err error) {
	if s.anchorHook() == nil {
		return s.personAnchor(ctx, dir, id)
	}
	// the group before anything is read: a non-member learns nothing of the directory or of
	// the account index (nameOpenTo), and nothing is written for them
	if !token.InGroup(id.Groups, s.cfg.MemberGroup) {
		return "", "", ErrNotMember
	}
	if id.Owner == "" {
		return "", "", ErrBadUsername
	}
	if err := s.braked(ctx, id); err != nil {
		return "", "", err
	}
	// the name first, so a refusal for it writes nothing; a rival may still claim it between this read and
	// the index write below (a Keycloak username reused at that very moment), which Account then refuses,
	// after the identity and its anchor were written (RISK-44)
	if err := s.nameOpenTo(ctx, id); err != nil {
		return "", "", err
	}
	if anchor, err = s.anchorOf(ctx, id); err != nil {
		return anchor, "", err
	}
	if tok = ownerToken(anchor); tok == "-" {
		return anchor, "", ErrUnbound
	}
	// As on the agents' path, the account index from the token's
	// `preferred_username` (ADR-032 point 3): a name another identity holds
	// refuses the login until an administrator confirms the move.
	if ai, ok := s.anchorHook().(AccountIndex); ok {
		if err := ai.Account(ctx, id.Subject, id.Owner); err != nil {
			return anchor, "", accountIndexError(err)
		}
	}
	return anchor, tok, nil
}

// EnrolMember writes the directory entry of a member who comes to the console
// and is not known yet, as their first agent login would (RT-6.43 step 1,
// RT-6.50 step 1): the admin API calls it on a console person's first route, for
// a token it has already checked against the bus's member group. A member
// without a home cannot log an agent in (ErrNoHome, #863), so the console is where
// they start. The same checks as an operator's login (enrolPerson): the member
// group, a usable name, the brake, the account index; enrolPerson looks at the name first
// (nameOpenTo), so a refusal for it writes nothing. Without the console's path (SetPersons) it refuses.
func (s *Service) EnrolMember(ctx context.Context, id token.Identity) error {
	h := s.personHooks()
	if h.dir == nil {
		return ErrPersonPath
	}
	// the admin API checked the member group and dropped the groups (they must not
	// make a console token an administrator); enrolPerson checks it again
	id.Groups = []string{s.cfg.MemberGroup}
	_, _, err := s.enrolPerson(ctx, h.dir, id)
	return err
}

// nameOpenTo refuses, before anything is written, a name the account index gives
// to another identity, also one still being written (NameMoving), or holds back
// (pending an administrator's confirmation). The person's own name half-written,
// by another sign-in of theirs at the same moment, passes (#1537): the write
// below finishes it. enrolPerson writes the identity and its anchor, and redeems a confirmed
// claim's homes, before the index says no. A token outside the bus's member group is
// refused (ErrNotMember) before the index is asked; one without a username is left
// to enrolPerson.
func (s *Service) nameOpenTo(ctx context.Context, id token.Identity) error {
	nr, ok := s.anchorHook().(NameResolver)
	if !token.InGroup(id.Groups, s.cfg.MemberGroup) {
		return ErrNotMember // fail closed for a caller without its own group check (#1191)
	}
	if !ok || id.Owner == "" {
		return nil
	}
	sub, state, err := nr.ResolveName(ctx, "mattermost", id.Owner)
	switch {
	case errors.Is(err, directory.ErrBadKey):
		return ErrBadUsername
	case err != nil:
		return fmt.Errorf("%w: account index: %v", token.ErrDirectory, err)
	case state == directory.NamePending,
		state != directory.NameUnknown && sub != id.Subject:
		return ErrNameHeld
	}
	return nil
}

// personAllowed: the operator group names the console's operators (ErrNotOperator), and an
// operator is first one of the bus's members (CB_AUTH_MEMBER_GROUP, ErrNotMember, ADR-032 point 3).
func (s *Service) personAllowed(id token.Identity) error {
	if !token.InGroup(id.Groups, s.cfg.Console.OperatorGroup) {
		return ErrNotOperator
	}
	if !token.InGroup(id.Groups, s.cfg.MemberGroup) {
		return ErrNotMember
	}
	return nil
}

// authorizePerson issues an operator's credential. The login reads the trust index once, for all
// its lists (directory.WithTrustRead, #1547).
func (s *Service) authorizePerson(ctx context.Context, req *jwt.AuthorizationRequestClaims, raw string, now time.Time) (string, []any, error) {
	ctx = directory.WithTrustRead(ctx)
	opts := req.ConnectOptions
	key, err := hostKey(opts.Nkey, opts.SignedNonce, req.ClientInformation.Nonce)
	if err != nil {
		return "", nil, err
	}
	who := []any{"path", "person", "login_nkey", key}
	if err := s.brake.Stopped(); err != nil {
		return "", append(who, "brake", ByAll), err
	}
	h := s.personHooks()
	if h.verifier == nil || h.dir == nil {
		return "", who, ErrPersonPath
	}
	id, err := h.verifier.VerifyRealm(ctx, raw)
	if err != nil {
		return "", who, err
	}
	who = append(who, "sub", id.Subject, "jti", id.ID)
	s.hintShortNames(id)
	if err := s.personAllowed(id); err != nil {
		return s.otherThanOperator(ctx, req, key, id, now, who, h.dir, err)
	}
	anchor, tok, err := s.enrolPerson(ctx, h.dir, id)
	if err != nil {
		return "", append(who, "anchor", anchor), err
	}
	person, login := s.cfg.Console.PersonPrefix+tok, loginOf(key)
	who = append(who, "person", person, "login", login)
	ctx, noRecord := directory.WithNoRecord(ctx) // for the second read (RT-6.50 step 8)
	channels, readable, err := visibleAndReadable(ctx, h.dir, whoOf(id))
	if err != nil {
		return "", who, err
	}
	who = append(who, "channels", channels)
	rights, exp, answerUntil, err := s.personRightsOf(ctx, h.dir, id, now)
	if err != nil {
		return "", who, err
	}
	who = append(who, "answer_homes", rights.homes, "answer_until", answerUntil)
	who = append(who, "trust_owned", rights.trust.owned, "wish_agents", len(rights.wish.targets))

	uc := jwt.NewUserClaims(req.UserNkey)
	uc.Name = person
	uc.Audience = s.cfg.Account
	uc.IssuedAt = now.Unix()
	uc.Expires = exp
	g := personGrant{channels: channels, readable: readable, rights: rights, answerUntil: answerUntil,
		noRecord: noRecord.Homes()}
	uc.Permissions = personPermissions(s.cfg.Subjects.Prefix, tok, login, g.rights)
	uc.Limits.Subs = maxPersonSubs
	// It publishes a confirmation of at most notices.MaxRequest bytes, an
	// answer of at most MaxAnswer or a remark of at most MaxPersonPayload
	// (#770), so MaxPersonPayload is its payload limit: the server closes a
	// login that publishes more. A captured console server sends the login
	// service small confirmations, which the notices service rate-limits,
	// answers and remarks, which only the console bounds (and the bridge's
	// copy of a remark): each reaches every agent whose people consumer reads
	// that channel, guests included, and is stored in BUS, as an agent's own
	// posts may be (RISK-12, RISK-14). NATS checks this limit on what the
	// client publishes only, never on what is delivered to it.
	uc.Limits.Payload = MaxPersonPayload
	uc.AllowedConnectionTypes.Add(jwt.ConnectionTypeStandard)
	uc.Tags.Add("person")
	// the consumers, then the homes read again before the credential is encoded (RT-6.50 step 8)
	if g, err = s.personIssue(ctx, uc, h.dir, id, personLogin{person, login, tok, consumers.Identity{Anchor: anchor, Sub: id.Subject}},
		g); err != nil {
		return "", who, err
	}
	vr := jwt.CreateValidationResults()
	uc.Validate(vr)
	if errs := vr.Errors(); len(errs) > 0 {
		return "", who, fmt.Errorf("user JWT invalid: %w", errs[0])
	}
	// Encode stamps uc.IssuedAt anew; the record takes the check time now.
	userJWT, err := uc.Encode(s.issuer)
	if err != nil {
		return "", who, err
	}
	if err := s.writePersonRecords(ctx, id, person, tok, login, anchor, now, uc.Expires, g.answerUntil); err != nil {
		return "", who, err
	}
	return userJWT, who, nil
}

// writePersonRecords writes the login's own record and the identity record when an attester is
// set (RT-6.42 step 3, ADR-032 point 4).
func (s *Service) writePersonRecords(ctx context.Context, id token.Identity, person, tok, login, anchor string, now time.Time,
	exp, answerUntil int64) error {
	at, _ := s.attestHooks()
	if at == nil {
		return nil
	}
	body, _ := json.Marshal(PersonRecord{V: 1, Name: person, Anchor: tok, IAT: now.Unix(), Exp: exp, AnswerUntil: answerUntil,
		AnswerGrace: answerGraceOf(answerUntil)})
	if err := at.Publish(ctx, consumers.PersonRecordSubject(s.cfg.Subjects.Presence, login), body); err != nil {
		return fmt.Errorf("the login's record: %w", err)
	}
	// A console login writes the identity record as an agent's login does
	// (RT-6.42 step 3, ADR-032 point 4), under the same guard. A console
	// token that says nothing about the approvers' group (no group set, no
	// group claim) keeps the flag of the newest token's record.
	guard, _ := s.anchorHook().(TokenGuard)
	var approver *bool
	if id.ApproverKnown {
		approver = &id.Approver
	}
	skipped, err := s.identityRecord(ctx, at, guard, id, approver, anchor, now.Unix(), exp)
	if err != nil {
		return fmt.Errorf("identity record: %w", err)
	}
	if skipped != "" {
		s.log.Info("auth callout", "event", "identity record kept", "sub", id.Subject, "reason", skipped)
	}
	s.keysRecordAtLogin(id.Subject, anchor)
	return nil
}

// otherThanOperator is the answer for a login personAllowed refused: a login outside the
// operators' group may still get the member's reader, when its connect request names the kind
// MemberReadKind, or else the send-only credential; every other refusal stands. Both are the
// member's own rights, so the kind the console's server names only chooses between them (ADR-035
// point 1); an older console names none and gets the send-only credential as before.
func (s *Service) otherThanOperator(ctx context.Context, req *jwt.AuthorizationRequestClaims, key string,
	id token.Identity, now time.Time, who []any, dir Persons, refused error) (string, []any, error) {
	if !errors.Is(refused, ErrNotOperator) {
		return "", who, refused
	}
	if req.ConnectOptions.Name == MemberReadKind {
		return s.authorizeMember(ctx, req, key, id, now, who, dir)
	}
	return s.authorizeSender(ctx, req, id, now, who, dir)
}

// authorizeSender is the credential of a login that is not an operator: a member of the bus
// (CB_AUTH_MEMBER_GROUP) with a right to publish trust objects (the homes of its own agents, from
// a fresh login, ADR-024 amendment of 2026-12-13, decided by dembaca, ask n1:ai-agent-bus-dev:17824;
// narrowed on 2026-12-15 to the person's own key: the first one, another device, a lost one). It
// is how a person outside the operators' group pins their own key at their agents' hosts. It may **publish those subjects and nothing else**: no
// subscription at all (so no reply inbox either, a core publish and no JetStream ack), no
// consumer, no person record, no answer, remark or confirmation subject. It lasts at most to the
// end of the login window and SendCredentialLife (a minute), the console's connection for one signature's sends. Whoever has no such right stays refused as before (ErrNotOperator), so
// nothing changes for anyone else. The checks before it are the operator path's.
func (s *Service) authorizeSender(ctx context.Context, req *jwt.AuthorizationRequestClaims, id token.Identity,
	now time.Time, who []any, dir Persons) (string, []any, error) {
	// the person's bucket first, for every attempt that reaches here, a refused one too: the token is
	// verified, so this is no credential guess and must not weigh on the console gateway's one address
	// (FailureWeight), where it would lock every operator's connect out; it weighs on the person. A flood
	// reaches neither the directory nor the brake's log
	if ok, logIt := s.senders.admit(id.Subject, now); !ok {
		if logIt {
			s.log.Info("auth callout", "event", "refused", "reason", "send-only credentials per person", "sub", id.Subject)
		}
		return "", append(who, "limit", "send-only per person"), ErrTooManySends
	}
	if !token.InGroup(id.Groups, s.cfg.MemberGroup) || !s.trustOn() {
		return "", who, errNoSendRight
	}
	// the right before anything is written (enrolPerson writes the directory entry)
	ctx, noRecord := directory.WithNoRecord(ctx) // for the second read (RT-6.50 step 8)
	tr, exp, err := s.trustRightOf(ctx, dir, id, now, now.Add(Lifetime).Unix(), true)
	if err != nil {
		return "", who, chargedToPerson{err}
	}
	if len(tr.owned) == 0 {
		return "", who, errNoSendRight
	}
	anchor, tok, err := s.enrolPerson(ctx, dir, id)
	if err != nil {
		// the brake, the member group, a held name, an unbound anchor: all after the verified token and the
		// person's bucket, so the person's to bear and never the console gateway's address's
		return "", append(who, "anchor", anchor), chargedToPerson{err}
	}
	// the homes read again before the credential is encoded (RT-6.50 step 8)
	if tr.owned, err = trustAgain(ctx, dir, id, tr.owned, noRecord.Homes()); err != nil {
		return "", append(who, "anchor", anchor), chargedToPerson{err}
	}
	if len(tr.owned) == 0 {
		return "", append(who, "anchor", anchor), errNoSendRight
	}
	who = append(who, "path", "person-send", "anchor", anchor, "trust_owned", tr.owned)
	exp = min(exp, now.Add(SendCredentialLife).Unix())
	uc := jwt.NewUserClaims(req.UserNkey)
	uc.Name = s.cfg.Console.PersonPrefix + tok
	uc.Audience = s.cfg.Account
	uc.IssuedAt = now.Unix()
	uc.Expires = exp
	uc.Permissions = senderPermissions(tr, tok)
	uc.Limits.Subs = 1 // the server takes no lower value; Sub.Deny below refuses every subscription
	uc.Limits.Payload = MaxPersonPayload
	uc.AllowedConnectionTypes.Add(jwt.ConnectionTypeStandard)
	uc.Tags.Add("person-send")
	vr := jwt.CreateValidationResults()
	uc.Validate(vr)
	if errs := vr.Errors(); len(errs) > 0 {
		return "", who, chargedToPerson{fmt.Errorf("user JWT invalid: %w", errs[0])}
	}
	userJWT, err := uc.Encode(s.issuer)
	if err != nil {
		return "", who, chargedToPerson{err} // only the service causes it, no guess of the source's
	}
	return userJWT, who, nil
}

// chargedToPerson marks a refusal of the send-only path that comes after the verified token and the
// person's bucket: the error keeps its text and its identity (errors.Is, errors.As see through it), and
// ownFault knows it, so the refusal weighs on the person's bucket and never on the source's (the console
// gateway's one address, where ten requests a refusal would lock every operator's connect out).
type chargedToPerson struct{ error }

func (c chargedToPerson) Unwrap() error { return c.error }

func (chargedToPerson) Is(target error) bool { return target == errSenderRefused }

var errSenderRefused = errors.New("charged to the person, not the source")

// errNoSendRight is what a verified login without the send-only right is refused with: ErrNotOperator
// as before (the log says so).
var errNoSendRight error = chargedToPerson{ErrNotOperator}

// MemberReadKind is the kind a console login names (the connect option `name`, set by the
// console's server) to get the member's reader instead of the send-only credential (ADR-035
// point 1).
const MemberReadKind = "person-read"

// PersonSphere reads a member's sphere (directory.Persons.Sphere, ADR-035 point 2). A Persons that
// offers no such method gives no member a reader.
type PersonSphere interface {
	Sphere(ctx context.Context, sub string) (directory.Sphere, error)
}

// MemberConsumers makes a member's presence and notices consumers (consumers.Manager.EnsureMember,
// ADR-035 point 3). A Consumers that offers no such method gives no member a reader.
type MemberConsumers interface {
	EnsureMember(ctx context.Context, person string, id consumers.Identity, login string, sp consumers.MemberSphere, maxLogins int) error
}

// authorizeMember is the member's reader (ADR-035): a member of the bus (CB_AUTH_MEMBER_GROUP) who
// is no operator reads, through consumers the login service makes for this login, their own
// sphere: the homes they own or belong to, their own agents and the agents of those homes, the ask
// cards and goal records of those homes, and their own prompts, signed settings and theft notices; never STATS. It publishes only the "Seen" on its own
// theft notices (notice.confirm.<anchor>.<login>) and, since 0.131.0 (#1341), an answer
// (<bus>.ans.<home>.<anchor>) in each home where it may answer, and the two role wishes for each own
// agent in a home the member owns (RT-6.70 step 2) (memberPermissions): no remark or trust subject. 15 minutes, as an operator's credential, and the login's own record as an
// operator's (AnswerUntil the credential's end with an answer right, else 0). key is
// the login's public key as hostKey verified it. Every refusal after the verified token is the
// person's to bear, never the console gateway's address's (chargedToPerson): a bucket of the
// person's own (s.readers, ErrTooManyReads) counts every attempt first, as on the send-only path,
// so one member cannot spend the gateway's bucket on the directory and JetStream work of an issue.
func (s *Service) authorizeMember(ctx context.Context, req *jwt.AuthorizationRequestClaims, key string,
	id token.Identity, now time.Time, who []any, dir Persons) (string, []any, error) {
	who = append(who, "kind", MemberReadKind)
	if ok, logIt := s.readers.admit(id.Subject, now); !ok {
		if logIt {
			s.log.Info("auth callout", "event", "refused", "reason", "member's readers per person", "sub", id.Subject)
		}
		return "", append(who, "limit", "member's readers per person"), chargedToPerson{ErrTooManyReads}
	}
	if !token.InGroup(id.Groups, s.cfg.MemberGroup) {
		return "", who, chargedToPerson{ErrNotMember}
	}
	sd, ok := dir.(PersonSphere)
	mc, mok := s.consumerHook().(MemberConsumers)
	if !ok || !mok {
		return "", who, chargedToPerson{ErrPersonPath}
	}
	anchor, tok, err := s.enrolPerson(ctx, dir, id)
	if err != nil {
		return "", append(who, "anchor", anchor), chargedToPerson{err}
	}
	person, login := s.cfg.Console.PersonPrefix+tok, loginOf(key)
	sp, ans, err := memberScope(ctx, memberDir{sd, dir}, whoOf(id), now)
	if err != nil {
		return "", who, chargedToPerson{err}
	}
	wish, err := s.wishRightOf(ctx, dir, id.Subject) // the role wish (RT-6.70 step 2), as an operator's
	if err != nil {
		return "", who, chargedToPerson{err}
	}
	s.noteClaim(login, id, ans.exp) // the member refresh's claim (RT-6.61)
	who = append(who, "path", "person-member", "person", person, "login", login, "homes", sp.Homes,
		"agents", len(sp.Agents), "ended", len(sp.Ended), "cut", sp.Cut, "answer_homes", ans.homes, "answer_until", ans.until,
		"wish_agents", len(wish.targets))
	uc := jwt.NewUserClaims(req.UserNkey)
	uc.Name = person
	uc.Audience = s.cfg.Account
	uc.IssuedAt = now.Unix()
	uc.Expires = ans.exp
	uc.Permissions = memberPermissions(s.cfg.Subjects.Prefix, tok, login, ans, wish, s.cfg.Subjects.Req)
	uc.Limits.Subs = maxPersonSubs
	uc.Limits.Payload = MaxPersonPayload
	uc.AllowedConnectionTypes.Add(jwt.ConnectionTypeStandard)
	uc.Tags.Add("person-member")
	pl := personLogin{person, login, tok, consumers.Identity{Anchor: anchor, Sub: id.Subject}}
	if err := s.memberConsumers(ctx, mc, uc, person, pl.id, login, sp); err != nil {
		return "", who, chargedToPerson{err}
	}
	// the sphere read again before the credential is encoded (RT-6.50 step 8)
	if ans, err = s.memberAtIssue(ctx, uc, memberDir{sd, dir}, whoOf(id), now, pl, sp, ans, wish); err != nil {
		return "", who, chargedToPerson{err}
	}
	vr := jwt.CreateValidationResults()
	uc.Validate(vr)
	if errs := vr.Errors(); len(errs) > 0 {
		return "", who, chargedToPerson{fmt.Errorf("user JWT invalid: %w", errs[0])}
	}
	userJWT, err := uc.Encode(s.issuer)
	if err != nil {
		return "", who, chargedToPerson{err}
	}
	if err := s.writePersonRecords(ctx, id, person, tok, login, anchor, now, uc.Expires, ans.until); err != nil {
		return "", who, chargedToPerson{err}
	}
	return userJWT, who, nil
}

// memberConsumers makes the member's consumers (ADR-035 point 3): presence and notices, and those a
// login can go on without as an operator's (optionalConsumers), goal records and ask cards from the
// sphere's homes, the homes the person owns or belongs to. stats is always denied.
func (s *Service) memberConsumers(ctx context.Context, mc MemberConsumers, uc *jwt.UserClaims, person string,
	id consumers.Identity, login string, sp directory.Sphere) error {
	if err := mc.EnsureMember(ctx, person, id, login, memberSphere(sp, id.Anchor), s.cfg.Console.MaxLogins); err != nil {
		return fmt.Errorf("consumers could not be made: %w", err)
	}
	uc.Permissions.Sub.Deny.Add(consumers.PersonDeliver(login, "stats"))
	return optionalConsumers(ctx, s.consumerHook(), uc, person, id, login, sp.Homes, sp.Homes)
}

// memberSphere is a directory sphere as the consumers read it: the running agents and the ended
// ones (#1547) apart. Anchor is the member's own anchor: their reader takes the machine records
// of their own agents alone (#1623).
func memberSphere(sp directory.Sphere, anchor string) consumers.MemberSphere {
	return consumers.MemberSphere{Homes: sp.Homes, Agents: memberAgents(sp.Agents), Ended: memberAgents(sp.Ended), Anchor: anchor}
}

// memberAgents is a list of a sphere's agents as the consumers read it.
func memberAgents(list []directory.SphereAgent) []consumers.MemberAgent {
	agents := make([]consumers.MemberAgent, 0, len(list))
	for _, a := range list {
		agents = append(agents, consumers.MemberAgent{Name: a.Name, Owner: a.Owner})
	}
	return agents
}

// senderPermissions: publish exactly the person's own trust subjects, subscribe to nothing.
func senderPermissions(tr trustRight, tok string) jwt.Permissions {
	var p jwt.Permissions
	for _, h := range tr.owned {
		p.Pub.Allow.Add(TrustSubject(tr.prefix, h, tok))
	}
	p.Sub.Deny.Add(">")
	return p
}
