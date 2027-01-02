// Package app wires the auth callout from the environment: the token check
// against Keycloak, the Mattermost directory, the keys from files and the
// connection to NATS.
package app

import (
	"cmp"
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/admin"
	"github.com/dembaca/choirbus/services/auth/internal/callout"
	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/envname"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
	"github.com/dembaca/choirbus/services/auth/internal/homes"
	"github.com/dembaca/choirbus/services/auth/internal/jsready"
	"github.com/dembaca/choirbus/services/auth/internal/metrics"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
	"github.com/dembaca/choirbus/services/auth/internal/passkeys"
	"github.com/dembaca/choirbus/services/auth/internal/realm"
	"github.com/dembaca/choirbus/services/auth/internal/theft"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// ErrConfig marks a configuration the service refuses to start with.
var ErrConfig = errors.New("configuration")

// bucketRE: what NATS allows as a key-value bucket's name.
var bucketRE = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

// Settings is the callout's configuration from the environment. Secrets are
// file paths, never values.
type Settings struct {
	NATSURL        string
	NATSSeedFile   string // the service's own NATS user (an auth_user)
	IssuerSeedFile string // the account key that signs responses and user JWTs
	XKeySeedFile   string // decrypts requests; required unless PlainRequests
	PlainRequests  bool   // CB_AUTH_PLAIN_REQUESTS=allow: the server sends requests unencrypted
	NATSCAFile     string // CA for the server's TLS certificate; empty: the system's
	NATSTLSName    string // checked against the server's certificate and sent as SNI, for NATSURL and JSURL; empty: each URL's host
	NATSCertFile   string // client certificate, with NATSKeyFile, if the server asks for one
	NATSKeyFile    string
	BrakeFile      string
	// Consumer management, required: the user nkey seed of the service's
	// user in the tenant account, with JetStream API rights, and the server
	// it connects to (default NATSURL). Credentials carry the deliver
	// subjects; without consumer management nobody reconciles or brakes them.
	JSSeedFile string
	JSURL      string
	// JSReplicas is CB_AUTH_JS_REPLICAS (RT-6.45): 0 unset, else 1, 3 or 5.
	JSReplicas int
	Callout    callout.Config
	Token      token.Config
	// DirectoryBucket is the channel directory's key-value bucket (ADR-016),
	// in the tenant account; empty: directory.DefaultBucket.
	DirectoryBucket string
	// DirectoryImported: the directory is set up
	// (CB_AUTH_DIRECTORY_IMPORTED=true). It then must hold its mark: a missing
	// bucket or mark refuses every login (ADR-032 point 3 keeps the mark as the
	// guard against a lost bucket).
	DirectoryImported bool
	// AdminListenAddr is where the directory's admin API listens
	// (CB_AUTH_ADMIN_LISTEN_ADDR); empty: no admin API. Without a certificate
	// it must be a loopback address.
	AdminListenAddr string
	// ConsoleRelying is the relying party id and origin of a first passkey (CB_AUTH_CONSOLE_RP_ID,
	// CB_AUTH_CONSOLE_ORIGIN); zero: registering a key is off.
	ConsoleRelying   passkeys.Relying
	AdminTLSCertFile string
	AdminTLSKeyFile  string
	// DirectoryAdminGroup is the token group that makes a directory admin
	// (CB_AUTH_DIRECTORY_ADMIN_GROUP); required with AdminListenAddr.
	DirectoryAdminGroup string
	// MemberGroup is the Keycloak group whose members may use the bus at all
	// (CB_AUTH_MEMBER_GROUP, as the group mapper writes it, with or without the leading
	// "/"); required: the agents' callout, the person's and the admin API's person rule
	// refuse a token without it.
	MemberGroup string
	// A person's own homes (ADR-023): CB_AUTH_HOMES_PER_PERSON (default 3, 0:
	// off), CB_AUTH_HOMES_RETIRED_TERM (default 48h since 0.131.0, #1264; 720h before) and CB_AUTH_HOMES_BRIDGES.
	HomesPerPerson   int
	HomesRetiredTerm time.Duration
	HomesBridges     []string
	// The realm's read right (ADR-023 point 5): CB_AUTH_REALM_CLIENT_ID and
	// CB_AUTH_REALM_SECRET_FILE, both or neither; neither: no orphan check.
	RealmClientID   string
	RealmSecretFile string
	// HomeGroups are the groups a home's owner may name (ADR-043 point 3, RT-6.61), read at the
	// start from CB_AUTH_HOME_GROUPS_FILE and CB_AUTH_HOME_GROUP_PARENT; nil: none.
	HomeGroups *homegroups.Allowed
	// Metrics is the metrics page's registry (CB_AUTH_METRICS_LISTEN_ADDR, read by
	// config and set by authd, ADR-044); nil: no page, and no probe of Keycloak.
	Metrics *metrics.Registry
}

// loadDurations reads the request timeout and the token leeway. The timeout stays at
// most callout.MaxRequestTimeout (#1006): nats-server sends a client its first PING
// 2 s after its CONNECT, also while the callout still decides.
func loadDurations(get func(string) string, s *Settings) error {
	for k, dst := range map[string]*time.Duration{
		"CB_AUTH_REQUEST_TIMEOUT": &s.Callout.Timeout, "CB_AUTH_TOKEN_LEEWAY": &s.Token.Leeway,
	} {
		if v := get(k); v != "" {
			d, err := time.ParseDuration(v)
			if err != nil {
				return fmt.Errorf("%w: %s: %v", ErrConfig, k, err)
			}
			*dst = d
		}
	}
	if s.Callout.Timeout > callout.MaxRequestTimeout {
		return fmt.Errorf("%w: CB_AUTH_REQUEST_TIMEOUT %s: at most %s, since nats-server sends a client its first PING 2 s after its CONNECT, also during the login, and a Go client reads it as a failed connect (#1006)",
			ErrConfig, s.Callout.Timeout, callout.MaxRequestTimeout)
	}
	return nil
}

// LoadSettings reads the callout's settings by their CB_AUTH_ names; an old
// AUTH_ name set without its new name refuses (envname, docs/env-names.md).
// It reports false when CB_AUTH_NATS_URL is not set: the service then runs
// without the callout.
// Two names of one setting with different values refuse, with or without it.
func LoadSettings(env *envname.Env) (Settings, bool, error) {
	if err := env.Check(envname.Service()...); err != nil {
		return Settings{}, true, fmt.Errorf("%w: %v", ErrConfig, err)
	}
	// Check above refused every disagreement, so Value reads each name right.
	get := func(k string) string { return strings.TrimSpace(env.Value(k)) }
	s := Settings{NATSURL: get("CB_AUTH_NATS_URL")}
	if s.NATSURL == "" {
		return Settings{}, false, nil
	}
	if err := refuseGone(get); err != nil {
		return Settings{}, true, err
	}
	s.NATSSeedFile = get("CB_AUTH_NATS_SEED_FILE")
	s.IssuerSeedFile = get("CB_AUTH_ISSUER_SEED_FILE")
	s.XKeySeedFile = get("CB_AUTH_XKEY_SEED_FILE")
	s.NATSCAFile = get("CB_AUTH_NATS_CA_FILE")
	s.NATSTLSName = get("CB_AUTH_NATS_TLS_NAME")
	s.NATSCertFile = get("CB_AUTH_NATS_CERT_FILE")
	s.NATSKeyFile = get("CB_AUTH_NATS_KEY_FILE")
	switch v := get("CB_AUTH_PLAIN_REQUESTS"); v {
	case "":
	case "allow":
		s.PlainRequests = true
	default:
		return Settings{}, true, fmt.Errorf("%w: CB_AUTH_PLAIN_REQUESTS: only \"allow\", got %q", ErrConfig, v)
	}
	if (s.XKeySeedFile == "") == !s.PlainRequests {
		return Settings{}, true, fmt.Errorf("%w: CB_AUTH_XKEY_SEED_FILE must be set (or, to accept unencrypted requests, CB_AUTH_PLAIN_REQUESTS=allow instead)", ErrConfig)
	}
	if err := natsURLSecure(s.NATSURL); err != nil {
		return Settings{}, true, fmt.Errorf("%w: CB_AUTH_NATS_URL: %v", ErrConfig, err)
	}
	if (s.NATSCertFile == "") != (s.NATSKeyFile == "") {
		return Settings{}, true, fmt.Errorf("%w: CB_AUTH_NATS_CERT_FILE and CB_AUTH_NATS_KEY_FILE go together", ErrConfig)
	}
	s.BrakeFile = get("CB_AUTH_BRAKE_FILE")
	if err := loadJetStream(&s, get); err != nil {
		return Settings{}, true, err
	}
	s.Callout = callout.Config{
		Account:    get("CB_AUTH_ACCOUNT"),
		Lobby:      get("CB_AUTH_LOBBY"),
		NamePrefix: get("CB_AUTH_NAME_PREFIX"),
		Subjects: callout.Subjects{
			Prefix:   get("CB_AUTH_SUBJECT_PREFIX"),
			Presence: get("CB_AUTH_PRESENCE_PREFIX"),
			Stats:    get("CB_AUTH_STATS_PREFIX"),
			Goals:    get("CB_AUTH_GOALS_PREFIX"),
			AskCards: get("CB_AUTH_ASKCARDS_PREFIX"),
			Trust:    get("CB_AUTH_TRUST_PREFIX"),
			Prompts:  get("CB_AUTH_PROMPTS_PREFIX"),
			Req:      get("CB_AUTH_REQ_PREFIX"),
		},
		// The central bridge's key: it logs in through the callout (#318).
		Bridge: callout.Bridge{Nkey: get("CB_AUTH_BRIDGE_NKEY")},
	}
	s.Token = token.Config{
		Issuer:        get("CB_AUTH_KEYCLOAK_ISSUER"),
		JWKSURL:       get("CB_AUTH_KEYCLOAK_JWKS_URL"),
		ClientID:      get("CB_AUTH_KEYCLOAK_CLIENT_ID"),
		Audience:      get("CB_AUTH_KEYCLOAK_AUDIENCE"),
		ApproverGroup: get("CB_AUTH_APPROVER_GROUP"),
		ApproverClaim: get("CB_AUTH_APPROVER_CLAIM"),
		// The LDAP proof of a Mattermost account (RT-6.42 step 3): the claim
		// that carries the LDAP entry's id, ldap_id by default.
		LDAPIDClaim: get("CB_AUTH_LDAP_ID_CLAIM"),
	}
	s.DirectoryBucket = get("CB_AUTH_DIRECTORY_BUCKET")
	switch v := get("CB_AUTH_DIRECTORY_IMPORTED"); v {
	case "", "false":
	case "true":
		s.DirectoryImported = true
	default:
		return Settings{}, true, fmt.Errorf("%w: CB_AUTH_DIRECTORY_IMPORTED: true or false, got %q", ErrConfig, v)
	}
	s.AdminListenAddr = get("CB_AUTH_ADMIN_LISTEN_ADDR")
	s.AdminTLSCertFile = get("CB_AUTH_ADMIN_TLS_CERT_FILE")
	s.AdminTLSKeyFile = get("CB_AUTH_ADMIN_TLS_KEY_FILE")
	s.DirectoryAdminGroup = get("CB_AUTH_DIRECTORY_ADMIN_GROUP")
	s.MemberGroup = get("CB_AUTH_MEMBER_GROUP")
	s.Callout.MemberGroup = s.MemberGroup
	// The admin API's settings, and the callout's limit per source (#652).
	if err := cmp.Or(memberSettings(s), adminSettings(s), calloutLimit(get, &s.Callout.Limit), calloutSameNetworks(get, &s.Callout), homesSettings(get, &s), realmSettings(get, &s)); err != nil {
		return Settings{}, true, err
	}
	if s.DirectoryBucket != "" && !bucketRE.MatchString(s.DirectoryBucket) {
		return Settings{}, true, fmt.Errorf("%w: CB_AUTH_DIRECTORY_BUCKET: letters, digits, - and _ only, got %q", ErrConfig, s.DirectoryBucket)
	}

	for k, v := range map[string]string{
		"CB_AUTH_NATS_SEED_FILE": s.NATSSeedFile, "CB_AUTH_ISSUER_SEED_FILE": s.IssuerSeedFile,
		"CB_AUTH_ACCOUNT": s.Callout.Account, "CB_AUTH_KEYCLOAK_ISSUER": s.Token.Issuer,
		"CB_AUTH_KEYCLOAK_JWKS_URL": s.Token.JWKSURL, "CB_AUTH_KEYCLOAK_CLIENT_ID": s.Token.ClientID,
	} {
		if v == "" {
			return Settings{}, true, fmt.Errorf("%w: %s must be set with CB_AUTH_NATS_URL", ErrConfig, k)
		}
	}
	if err := loadDurations(get, &s); err != nil {
		return Settings{}, true, err
	}
	// The operator console's path (RT-6.43): a person's credential for a
	// token of the console's own client, never of the bus's.
	s.Callout.Console = callout.Console{ClientID: get("CB_AUTH_CONSOLE_CLIENT_ID"),
		OperatorGroup: get("CB_AUTH_OPERATOR_GROUP"), PersonPrefix: get("CB_AUTH_PERSON_PREFIX")}
	if v := get("CB_AUTH_PERSON_MAX_LOGINS"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || n < 1 || n > 64 {
			return Settings{}, true, fmt.Errorf("%w: CB_AUTH_PERSON_MAX_LOGINS: a number from 1 to 64, got %q", ErrConfig, v)
		}
		s.Callout.Console.MaxLogins = n
	}
	if v := get("CB_AUTH_CONSOLE_METRICS"); v != "" {
		on, err := strconv.ParseBool(v)
		if err != nil {
			return Settings{}, true, fmt.Errorf("%w: CB_AUTH_CONSOLE_METRICS %q is neither true nor false", ErrConfig, v)
		}
		s.Callout.Console.Metrics = on
	}
	if err := cmp.Or(checkConsole(get, &s), homeGroupsSettings(get, &s)); err != nil {
		return Settings{}, true, err
	}
	s.Callout = s.Callout.WithDefaults()
	return s, true, nil
}

// checkConsole holds the console's client apart from the bus's and reads its relying party.
func checkConsole(get func(string) string, s *Settings) error {
	if c := s.Callout.Console.ClientID; c != "" && (c == s.Token.ClientID || c == s.Token.Audience) {
		return fmt.Errorf("%w: CB_AUTH_CONSOLE_CLIENT_ID must differ from the bus's client and audience", ErrConfig)
	}
	return consoleRelying(get, s)
}

// consoleRelying reads the relying party id and origin a person's first passkey is made for
// (RT-6.55 step 4): both or neither, and what a browser makes of them. Neither: the route that
// registers a key answers 503.
func consoleRelying(get func(string) string, s *Settings) error {
	rp, origin := get("CB_AUTH_CONSOLE_RP_ID"), get("CB_AUTH_CONSOLE_ORIGIN")
	if rp == "" && origin == "" {
		return nil
	}
	r := passkeys.Relying{RPID: rp, Origin: origin}
	if rp == "" || origin == "" {
		return fmt.Errorf("%w: CB_AUTH_CONSOLE_RP_ID and CB_AUTH_CONSOLE_ORIGIN: set both or neither", ErrConfig)
	}
	if err := passkeys.CheckRelying(r); err != nil {
		return fmt.Errorf("%w: CB_AUTH_CONSOLE_RP_ID and CB_AUTH_CONSOLE_ORIGIN: %v", ErrConfig, err)
	}
	s.ConsoleRelying = r
	return nil
}

// calloutLimit reads the auth callout's limit per source (#652):
// CB_AUTH_CALLOUT_RATE (requests per second and source, 0 turns it off),
// CB_AUTH_CALLOUT_BURST and CB_AUTH_CALLOUT_GATEWAYS (IPs and CIDRs that carry
// many clients). A bad value refuses the start.
func calloutLimit(get func(string) string, l *callout.Limit) error {
	if v := get("CB_AUTH_CALLOUT_RATE"); v != "" {
		r, err := strconv.ParseFloat(v, 64)
		if err != nil || r < 0 || r > 1000 {
			return fmt.Errorf("%w: CB_AUTH_CALLOUT_RATE: a number from 0 (off) to 1000, got %q", ErrConfig, v)
		}
		l.Rate, l.Off = r, r == 0
	}
	if v := get("CB_AUTH_CALLOUT_BURST"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || n < 1 || n > 10000 {
			return fmt.Errorf("%w: CB_AUTH_CALLOUT_BURST: a number from 1 to 10000, got %q", ErrConfig, v)
		}
		l.Burst = n
	}
	gw, err := callout.ParseGateways(get("CB_AUTH_CALLOUT_GATEWAYS"))
	if err != nil {
		return fmt.Errorf("%w: CB_AUTH_CALLOUT_GATEWAYS: %v", ErrConfig, err)
	}
	l.Gateways = gw
	return nil
}

// calloutSameNetworks reads CB_AUTH_CALLOUT_SAME_NETWORKS: prefix groups the watch
// against a stolen token counts as one network each (ADR-033 point 7, amended
// 2026-12-19), checked against the gateways read before. A bad value refuses the start.
func calloutSameNetworks(get func(string) string, c *callout.Config) error {
	gs, err := callout.ParseSameNetworks(get("CB_AUTH_CALLOUT_SAME_NETWORKS"), c.Limit.Gateways)
	if err != nil {
		return fmt.Errorf("%w: CB_AUTH_CALLOUT_SAME_NETWORKS: %v", ErrConfig, err)
	}
	c.SameNetworks = gs
	return nil
}

// withPerson lets the admin API take the console's token. Person is set only
// for a verifier that exists: a nil *token.Verifier in the interface is not nil.
func withPerson(c *admin.Config, pv *token.Verifier, client string, enrol func(context.Context, token.Identity) error) {
	if pv != nil {
		c.Person, c.PersonClient = pv, client
		c.Enrol = enrol // a member's first console route enrols them (RT-6.50 step 1)
	}
}

// trustHomesOver is the admin API's read of the homes a person's credential names for the trust
// right (`trust_homes` of `GET /v1/my-agents`): the callout's own rule over p, the directory the
// person's credential is made from (SetPersons).
func trustHomesOver(p directory.Persons) func(context.Context, directory.Who) ([]string, error) {
	return func(ctx context.Context, who directory.Who) ([]string, error) {
		homes, _, err := callout.TrustHomes(ctx, p, who)
		return homes, err
	}
}

// realmSettings reads the realm's read right: both names or neither.
func realmSettings(get func(string) string, s *Settings) error {
	s.RealmClientID, s.RealmSecretFile = get("CB_AUTH_REALM_CLIENT_ID"), get("CB_AUTH_REALM_SECRET_FILE")
	if (s.RealmClientID == "") != (s.RealmSecretFile == "") {
		return fmt.Errorf("%w: CB_AUTH_REALM_CLIENT_ID and CB_AUTH_REALM_SECRET_FILE: set both or neither", ErrConfig)
	}
	return nil
}

// withRealm sets the orphan check when a client is configured; c is a
// *realm.Client only if it exists (no typed nil in the interface).
func withRealm(c *admin.Config, rc *realm.Client) {
	if rc != nil {
		c.Realm = rc
	}
}

// newAdmin builds the admin handler, with the orphan check when the realm client rc is set, on the
// login service's own emergency brake (RT-6.39 step 4): the one the callout asks, never a second
// reading of the file. A nil brake is an error here, since a typed nil in admin.Brake would hold nobody.
func newAdmin(acfg admin.Config, rc *realm.Client, brake *callout.Brake, v admin.Verifier, dir *directory.Store) (http.Handler, error) {
	if brake == nil {
		return nil, errors.New("admin: the emergency brake is required")
	}
	withRealm(&acfg, rc)
	acfg.Brake = brake
	return admin.New(acfg, v, dir)
}

// newRealm builds the realm client when the read right is configured.
func newRealm(s Settings) (*realm.Client, error) {
	if s.RealmClientID == "" {
		return nil, nil
	}
	sec, err := secret(s.RealmSecretFile, "CB_AUTH_REALM_SECRET_FILE")
	if err != nil {
		return nil, err
	}
	rc, err := realm.New(realm.Config{Issuer: s.Token.Issuer, ClientID: s.RealmClientID, Secret: sec})
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrConfig, err)
	}
	return rc, nil
}

// homesSettings reads the settings of a person's own homes (ADR-023); a bad
// value refuses the start and names its variable.
func homesSettings(get func(string) string, s *Settings) error {
	s.HomesPerPerson, s.HomesRetiredTerm = 3, 48*time.Hour
	if v := get("CB_AUTH_HOMES_PER_PERSON"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || n < 0 {
			return fmt.Errorf("%w: CB_AUTH_HOMES_PER_PERSON: a whole number from 0 (off), got %q", ErrConfig, v)
		}
		s.HomesPerPerson = n
	}
	if v := get("CB_AUTH_HOMES_RETIRED_TERM"); v != "" {
		d, err := time.ParseDuration(v)
		if err != nil || d < 0 {
			return fmt.Errorf("%w: CB_AUTH_HOMES_RETIRED_TERM: a duration from 0, such as 48h, got %q", ErrConfig, v)
		}
		s.HomesRetiredTerm = d
	}
	if v := get("CB_AUTH_HOMES_BRIDGES"); v != "" {
		for _, f := range strings.Split(v, ",") {
			if f = strings.TrimSpace(f); f != "mattermost" || slices.Contains(s.HomesBridges, f) {
				return fmt.Errorf("%w: CB_AUTH_HOMES_BRIDGES: only mattermost, once, got %q", ErrConfig, v)
			}
			s.HomesBridges = append(s.HomesBridges, f)
		}
	}
	return nil
}

// loadJetStream reads the login service's own JetStream user and server and the replica count of its
// streams (CB_AUTH_JS_REPLICAS, RT-6.45): unset 0, else 1, 3 or 5, anything else refuses the start.
func loadJetStream(s *Settings, get func(string) string) error {
	s.JSSeedFile = get("CB_AUTH_JS_SEED_FILE")
	s.JSURL = get("CB_AUTH_JS_URL")
	if s.JSSeedFile == "" {
		return fmt.Errorf("%w: CB_AUTH_JS_SEED_FILE must be set with CB_AUTH_NATS_URL: without consumer management credentials would carry deliver subjects nobody reconciles or brakes", ErrConfig)
	}
	if s.JSURL == "" {
		s.JSURL = s.NATSURL
	}
	if v := get("CB_AUTH_JS_REPLICAS"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || !consumers.ValidReplicas(n) {
			return fmt.Errorf("%w: CB_AUTH_JS_REPLICAS: only 1, 3 or 5, got %q", ErrConfig, v)
		}
		s.JSReplicas = n
	}
	return checkJSURLAndTLSName(*s)
}

// startTimeout is how long the start's JetStream work may take: 30 s, and with
// CB_AUTH_JS_REPLICAS above 1 also the wait for a cluster that is still starting
// (jsready.Budget, RT-6.45); unset or 1 (a setting that waits for nothing, so a
// missing right shows after 30 s), a cluster not ready within 30 s fails the start.
func startTimeout(replicas int) time.Duration {
	if replicas > 1 {
		return 30*time.Second + jsready.Budget
	}
	return 30 * time.Second
}

// startContext is the start's context: its time limit (startTimeout) and, with the replica count
// above 1, one JetStream wait budget for every wait of the start (RT-6.45), not one per request.
func startContext(ctx context.Context, replicas int) (context.Context, context.CancelFunc) {
	c, cancel := context.WithTimeout(ctx, startTimeout(replicas))
	if replicas < 2 {
		return c, cancel
	}
	c, stop := jsready.WithBudget(c)
	return c, func() { stop(); cancel() }
}

// openDirectory opens the directory and the realm's read right, the orphan check's and the home
// groups' (ADR-023, ADR-043), and gives the directory the home groups.
func openDirectory(ctx context.Context, js jetstream.JetStream, s Settings, log *slog.Logger) (*directory.Store, *realm.Client, error) {
	dir, err := directory.OpenReplicas(ctx, js, s.DirectoryBucket, s.DirectoryImported, s.JSReplicas, log)
	if err != nil {
		return nil, nil, err
	}
	rc, err := newRealm(s)
	if err != nil {
		return nil, nil, err
	}
	dir.UseHomeGroups(s.HomeGroups, groupReader(ctx, s, rc, log))
	return dir, rc, nil
}

// homeGroupsSettings reads the operator's allowed home groups (ADR-043 point 3): a bad line of the
// list, a bad parent, or a group that is or holds one of the bus's own role groups refuses the
// start.
func homeGroupsSettings(get func(string) string, s *Settings) error {
	a, err := homegroups.Load(homegroups.Source{File: get("CB_AUTH_HOME_GROUPS_FILE"), Parent: get("CB_AUTH_HOME_GROUP_PARENT")})
	if err == nil {
		err = a.Reserved([]homegroups.Role{{Setting: "CB_AUTH_MEMBER_GROUP", Group: s.MemberGroup},
			{Setting: "CB_AUTH_DIRECTORY_ADMIN_GROUP", Group: s.DirectoryAdminGroup}, {Setting: "CB_AUTH_APPROVER_GROUP", Group: s.Token.ApproverGroup},
			{Setting: "CB_AUTH_OPERATOR_GROUP", Group: s.Callout.Console.OperatorGroup}})
	}
	if err != nil {
		return fmt.Errorf("%w: %v", ErrConfig, err)
	}
	s.HomeGroups = a
	return nil
}

// groupReader is the read of a home group's people for the directory (ADR-043 point 7): the realm
// client's, or nil without it. It says at the start what is missing: groups allowed without the
// realm client, or a member group that is no group of the realm (the reviewer's first build
// point). Neither stops the start: the groups grant at each credential all the same, only the
// bridge adds no group people (groups_unread).
func groupReader(ctx context.Context, s Settings, rc *realm.Client, log *slog.Logger) directory.GroupReader {
	if !s.HomeGroups.On() {
		return nil
	}
	if rc == nil {
		log.Warn("home groups are allowed, but the realm client is not set: the bridge adds no group members to a home's channel and the owner's view lists none",
			"setting", "CB_AUTH_REALM_CLIENT_ID", "groups", s.HomeGroups.Listed(), "parent", s.HomeGroups.Parent())
		return nil
	}
	exp := homegroups.NewExpander(rc, s.MemberGroup)
	checkMemberGroup(ctx, exp, log)
	return exp
}

// checkMemberGroup reads the member group once at the start and says clearly when it is no group
// of the realm.
func checkMemberGroup(ctx context.Context, exp *homegroups.Expander, log *slog.Logger) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	size, err := exp.CheckMemberGroup(ctx)
	switch {
	case err == nil:
		log.Info("home groups on", "member_group", exp.MemberGroup(), "member_group_size", size, "bound", homegroups.MaxMemberGroup)
	case errors.Is(err, homegroups.ErrNoGroup):
		log.Error("CB_AUTH_MEMBER_GROUP is no group of the realm: no home's group people reach the bridge (groups_unread) until it names a real group by its path; a role or a client role is no group",
			"setting", "CB_AUTH_MEMBER_GROUP", "read_as", exp.MemberGroup(), "reason", err.Error())
	default:
		log.Warn("the member group could not be read at the start: home group people stay unread until the realm answers",
			"setting", "CB_AUTH_MEMBER_GROUP", "read_as", exp.MemberGroup(), "reason", err.Error())
	}
}

// useDirectory gives the callout the directory's anchors and trust, and the allowed home groups
// (RT-6.61).
func useDirectory(svc *callout.Service, dir *directory.Store, a *homegroups.Allowed, log *slog.Logger) {
	svc.SetAnchors(directory.Anchors{Store: dir, Log: log})
	svc.SetHomeGroups(a)
	svc.SetTrust(directory.Trust{Store: dir})
}

// memberSettings checks the bus's member group (ADR-032 point 3): required.
func memberSettings(s Settings) error {
	if strings.Trim(s.MemberGroup, "/ ") == "" {
		return fmt.Errorf("%w: CB_AUTH_MEMBER_GROUP: required, the Keycloak group whose members may use the bus", ErrConfig)
	}
	return nil
}

// adminSettings checks the admin API's settings.
func adminSettings(s Settings) error {
	if (s.AdminTLSCertFile == "") != (s.AdminTLSKeyFile == "") {
		return fmt.Errorf("%w: CB_AUTH_ADMIN_TLS_CERT_FILE and CB_AUTH_ADMIN_TLS_KEY_FILE go together", ErrConfig)
	}
	if s.AdminListenAddr == "" {
		return nil
	}
	if s.DirectoryAdminGroup == "" {
		return fmt.Errorf("%w: CB_AUTH_DIRECTORY_ADMIN_GROUP must be set with CB_AUTH_ADMIN_LISTEN_ADDR", ErrConfig)
	}
	host, _, err := net.SplitHostPort(s.AdminListenAddr)
	if err != nil {
		return fmt.Errorf("%w: CB_AUTH_ADMIN_LISTEN_ADDR: host:port expected", ErrConfig)
	}
	if s.AdminTLSCertFile == "" {
		if ip := net.ParseIP(host); ip == nil || !ip.IsLoopback() {
			return fmt.Errorf("%w: CB_AUTH_ADMIN_LISTEN_ADDR: a loopback IP address (127.0.0.0/8, ::1; not a name) unless CB_AUTH_ADMIN_TLS_CERT_FILE and _KEY_FILE are set", ErrConfig)
		}
	}
	return nil
}

// serveAdmin listens on the admin address and serves the directory API until
// ctx ends. The listen error is returned at once; a later serve error goes to
// the returned channel.
func serveAdmin(ctx context.Context, s Settings, h http.Handler, log *slog.Logger) (<-chan error, error) {
	ln, err := net.Listen("tcp", s.AdminListenAddr)
	if err != nil {
		return nil, fmt.Errorf("admin API: %w", err)
	}
	srv := &http.Server{Handler: h, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second,
		WriteTimeout: 120 * time.Second}
	errc := make(chan error, 1)
	go func() {
		var err error
		if s.AdminTLSCertFile != "" {
			err = srv.ServeTLS(ln, s.AdminTLSCertFile, s.AdminTLSKeyFile)
		} else {
			err = srv.Serve(ln)
		}
		if !errors.Is(err, http.ErrServerClosed) {
			errc <- fmt.Errorf("admin API: %w", err)
		}
		close(errc)
	}()
	go func() {
		<-ctx.Done()
		sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = srv.Shutdown(sctx)
	}()
	log.Info("directory admin API serving", "addr", ln.Addr().String(), "tls", s.AdminTLSCertFile != "")
	return errc, nil
}

// WarnLobbyUnset says once, at the service's start, that no lobby is granted: with
// CB_AUTH_LOBBY unset a hello that asks for the lobby gets none, so a session without a
// Mattermost bot cannot read or post there and falls back to a bot (RT-6.22 step 7, #428).
// The setting stays the operator's; the warning only names it and its effect.
func WarnLobbyUnset(s Settings, log *slog.Logger) {
	if s.Callout.Lobby != "" || log == nil {
		return
	}
	log.Warn("CB_AUTH_LOBBY is unset: no session gets a lobby over NATS", "setting", "CB_AUTH_LOBBY")
}

// startStreams makes the core streams and starts the goal records (RT-6.46), the ask cards
// (#667), the trust objects' carrier (ADR-024) and the permission prompts (RT-6.43): without
// the GOALS, ASKCARDS, TRUST or PROMPTS stream's rights (a server not updated yet), or without
// room for it in the server's store or the account's limits (#1017), the service starts all
// the same, that stream's records off with one throttled line, and makes the stream once a
// reload grants the rights or the room; a core stream without room still stops the start; an
// existing one of them with unsafe settings found at the first try stops the start, one
// found later keeps them off. stop ends all starters and waits for them.
func startStreams(ctx, startCtx context.Context, mgr *consumers.Manager, log *slog.Logger) (stop func(), err error) {
	if err := mgr.EnsureCoreStreams(startCtx); err != nil {
		return nil, fmt.Errorf("streams: %w", err)
	}
	// The bridge's buckets and presence consumer (0.120.0), within a time of their own so a missing
	// right (no answer) does not use up the start's: never fails the start.
	bridgeCtx, bridgeCancel := context.WithTimeout(ctx, 20*time.Second)
	mgr.EnsureBridgeResources(bridgeCtx)
	bridgeCancel()
	runCtx, stopAll := context.WithCancel(ctx)
	starters := []func(context.Context) (<-chan struct{}, error){
		consumers.GoalsStarter{M: mgr, Log: log}.Start,
		consumers.AskCardsStarter{M: mgr, Log: log}.Start,
		consumers.TrustStarter{M: mgr, Log: log}.Start,
		consumers.KeysStarter{M: mgr, Log: log}.Start,
		consumers.PromptsStarter{M: mgr, Log: log}.Start,
	}
	var dones []<-chan struct{}
	stop = func() {
		stopAll()
		for _, d := range dones {
			<-d
		}
	}
	for _, start := range starters {
		done, err := start(runCtx)
		if err != nil {
			stop()
			return nil, fmt.Errorf("streams: %w", err)
		}
		dones = append(dones, done)
	}
	return stop, nil
}

// RunCallout starts the callout and serves until ctx ends. Errors before it
// serves wrap ErrConfig when the configuration is at fault.
func RunCallout(ctx context.Context, s Settings, log *slog.Logger) error {
	if s.JSSeedFile == "" {
		return fmt.Errorf("%w: CB_AUTH_JS_SEED_FILE must be set", ErrConfig)
	}
	issuer, err := seed(s.IssuerSeedFile, "CB_AUTH_ISSUER_SEED_FILE")
	if err != nil {
		return err
	}
	var xkey nkeys.KeyPair
	if s.XKeySeedFile != "" {
		if xkey, err = seed(s.XKeySeedFile, "CB_AUTH_XKEY_SEED_FILE"); err != nil {
			return err
		}
	}
	user, err := seed(s.NATSSeedFile, "CB_AUTH_NATS_SEED_FILE")
	if err != nil {
		return err
	}
	jsUser, err := seed(s.JSSeedFile, "CB_AUTH_JS_SEED_FILE")
	if err != nil {
		return err
	}
	startCtx, cancel := startContext(ctx, s.JSReplicas)
	defer cancel()
	tc := s.Token
	tc.KeyFetchError = func(err error) { log.Warn("JWKS fetch failed", "reason", err.Error()) }
	if s.Callout.Console.ClientID != "" {
		tc.OtherClients = []string{s.Callout.Console.ClientID}
	}
	v, err := token.New(ctx, tc)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrConfig, err)
	}
	pv, err := personVerifier(ctx, s, tc)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrConfig, err)
	}
	brake := callout.NewBrake(s.BrakeFile, func(n int, line string) {
		log.Warn("emergency brake: a line that is neither an anchor nor sub:<sub> holds nobody", "line_no", n, "line", line)
	})
	connect := func(url, name string, kp nkeys.KeyPair) (*nats.Conn, error) {
		return nats.Connect(url, connectOptions(s, url, name, kp, log)...)
	}
	nc, err := connect(s.NATSURL, "authd", user)
	if err != nil {
		return fmt.Errorf("NATS: %w", err)
	}
	defer nc.Close()
	jsnc, err := connect(s.JSURL, "authd-js", jsUser)
	if err != nil {
		return fmt.Errorf("NATS (JetStream): %w", err)
	}
	defer jsnc.Close()
	mgr, err := consumers.New(jsnc, consumers.Config{Bus: s.Callout.Subjects.Prefix, Presence: s.Callout.Subjects.Presence,
		Stats: s.Callout.Subjects.Stats, Goals: s.Callout.Subjects.Goals, AskCards: s.Callout.Subjects.AskCards, Trust: s.Callout.Subjects.Trust,
		Prompts: s.Callout.Subjects.Prompts, Req: s.Callout.Subjects.Req, Replicas: s.JSReplicas,
		Log: log})
	if err != nil {
		return fmt.Errorf("%w: %v", ErrConfig, err)
	}
	stopGoals, err := startStreams(ctx, startCtx, mgr, log)
	if err != nil {
		return err
	}
	defer stopGoals()
	// The STATS history (RT-6.45): an existing STATS stream gets the current
	// age, size and cap per subject in place, and its fill is looked at now
	// and every hour.
	stats := mgr.Stats()
	if err := stats.Update(startCtx); err != nil {
		return fmt.Errorf("streams: %w", err)
	}
	stats.WatchFill(ctx, time.Hour)
	// The console's unattended metrics page (#158): its two consumers are
	// made at this start and kept, idempotent, like every consumer of the
	// bus — the console's service account itself has no JetStream right.
	// Off unless CB_AUTH_CONSOLE_METRICS=true: nobody's consumers exist
	// while the page is off.
	if s.Callout.Console.Metrics {
		if err := mgr.EnsureMetrics(startCtx); err != nil {
			return fmt.Errorf("metrics consumers: %w", err)
		}
		metricsTick(ctx, mgr, log, time.Hour, 5*time.Minute)
	}
	if err := mgr.WatchByes(ctx); err != nil {
		return err
	}
	mgr.WatchBrake(ctx, brake)
	js, err := jetstream.New(jsnc)
	if err != nil {
		return fmt.Errorf("JetStream: %w", err)
	}
	dir, rc, err := openDirectory(startCtx, js, s, log)
	if err != nil {
		return err
	}
	runCtx, stop := context.WithCancel(ctx)
	defer stop()
	defer startLifts(runCtx, stop, mgr)()
	// The theft notices for the console (RT-6.34): their bucket, which only
	// this service writes; a person's consumers read from it. The owners'
	// "Seen" on them is taken on notice.confirm.*.*, checked against the
	// record of the sender's own anchor, never answered, on a connection of
	// its own (the JetStream user, whose right that subscribe is): a flood of
	// confirmations queues there, never beside every login's consumers on
	// authd-js. Without the bucket's rights (a server not updated yet), the
	// subscribe right on notice.confirm.*.* or JetStream the service starts
	// all the same, with the console's notices off, and takes the bucket once
	// it opens; a bucket with unsafe settings found at the first try stops the
	// start, one found later keeps the notices off (RT-6.35 step 6).
	confirmnc, err := connect(s.JSURL, "authd-notices", jsUser)
	if err != nil {
		return fmt.Errorf("NATS (notices): %w", err)
	}
	defer confirmnc.Close()
	mgr.SetNoticesOpen(false)
	kept, err := notices.Starter{JS: js, NC: confirmnc, Log: log, Replicas: s.JSReplicas, Up: func() { mgr.SetNoticesOpen(true) }}.Start(runCtx)
	if err != nil {
		return err
	}
	defer func() { stop(); <-kept.Done() }()
	// The replica count of the streams and buckets (RT-6.45, #1253): only when CB_AUTH_JS_REPLICAS
	// is set, every one of them is there by now. It runs beside the service (serveBeside), up to a
	// minute, never fails it and never holds a login back.
	ensureReplicas := replicaStep(mgr, ownStreams(s.DirectoryBucket))
	// The directory answers membership once the import has run; until then
	// Mattermost does, by username, as before (ADR-016, decision 2).
	svc, err := callout.New(s.Callout, issuer, xkey, v, directory.Channels{Store: dir}, brake, log)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrConfig, err)
	}
	useDirectory(svc, dir, s.HomeGroups, log)
	trustIndex := &directory.TrustIndex{Store: dir, Log: log}
	svc.SetTrustIndex(trustIndex)
	// A session alternating between networks is refused, a host key reported (#154 step 3).
	guard := &theft.Guard{Log: log}
	svc.SetWatcher(guard)
	// The minute's probe of Keycloak, for the status record and the metrics page; the page's
	// numbers with the page only (ADR-044).
	probe := probeKeycloak(runCtx, tc, log)
	watchMetrics(runCtx, s.Metrics, metricsParts{probe: probe, svc: svc, guard: guard,
		streams: &streamSizes{names: ownStreams(s.DirectoryBucket), info: jsStreamInfo(js)}}, log)
	// The service's status record for the console's Stats page (RT-6.66), beside the logins.
	defer startStatus(runCtx, stop, jsnc, s.Callout.Subjects.Presence, probe, svc, log)()
	svc.SetAttester(callout.NATSAttester{NC: jsnc, Stream: consumers.PresenceStream}.WithAlias()) // #413
	svc.SetKeysPublisher(callout.NATSAttester{NC: jsnc, Stream: consumers.KeysStream})            // RT-6.55
	// Plan B's record for hosts before 0.118.0, beside every credential (RT-6.39 step 5).
	// A copied session or host key is noticed for the owner (#154 step 3).
	svc.SetNoticer(callout.NATSNoticer{NC: jsnc})
	svc.SetNoticeStore(kept)
	if pv != nil {
		svc.SetPersons(pv, directory.Persons{Store: dir, Log: log})
		log.Info("the console's path on", "client", s.Callout.Console.ClientID, "operators", s.Callout.Console.OperatorGroup)
	}
	// The trust index's sweep runs beside the logins, never inside one; it
	// stops with the service.
	swept := make(chan struct{})
	go func() {
		defer close(swept)
		trustIndex.Sweep(runCtx)
	}()
	defer func() { stop(); <-swept }()
	// The key list records' refresh (RT-6.55 step 3) runs beside them and stops with the service.
	refreshed := make(chan struct{})
	go func() {
		defer close(refreshed)
		svc.RunKeysRefresh(runCtx)
	}()
	defer func() { stop(); <-refreshed }()
	// The homes for the bridge and the bridge's requests (#318, RT-6.50 step 12).
	defer startHomes(runCtx, stop, func() (*nats.Conn, error) { return connect(s.JSURL, "authd-homes", jsUser) },
		jsnc, dir, mgr, s.Callout.Subjects.Presence, log)()
	var adminErr <-chan error
	if s.AdminListenAddr != "" {
		acfg := admin.Config{AdminGroup: s.DirectoryAdminGroup, MemberGroup: s.MemberGroup, Log: log,
			HomesPerPerson: s.HomesPerPerson, HomesRetiredTerm: s.HomesRetiredTerm,
			HomesBridges: s.HomesBridges,
			Rooms:        mgr, // mgr is never nil here, so no typed nil in the interface
			// the console's read of a home's posts (#796): one short-lived consumer per read,
			// and the person's NATS name is the prefix and the anchor's token
			Reads:        mgr,
			PersonPrefix: s.Callout.Console.PersonPrefix,
			// RT-6.54 step 8: what a person's own agents say about the follow, for her list
			Presence: callout.PresenceFlags{Reads: callout.NATSAttester{NC: jsnc, Stream: consumers.PresenceStream},
				Presence: s.Callout.Subjects.Presence}}
		acfg.KeysChanged = svc.KeysRecordFor // RT-6.55 step 4: the record follows each change of a key list
		acfg.TrustHomes = trustHomesOver(directory.Persons{Store: dir, Log: log})
		acfg.Relying = s.ConsoleRelying
		withPerson(&acfg, pv, s.Callout.Console.ClientID, svc.EnrolMember)
		h, err := newAdmin(acfg, rc, brake, v, dir)
		if err != nil {
			return fmt.Errorf("%w: %v", ErrConfig, err)
		}
		if adminErr, err = serveAdmin(runCtx, s, h, log); err != nil {
			return err
		}
	}
	svc.SetConsumers(mgr)
	log.Info("consumer management on", "bus", s.Callout.Subjects.Prefix, "presence", s.Callout.Subjects.Presence, "stats", s.Callout.Subjects.Stats)
	log.Info("auth callout serving", "account", s.Callout.Account)
	if adminErr != nil {
		go func() {
			if err := <-adminErr; err != nil {
				log.Error("directory admin API stopped", "reason", err.Error())
				stop()
			}
		}()
	}
	err = serveBeside(runCtx, func(c context.Context) error { return svc.Serve(c, nc) }, ensureReplicas)
	if err == nil && ctx.Err() == nil && runCtx.Err() != nil {
		return errors.New("the directory admin API stopped")
	}
	return err
}

// replicaStep is the replica step as serveBeside takes it: EnsureReplicas on names for up to a minute.
func replicaStep(mgr *consumers.Manager, names []string) func(context.Context) {
	return func(c context.Context) {
		c, cancel := context.WithTimeout(c, time.Minute)
		defer cancel()
		mgr.EnsureReplicas(c, names)
	}
}

// serveBeside runs serve and, in the background beside it, background (the replica step,
// RT-6.45), until ctx ends or serve returns; it returns serve's error once background has ended too. background has no error to return: it logs its own.
func serveBeside(ctx context.Context, serve func(context.Context) error, background func(context.Context)) error {
	bctx, cancel := context.WithCancel(ctx)
	defer cancel()
	done := make(chan struct{})
	go func() {
		defer close(done)
		background(bctx)
	}()
	err := serve(ctx)
	cancel() // serve ended, also with an error before ctx did
	<-done
	return err
}

// metricsParts are what the metrics page reads.
type metricsParts struct {
	probe   *token.Probe // nil: no probe of Keycloak, no gauge of it
	svc     *callout.Service
	guard   *theft.Guard
	streams *streamSizes
}

// watchMetrics puts the login service's numbers on the metrics page reg (ADR-044 point 1;
// docs/arc42/08-crosscutting-concepts.md, section 8.4): the callout's logins, their duration
// and the live agents, the sessions the theft watch refuses now, whether Keycloak answered
// the minute's probe of the signing keys' address (probeKeycloak), and the size and byte
// limit of the service's own streams and buckets, read once a minute until ctx ends. Without
// a page (reg nil) it does nothing: no stream is read.
func watchMetrics(ctx context.Context, reg *metrics.Registry, p metricsParts, log *slog.Logger) {
	if reg == nil {
		return
	}
	reg.Add(p.svc.MetricFamilies)
	reg.Add(func() []metrics.Family {
		return []metrics.Family{metrics.Gauge("choirbus_auth_blocked_sessions",
			"Keycloak sessions the theft watch refuses now, after they alternated between networks.",
			float64(p.guard.Blocked()))}
	})
	if p.probe != nil {
		reg.Add(func() []metrics.Family {
			return []metrics.Family{metrics.Gauge("choirbus_auth_keycloak_up",
				"1 when Keycloak answered the last probe of the realm's signing keys (once a minute), else 0.",
				boolValue(p.probe.Up()))}
		})
	}
	reg.Add(p.streams.families)
	go p.streams.run(ctx, streamSizesEvery)
}

// probeKeycloak probes Keycloak once a minute until ctx ends, whether or not the metrics page
// is on: the status record's state (RT-6.66) and the page's choirbus_auth_keycloak_up read
// the same probe. The log says each change of state. nil when the probe cannot be made.
func probeKeycloak(ctx context.Context, tc token.Config, log *slog.Logger) *token.Probe {
	probe, err := token.NewProbe(tc, func(up bool, err error) {
		if up {
			log.Info("Keycloak answers", "event", "keycloak up", "url", tc.JWKSURL)
			return
		}
		log.Warn("Keycloak does not answer", "event", "keycloak down", "url", tc.JWKSURL, "reason", err.Error())
	})
	if err != nil { // token.New took the same address already
		log.Error("no probe of Keycloak", "reason", err.Error())
		return nil
	}
	go probe.Run(ctx, token.DefaultProbeEvery)
	return probe
}

// statusReason is the status record's reason from the probe of Keycloak: none while it
// answers, keycloak while it does not; not known before the first probe or without one.
func statusReason(probe *token.Probe) func() (string, bool) {
	return func() (string, bool) {
		if probe == nil {
			return "", false
		}
		up, known := probe.State()
		if up {
			return statusReasonNone, known
		}
		return statusReasonKeycloak, known
	}
}

// startStatus writes the login service's status record (RT-6.66) on nc, the JetStream
// user's connection, until ctx ends: every minute and at once when the state changes. It
// returns the wait for its goroutine (stop ends ctx).
func startStatus(ctx context.Context, stop func(), nc *nats.Conn, presence string, probe *token.Probe,
	svc *callout.Service, log *slog.Logger) (wait func()) {
	w := &statusWriter{subject: statusSubject(presence), started: time.Now(), now: time.Now,
		reason: statusReason(probe), lastHour: svc.LastHour, publish: confirmedPublish(nc), log: log}
	done := make(chan struct{})
	go func() {
		defer close(done)
		w.run(ctx, statusPoll)
	}()
	return func() { stop(); <-done }
}

// boolValue is 1 for true, 0 for false.
func boolValue(b bool) float64 {
	if b {
		return 1
	}
	return 0
}

// startLifts has the consumers a login makes paused lifted at their pause's end (RT-6.35 step
// 3a), also those of an earlier process. It returns the wait for its goroutines, which end with
// ctx (stop ends it).
func startLifts(ctx context.Context, stop func(), mgr *consumers.Manager) (wait func()) {
	lifted := make(chan struct{})
	go func() {
		defer close(lifted)
		mgr.LiftPauses(ctx)
	}()
	return func() { stop(); <-lifted }
}

// startHomes follows the directory for the bridge (#318, RT-6.50 step 12): each
// channel's home record and the bridge's consumer of every open home bound to
// Mattermost, following the directory and again every hour, published on pub;
// and the bridge's two requests (its people, the chat id), on a connection of
// their own, the JetStream user's rights. Without those rights (a server not
// updated yet) the logins go on; the records and answers then fail with the
// server's permission errors in the log, and so does a connection that cannot
// be made. It returns the wait for its goroutines, which end with ctx (stop
// ends it).
func startHomes(ctx context.Context, stop func(), connect func() (*nats.Conn, error), pub *nats.Conn,
	dir *directory.Store, mgr *consumers.Manager, presence string, log *slog.Logger) (wait func()) {
	watched := make(chan struct{})
	go func() {
		defer close(watched)
		(&homes.Watcher{Source: dir, Pub: callout.NATSPublisher{NC: pub}, Rooms: mgr, Presence: presence, Log: log}).Run(ctx)
	}()
	asked := make(chan struct{})
	go func() {
		defer close(asked)
		nc, err := connect()
		if err != nil {
			log.Warn("homes", "event", "the bridge's requests not served", "reason", "NATS (homes): "+err.Error())
			return
		}
		defer nc.Close()
		if err := (&homes.Server{Dir: dir, Log: log}).Serve(ctx, nc); err != nil {
			log.Warn("homes", "event", "the bridge's requests not served", "reason", err.Error())
		}
	}()
	return func() { stop(); <-watched; <-asked }
}

// connectOptions: one NATS connection of the login service (RT-6.35). To a
// tls:// server the TLS handshake comes first, before the server's INFO, as
// the agents' hosts do: the server then needs handshake_first in its tls block
// (services/auth/README.md). A loopback nats:// stays plain.
func connectOptions(s Settings, urls, name string, kp nkeys.KeyPair, log *slog.Logger) []nats.Option {
	pub, _ := kp.PublicKey()
	opts := []nats.Option{nats.Name(name), nats.Nkey(pub, kp.Sign),
		nats.MaxReconnects(-1), nats.ReconnectWait(2 * time.Second),
		nats.DisconnectErrHandler(func(_ *nats.Conn, err error) {
			log.Warn("NATS disconnected", "connection", name, "reason", fmt.Sprint(err))
		}),
		nats.ReconnectHandler(func(nc *nats.Conn) {
			log.Info("NATS reconnected", "connection", name, "server", nc.ConnectedUrlRedacted())
		}),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) {
			if statusRefused(err, statusSubject(s.Callout.Subjects.Presence)) {
				return // the status record's writer says it once (RT-6.66), not every minute
			}
			log.Error("NATS error", "connection", name, "reason", err.Error())
		})}
	if s.NATSCAFile != "" {
		opts = append(opts, nats.RootCAs(s.NATSCAFile))
	}
	if s.NATSCertFile != "" {
		opts = append(opts, nats.ClientCert(s.NATSCertFile, s.NATSKeyFile))
	}
	if tlsFirst(urls) {
		opts = append(opts, nats.TLSHandshakeFirst())
		if s.NATSTLSName != "" {
			opts = append(opts, tlsName(s.NATSTLSName))
		}
	}
	return opts
}

// checkJSURLAndTLSName: the JetStream connection's URL is as safe as the
// callout's, and a TLS name comes only with tls:// URLs, the only ones whose
// certificate is checked.
func checkJSURLAndTLSName(s Settings) error {
	if err := natsURLSecure(s.JSURL); err != nil {
		return fmt.Errorf("%w: CB_AUTH_JS_URL: %v", ErrConfig, err)
	}
	if s.NATSTLSName == "" {
		return nil
	}
	if !tlsFirst(s.NATSURL + "," + s.JSURL) {
		return fmt.Errorf("%w: CB_AUTH_NATS_TLS_NAME needs tls:// in CB_AUTH_NATS_URL and CB_AUTH_JS_URL", ErrConfig)
	}
	return nil
}

// tlsName: the server's certificate is checked against name, not the URL's
// host, and name goes out as SNI (nats.go keeps a ServerName it is given).
func tlsName(name string) nats.Option {
	return func(o *nats.Options) error {
		if o.TLSConfig == nil {
			o.TLSConfig = &tls.Config{MinVersion: tls.VersionTLS12}
		}
		o.TLSConfig.ServerName = name
		o.Secure = true
		return nil
	}
}

// tlsFirst: every URL of the list is tls://. natsURLSecure refuses a list that
// mixes tls:// with another scheme: one connection has one order, and a
// handshake_first server never lets a classic client in.
func tlsFirst(urls string) bool {
	for raw := range strings.SplitSeq(urls, ",") {
		u, err := url.Parse(strings.TrimSpace(raw))
		if err != nil || u.Scheme != "tls" {
			return false
		}
	}
	return true
}

// natsURLSecure: every URL of the list must be tls://, except on a loopback
// host, since the callout's connection carries hosts' tokens. A list is tls://
// throughout or not at all: over tls:// the handshake comes first (tlsFirst),
// and a list that mixes would reach a handshake_first server in the classic
// order, which it refuses.
//
// Websockets (ws://, wss://) are refused for the service's own connection: it
// runs beside NATS, and its TLS-first rule has no meaning inside a WebSocket
// handshake. Agents' credentials allow the WebSocket listener (#658, RT-6.36;
// the sender suite runs over it, native_sender_test.go); that is theirs, not this
// connection's.
func natsURLSecure(urls string) error {
	var tlsURLs, others int
	for raw := range strings.SplitSeq(urls, ",") {
		u, err := url.Parse(strings.TrimSpace(raw))
		if err != nil || u.Host == "" {
			return fmt.Errorf("%q is not a URL", raw)
		}
		if u.Scheme == "ws" || u.Scheme == "wss" {
			return fmt.Errorf("%q: the login service does not speak websockets yet; use tls:// (RT-6.36)", raw)
		}
		if u.Scheme == "tls" {
			tlsURLs++
			continue
		}
		others++
		h := u.Hostname()
		if ip := net.ParseIP(h); h == "localhost" || (ip != nil && ip.IsLoopback()) {
			continue
		}
		return fmt.Errorf("%q: tls:// required off a loopback host", raw)
	}
	if tlsURLs > 0 && others > 0 {
		return fmt.Errorf("tls:// mixed with another scheme: every URL tls:// or none, since over tls:// the TLS handshake comes first")
	}
	return nil
}

func secret(path, name string) (string, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("%w: %s: cannot read the file", ErrConfig, name)
	}
	v := strings.TrimSpace(string(b))
	if v == "" {
		return "", fmt.Errorf("%w: %s: the file is empty", ErrConfig, name)
	}
	return v, nil
}

func seed(path, name string) (nkeys.KeyPair, error) {
	v, err := secret(path, name)
	if err != nil {
		return nil, err
	}
	kp, err := nkeys.FromSeed([]byte(v))
	if err != nil {
		return nil, fmt.Errorf("%w: %s: not an nkey seed", ErrConfig, name)
	}
	return kp, nil
}

// personVerifier is the token check of the console's path (RT-6.43): the same
// realm and keys as the agents', the console's client as `azp` and audience,
// the bus's client refused in `aud`. nil when the path is off.
func personVerifier(ctx context.Context, s Settings, bus token.Config) (*token.Verifier, error) {
	if s.Callout.Console.ClientID == "" {
		return nil, nil
	}
	return token.New(ctx, personTokenConfig(s, bus))
}

// personTokenConfig: the console's client as `azp` and audience; a token
// whose `aud` names the bus's client or the bus's audience is refused.
func personTokenConfig(s Settings, bus token.Config) token.Config {
	pc := bus
	// The approvers' group stays: a console login writes the identity and
	// anchor records as an agent's login does (RT-6.42 step 3), with the flag
	// its own token gives; a console token that says nothing about the group
	// keeps the flag of the newest token's record.
	pc.ClientID, pc.Audience = s.Callout.Console.ClientID, ""
	pc.OtherClients = []string{bus.ClientID}
	if bus.Audience != "" && bus.Audience != bus.ClientID {
		pc.OtherClients = append(pc.OtherClients, bus.Audience)
	}
	return pc
}

// metricsTick re-ensures the console's metrics consumers hourly: their
// InactiveThreshold (5 min) ages them out while the console is down, and
// the tick makes them again with their full 7-day replay (#168's round:
// a kept consumer never replays, so a console restart would lose the
// history otherwise).
func metricsTick(ctx context.Context, mgr *consumers.Manager, log *slog.Logger,
	every, threshold time.Duration) {
	go func() {
		for {
			select {
			case <-ctx.Done():
				return
			case <-time.After(every):
				cctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
				if err := mgr.EnsureMetrics(cctx); err != nil {
					log.Warn("metrics consumers: re-ensure failed", "err", err)
				}
				cancel()
			}
		}
	}()
}

// goneSettings are the settings removed in 0.118.0 (ADR-032), each with what
// replaced it: set (also empty values do not count), one refuses the start,
// so an operator does not believe the check or switch is still served.
var goneSettings = []struct{ name, why string }{
	{"CB_AUTH_HOMES_PLANB", "plan B is the only plan (point 1); no home has a switch"},
	{"CB_AUTH_NAME_BINDING", "the login rule no longer asks Mattermost (point 3); the realm and the directory decide"},
	{"CB_AUTH_MM_URL", "the login service makes no Mattermost call (point 3)"},
	{"CB_AUTH_MM_TEAM", "the login service makes no Mattermost call (point 3)"},
	{"CB_AUTH_MM_TOKEN_FILE", "the login service makes no Mattermost call (point 3); the bridge holds the token"},
}

// refuseGone names the removed settings that are still set.
func refuseGone(get func(string) string) error {
	for _, g := range goneSettings {
		if get(g.name) != "" {
			return fmt.Errorf("%w: %s: removed in 0.118.0 (ADR-032): %s; remove the setting", ErrConfig, g.name, g.why)
		}
	}
	return nil
}
