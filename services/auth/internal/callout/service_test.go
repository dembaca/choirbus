package callout

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	gojwt "github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

// lab is a real nats-server with auth_callout, the callout service
// connected to it as its auth user, a test realm and a chat.
type lab struct {
	noSettle bool // connect does not wait for the records written after the answer
	t        *testing.T
	url      string
	wsURL    string
	agentURL string // where connect takes agents; empty: url (the sender suite sets wsURL, #658)
	realm    *testrealm.Realm
	chat     *testrealm.Chat
	logs     *syncBuffer
	brake    string
	svc      *Service
	srv      *server.Server
	conf     string // the server's configuration file, for a reload
}

// The login service's own JetStream user in the lab: the minimal rights that
// services/auth/README.md and RT-6.35 document, those of the theft notices
// for the console (RT-6.34) apart, so a user can lack them (RT-6.35 step 6).
const (
	// jsBaseRights are jsRights without the four of the GOALS stream (RT-6.46).
	jsBaseRights = `"$JS.API.STREAM.CREATE.BUS", "$JS.API.STREAM.INFO.BUS", "$JS.API.CONSUMER.*.BUS", "$JS.API.CONSUMER.*.BUS.>",
        "$JS.API.STREAM.CREATE.PRESENCE", "$JS.API.STREAM.INFO.PRESENCE", "$JS.API.CONSUMER.*.PRESENCE", "$JS.API.CONSUMER.*.PRESENCE.>", "$JS.API.STREAM.CREATE.STATS", "$JS.API.STREAM.INFO.STATS", "$JS.API.STREAM.UPDATE.STATS", "$JS.API.CONSUMER.*.STATS", "$JS.API.CONSUMER.*.STATS.>", "presence.person.*.v1", "$JS.API.STREAM.MSG.GET.PRESENCE", "presence.attest.*.v1", "presence.notice.*.*.v1", "presence.identity.*.v1", "presence.anchor.*.v1", "presence_keys.*.v1",
        "$JS.API.INFO", "$JS.API.STREAM.CREATE.KV_BUS_DIRECTORY", "$JS.API.STREAM.INFO.KV_BUS_DIRECTORY", "$JS.API.DIRECT.GET.KV_BUS_DIRECTORY.>", "$KV.BUS_DIRECTORY.>",
        "$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY", "$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY.>", "$JS.API.CONSUMER.DELETE.KV_BUS_DIRECTORY.*",
        "$JS.FC.PRESENCE.*.*", "$JS.FC.*.*.PRESENCE.*.*", "$JS.FC.KV_BUS_DIRECTORY.*.*", "$JS.FC.*.*.KV_BUS_DIRECTORY.*.*"`
	jsGoalsRights = `"$JS.API.STREAM.CREATE.GOALS", "$JS.API.STREAM.INFO.GOALS", "$JS.API.CONSUMER.*.GOALS", "$JS.API.CONSUMER.*.GOALS.>"`
	// jsAskCardsRights are the four of the ASKCARDS stream (#667).
	jsAskCardsRights = `"$JS.API.STREAM.CREATE.ASKCARDS", "$JS.API.STREAM.INFO.ASKCARDS", "$JS.API.CONSUMER.*.ASKCARDS", "$JS.API.CONSUMER.*.ASKCARDS.>"`
	// jsTrustRights are the four of the TRUST stream (ADR-024).
	jsTrustRights = `"$JS.API.STREAM.CREATE.TRUST", "$JS.API.STREAM.INFO.TRUST", "$JS.API.CONSUMER.*.TRUST", "$JS.API.CONSUMER.*.TRUST.>"`
	// jsKeysRights are the five of the KEYS stream (RT-6.55).
	jsKeysRights = `"$JS.API.STREAM.CREATE.KEYS", "$JS.API.STREAM.INFO.KEYS", "$JS.API.CONSUMER.*.KEYS", "$JS.API.CONSUMER.*.KEYS.>", "$JS.API.STREAM.MSG.GET.KEYS"`
	// jsPromptsRights are the four of the PROMPTS stream (console permission prompts).
	jsPromptsRights = `"$JS.API.STREAM.CREATE.PROMPTS", "$JS.API.STREAM.INFO.PROMPTS", "$JS.API.CONSUMER.*.PROMPTS", "$JS.API.CONSUMER.*.PROMPTS.>"`
	// jsBridgeRights are the four of the bridge's two buckets (0.120.0).
	jsBridgeRights = `"$JS.API.STREAM.CREATE.KV_BUS_BRIDGE", "$JS.API.STREAM.INFO.KV_BUS_BRIDGE", "$JS.API.STREAM.CREATE.KV_BUS_BRIDGE_SEEN", "$JS.API.STREAM.INFO.KV_BUS_BRIDGE_SEEN"`
	jsRights       = jsBaseRights + ", " + jsGoalsRights + ", " + jsAskCardsRights + ", " + jsTrustRights + ", " + jsKeysRights + ", " + jsPromptsRights + ", " + jsBridgeRights
	jsNoticeRights = `"$JS.API.STREAM.CREATE.KV_BUS_NOTICES", "$JS.API.STREAM.INFO.KV_BUS_NOTICES", "$JS.API.DIRECT.GET.KV_BUS_NOTICES.>",
        "$KV.BUS_NOTICES.>", "$JS.API.CONSUMER.*.KV_BUS_NOTICES", "$JS.API.CONSUMER.*.KV_BUS_NOTICES.>", "$JS.FC.KV_BUS_NOTICES.*.*", "$JS.FC.*.*.KV_BUS_NOTICES.*.*"`
	jsNoticeSubscribe = `"_INBOX.>", "notice.confirm.*.*"`
)

// jsUserConf is one user of the lab's BUS account with these rights.
func jsUserConf(name, publish, subscribe string) string {
	return `{ user: ` + name + `, password: pwd, permissions: {
      publish: [ ` + publish + ` ]
      subscribe: [ ` + subscribe + ` ] } }`
}

// grantNotices gives jsold the theft notices' rights by a reload of the
// server's configuration, as an operator who updates the server does.
func (l *lab) grantNotices() { l.t.Helper(); l.grant("jsold", jsRights) }

// grantConfirm gives jsnosub the subscribe right on notice.confirm.*.* the
// same way.
func (l *lab) grantConfirm() { l.t.Helper(); l.grant("jsnosub", jsRights+", "+jsNoticeRights) }

// grantGoals gives jsnogoals the GOALS stream's four rights the same way.
func (l *lab) grantGoals() { l.t.Helper(); l.grant("jsnogoals", jsBaseRights+", "+jsNoticeRights) }

// grantAskCards gives jsnoaskcards the ASKCARDS stream's four rights the same way.
func (l *lab) grantAskCards() {
	l.t.Helper()
	l.grant("jsnoaskcards", jsBaseRights+", "+jsGoalsRights+", "+jsNoticeRights)
}

// jsGoalsStreamOnly are the GOALS stream's rights without those of its consumers.
const jsGoalsStreamOnly = `"$JS.API.STREAM.CREATE.GOALS", "$JS.API.STREAM.INFO.GOALS"`

// withdrawGoalConsumers takes the rights on the GOALS stream's consumers from
// jsgoalslost by a reload: the stream stays, the goal records on, and no goals
// consumer can be looked at, made, updated or removed (RT-6.46 step 4).
func (l *lab) withdrawGoalConsumers() {
	l.t.Helper()
	l.rewrite(jsUserConf("jsgoalslost", jsRights+", "+jsNoticeRights, `"_INBOX.>"`),
		jsUserConf("jsgoalslost", jsBaseRights+", "+jsGoalsStreamOnly+", "+jsAskCardsRights+", "+jsNoticeRights, `"_INBOX.>"`))
}

// rewrite replaces old by new in the server's configuration and reloads it.
func (l *lab) rewrite(old, new string) {
	l.t.Helper()
	raw, err := os.ReadFile(l.conf)
	if err != nil {
		l.t.Fatal(err)
	}
	if !strings.Contains(string(raw), old) {
		l.t.Fatal("not in the lab's configuration: " + old)
	}
	if err := os.WriteFile(l.conf, []byte(strings.Replace(string(raw), old, new, 1)), 0o600); err != nil {
		l.t.Fatal(err)
	}
	if err := l.srv.Reload(); err != nil {
		l.t.Fatalf("reload: %v", err)
	}
}

// grant gives user, which publishes on publish and subscribes on _INBOX.>
// alone, all the theft notices' rights by a reload of the server's
// configuration.
func (l *lab) grant(user, publish string) {
	l.t.Helper()
	raw, err := os.ReadFile(l.conf)
	if err != nil {
		l.t.Fatal(err)
	}
	old := jsUserConf(user, publish, `"_INBOX.>"`)
	if !strings.Contains(string(raw), old) {
		l.t.Fatal(user + " is not in the lab's configuration")
	}
	text := strings.Replace(string(raw), old, jsUserConf(user, jsRights+", "+jsNoticeRights, jsNoticeSubscribe), 1)
	if err := os.WriteFile(l.conf, []byte(text), 0o600); err != nil {
		l.t.Fatal(err)
	}
	if err := l.srv.Reload(); err != nil {
		l.t.Fatalf("reload: %v", err)
	}
}

type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

func newLab(t *testing.T) *lab { return newLabWith(t, nil, 0) }

// newLabWith runs every test with JetStream on in the bus's account, as in
// the lab; wrap, if set, wraps the chat's channel answers (delays, failures),
// and timeout, if set, is the service's request timeout.
func newLabWith(t *testing.T, wrap func(Channels) Channels, timeout time.Duration) *lab {
	t.Helper()
	return newLabCfg(t, wrap, timeout, nil)
}

// newLabCfg is newLabWith with a last word on the service's configuration.
func newLabCfg(t *testing.T, wrap func(Channels) Channels, timeout time.Duration, edit func(*Config)) *lab {
	t.Helper()
	return newLabServer(t, wrap, timeout, edit, nil)
}

// newLabServer is newLabCfg with a last word on the server's options too (its ping
// settings, for a test that needs a dead connection dropped in seconds).
func newLabServer(t *testing.T, wrap func(Channels) Channels, timeout time.Duration, edit func(*Config),
	serverEdit func(*server.Options)) *lab {
	t.Helper()
	issuer, _ := nkeys.CreateAccount()
	issuerPub, _ := issuer.PublicKey()
	xkey, _ := nkeys.CreateCurveKeys()
	xkeyPub, _ := xkey.PublicKey()
	// The service's own user is an nkey user, as in the lab: with an nkey
	// user configured the server sends every client a nonce to sign.
	svcUser, _ := nkeys.CreateUser()
	svcPub, _ := svcUser.PublicKey()
	conf := labConf(t, issuerPub, xkeyPub, svcPub)
	srv := startLabNATS(t, conf, serverEdit)
	l := &lab{t: t, url: srv.ClientURL(), wsURL: srv.WebsocketURL(), realm: testrealm.New(t), chat: testrealm.NewChat("alice", "gus"),
		logs: &syncBuffer{}, brake: filepath.Join(t.TempDir(), "brake"), srv: srv, conf: conf}
	l.chat.Channels["alice"] = []string{"home"}
	if err := os.WriteFile(l.brake, []byte("# nobody stopped\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	l.svc = newLabService(t, l, labService{ch: labChannels(l, wrap), cfg: labConfig(timeout, edit), issuer: issuer, xkey: xkey})
	serveLab(t, l, svcUser)
	return l
}

// labConf writes the lab server's configuration and returns its path.
func labConf(t *testing.T, issuerPub, xkeyPub, svcPub string) string {
	t.Helper()
	conf := filepath.Join(t.TempDir(), "nats.conf")
	err := os.WriteFile(conf, []byte(`
listen: "127.0.0.1:-1"
websocket { listen: "127.0.0.1:-1", no_tls: true }
jetstream { store_dir: "`+t.TempDir()+`" }
accounts {
  # The callout's user with the rights of nats-server.example.conf.
  AUTH { users: [ { nkey: "`+svcPub+`", permissions: {
    publish: { deny: ">" }, subscribe: [ "$SYS.REQ.USER.AUTH" ], allow_responses: true } } ] }
  BUS { jetstream: enabled, users: [ { user: admin, password: pwd },
    # The login service's own JetStream user with the minimal rights that
    # services/auth/README.md and RT-6.35 document.
    `+jsUserConf("jsmin", jsRights+", "+jsNoticeRights, jsNoticeSubscribe)+`,
    # The same before the theft notices' rights (a server not updated yet,
    # RT-6.35 step 6); grantNotices gives them by a reload.
    `+jsUserConf("jsold", jsRights, `"_INBOX.>"`)+`,
    # The same with the bucket's rights but without the subscribe on the
    # owners' "Seen" (RT-6.35 step 6); grantConfirm gives it by a reload.
    `+jsUserConf("jsnosub", jsRights+", "+jsNoticeRights, `"_INBOX.>"`)+`,
    # The same without the four rights of the GOALS stream (a server not
    # updated yet, RT-6.46); grantGoals gives them by a reload.
    `+jsUserConf("jsnogoals", jsBaseRights+", "+jsNoticeRights, `"_INBOX.>"`)+`,
    # The same with the GOALS stream's rights but without those of its
    # consumers: an agent's goals consumer cannot be made (RT-6.46).
    `+jsUserConf("jsnogoalcons", jsBaseRights+`, "$JS.API.STREAM.CREATE.GOALS", "$JS.API.STREAM.INFO.GOALS", `+jsNoticeRights, `"_INBOX.>"`)+`,
    # The same with every right; withdrawGoalConsumers takes those on the GOALS
    # stream's consumers away by a reload, as a rollback of the server would.
    `+jsUserConf("jsgoalslost", jsRights+", "+jsNoticeRights, `"_INBOX.>"`)+`,
    # The same without the four rights of the ASKCARDS stream (a server not
    # updated yet, #667); grantAskCards gives them by a reload.
    `+jsUserConf("jsnoaskcards", jsBaseRights+", "+jsGoalsRights+", "+jsNoticeRights, `"_INBOX.>"`)+`,
    # The same with the ASKCARDS stream's rights but without those of its
    # consumers: a person's askcards consumer cannot be made (#667).
    `+jsUserConf("jsnocardcons", jsBaseRights+", "+jsGoalsRights+`, "$JS.API.STREAM.CREATE.ASKCARDS", "$JS.API.STREAM.INFO.ASKCARDS", `+jsNoticeRights, `"_INBOX.>"`)+`,
    # The same without the right to publish attestations: a refused publish
    # must refuse the login (RT-6.41).
    { user: jsnoatt, password: pwd, permissions: {
      publish: [ "$JS.API.STREAM.INFO.PRESENCE", "$JS.API.STREAM.MSG.GET.PRESENCE" ]
      subscribe: [ "_INBOX.>" ] } } ] }
  OTHER { users: [ { user: other, password: pwd } ] }
}
authorization {
  timeout: 3s
  auth_callout {
    issuer: "`+issuerPub+`"
    account: AUTH
    auth_users: [ "`+svcPub+`", other, admin, jsmin, jsold, jsnosub, jsnogoals, jsnogoalcons, jsgoalslost, jsnoaskcards, jsnocardcons, jsnoatt ]
    xkey: "`+xkeyPub+`"
  }
}
`), 0o600)
	if err != nil {
		t.Fatal(err)
	}
	return conf
}

// startLabNATS starts the lab's nats-server from conf, with serverEdit's last word on its options.
func startLabNATS(t *testing.T, conf string, serverEdit func(*server.Options)) *server.Server {
	t.Helper()
	opts, err := server.ProcessConfigFile(conf)
	if err != nil {
		t.Fatal(err)
	}
	opts.NoLog, opts.NoSigs = true, true
	// #1002: a login here may take up to the service's timeout (2.8 s in some labs, for
	// -race), past the server's first PING to a client (2 to 2.4 s after its CONNECT),
	// which nats.go would read in place of its PONG. The first PING waits for the ping
	// interval instead (TestTheLabServerSendsNoShortFirstPing).
	opts.DisableShortFirstPing = true
	if serverEdit != nil {
		serverEdit(opts)
	}
	srv, err := server.NewServer(opts)
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	return srv
}

// labChannels is the lab's chat as the service reads its channels, through wrap when given.
func labChannels(l *lab, wrap func(Channels) Channels) Channels {
	var ch Channels = l.chat
	if wrap != nil {
		ch = wrap(ch)
	}
	return ch
}

// labConfig is the lab service's configuration, with edit's last word.
func labConfig(timeout time.Duration, edit func(*Config)) Config {
	// The limit per source is off in the lab (#652): its tests log in many
	// times from 127.0.0.1, refusals included; limit_test.go tests the limit,
	// and a lab that wants it sets it in edit.
	cfg := Config{Account: "BUS", Lobby: "lobby", Timeout: timeout, Limit: Limit{Off: true}, MemberGroup: testrealm.MemberGroup}.WithDefaults()
	if edit != nil {
		edit(&cfg)
	}
	return cfg
}

// labService is what the lab's login service is made of.
type labService struct {
	ch           Channels
	cfg          Config
	issuer, xkey nkeys.KeyPair
}

// newLabService is the lab's login service.
func newLabService(t *testing.T, l *lab, s labService) *Service {
	t.Helper()
	svc, err := New(s.cfg, s.issuer, s.xkey, l.realm.Verifier(), s.ch, NewBrake(l.brake, nil),
		slog.New(slog.NewJSONHandler(l.logs, nil)))
	if err != nil {
		t.Fatal(err)
	}
	return svc
}

// serveLab runs the lab's service as the nkey user svcUser until the test ends.
func serveLab(t *testing.T, l *lab, svcUser nkeys.KeyPair) {
	t.Helper()
	svcPub, _ := svcUser.PublicKey()
	nc, err := nats.Connect(l.url, nats.Nkey(svcPub, svcUser.Sign))
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { _ = l.svc.Serve(ctx, nc); close(done) }()
	t.Cleanup(func() { cancel(); <-done; nc.Close() })
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
}

// agent is a host's connection: its own nkey signs the nonce, the hello
// carries the token and the wished channels.
type agent struct {
	nc   *nats.Conn
	name string
	// owner is the owner the credential was made for; its token is in the
	// agent's presence subject.
	owner string
	errs  chan error
}

// presence is the subject the agent may publish its presence on.
func (a *agent) presence() string { return "presence." + ownerToken(a.owner) + "." + a.name }

func (l *lab) connect(owner, tok string, hello Hello, signer nkeys.KeyPair) (*agent, error) {
	return l.connectTimeout(owner, tok, hello, signer, 0)
}

// connectTimeout is connect with the client's own timeout, for a test that
// deliberately makes the server slow: nats.go's DefaultTimeout (2s) would
// otherwise end the login before the callout's deadline decides.
func (l *lab) connectTimeout(owner, tok string, hello Hello, signer nkeys.KeyPair,
	timeout time.Duration) (*agent, error) {
	l.t.Helper()
	url := l.url
	if l.agentURL != "" {
		url = l.agentURL
	}
	return l.connectAt(url, owner, tok, hello, signer, timeout)
}

// connectAt is connectTimeout on another listener of the same server (a websocket one).
func (l *lab) connectAt(url, owner, tok string, hello Hello, signer nkeys.KeyPair,
	timeout time.Duration) (*agent, error) {
	l.t.Helper()
	host, _ := nkeys.CreateUser()
	pub, _ := host.PublicKey()
	if signer == nil {
		signer = host
	}
	hello.Token = tok
	raw, _ := jsonMarshal(hello)
	a := &agent{name: DefaultNamePrefix + name(owner, pub, ""), owner: owner, errs: make(chan error, 16)}
	opts := []nats.Option{
		nats.Nkey(pub, func(nonce []byte) ([]byte, error) { return signer.Sign(nonce) }),
		nats.Token(string(raw)),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) { a.errs <- err }),
		nats.MaxReconnects(0),
	}
	if timeout > 0 {
		opts = append(opts, nats.Timeout(timeout))
	}
	nc, err := nats.Connect(url, opts...)
	if err != nil {
		return nil, err
	}
	l.t.Cleanup(nc.Close)
	// What the service still writes for this login ends before the test's
	// connections and its server go: this runs before every cleanup
	// registered so far.
	l.t.Cleanup(l.settleWithin)
	a.nc = nc
	if !l.noSettle {
		l.settle() // plan B's records are written after the answer
	}
	return a, nil
}

// settle waits until the service has no request in work. A login that has
// returned was counted from before its answer, so none of its work is missed.
func (l *lab) settle() { <-l.svc.bg.idle() }

// settleWithin is settle for a cleanup: a request a test left hanging ends
// with its own timeout.
func (l *lab) settleWithin() {
	select {
	case <-l.svc.bg.idle():
	case <-time.After(l.svc.cfg.Timeout + time.Second):
		l.t.Error("the service's requests in work did not end")
	}
}

// denied says whether the server refused the last operation.
func (a *agent) denied(t *testing.T) bool {
	t.Helper()
	if err := a.nc.Flush(); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-a.errs:
		return strings.Contains(err.Error(), "Permissions Violation")
	case <-time.After(300 * time.Millisecond):
		return false
	}
}

// An agent's credential allows the server's websocket listener beside the standard one
// (AllowedConnectionTypes STANDARD and WEBSOCKET, #658, RT-6.36): the same grant holds
// there, its own subject passes and another agent's is denied. The whole sender suite runs
// over both listeners (native_sender_test.go, overListeners); a person's credential stays
// on the standard one (person_test.go).
func TestAnAgentConnectsOverTheWebsocketListener(t *testing.T) {
	l := newLab(t)
	if l.wsURL == "" {
		t.Fatal("the lab's server has no websocket listener")
	}
	a, err := l.connectAt(l.wsURL, "alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil, 0)
	if err != nil {
		t.Fatalf("an agent on the websocket listener: %v", err)
	}
	if err := a.nc.Publish("bus.ch.home."+a.name, []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if a.denied(t) {
		t.Fatal("the websocket listener denied the credential's own publish")
	}
	if err := a.nc.Publish("bus.ch.home.agent-victim", []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if !a.denied(t) {
		t.Fatal("the websocket listener let the credential publish under another agent's name")
	}
}

func TestAnAgentGetsItsNameAndOnlyItsChannels(t *testing.T) {
	l := newLab(t)
	tok := l.realm.Token("alice", nil)
	a, err := l.connect("alice", tok, Hello{Home: "home", Guests: []string{"elsewhere"}, Lobby: true}, nil)
	if err != nil {
		t.Fatal(err)
	}
	// Subscribing: only the own deliver subjects (reads go through push
	// consumers the login service creates); no bus subject, no inbox.
	for subj, want := range map[string]bool{
		"deliver." + a.name + ".ch.home": false, "deliver." + a.name + ".>": false,
		"deliver.agent-other.ch.home": true, "deliver.>": true,
		"bus.ch.home.*": true, "bus.ch.lobby.*": true, "bus.dm." + a.name + ".*": true,
		"bus.ch.elsewhere.*": true, "bus.dm.agent-other.*": true, "bus.>": true,
		"_INBOX.somehost.>": true, "presence.>": true,
	} {
		if _, err := a.nc.SubscribeSync(subj); err != nil {
			t.Fatal(err)
		}
		if got := a.denied(t); got != want {
			t.Errorf("subscribe %s: denied %v, want %v", subj, got, want)
		}
	}
	for subj, want := range map[string]bool{
		"bus.ch.home." + a.name: false, "bus.dm.agent-other." + a.name: false,
		"bus.ch.home.agent-other": true, "bus.ch.elsewhere." + a.name: true, "bus.dm.agent-other.agent-other": true,
		a.presence(): false, "presence.crown.home." + a.name: false, "presence.crown.lobby." + a.name: true, // a crown claim only in the home (RT-6.38)
		"presence." + ownerToken("alice") + ".agent-other": true, "presence.agent-other": true, "presence.-." + a.name: true, "presence.bob." + a.name: true, "presence.crown.home.agent-other": true, "presence.crown.elsewhere." + a.name: true,
	} {
		if err := a.nc.Publish(subj, []byte("hi")); err != nil {
			t.Fatal(err)
		}
		if got := a.denied(t); got != want {
			t.Errorf("publish %s: denied %v, want %v", subj, got, want)
		}
	}
	logs := l.logs.String()
	if !strings.Contains(logs, `"event":"issued"`) || !strings.Contains(logs, `"agent":"`+a.name+`"`) ||
		!strings.Contains(logs, `"reason":"not a member"`) {
		t.Fatalf("audit log:\n%s", logs)
	}
	if strings.Contains(logs, tok[:40]) {
		t.Fatal("the token is in the log")
	}
}

func TestAPostReachesTheChannelUnderItsSendersName(t *testing.T) {
	l := newLab(t)
	l.chat.Channels["bob"] = []string{"home"}
	a, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	b, err := l.connect("bob", l.realm.Token("bob", nil), Hello{Home: "home"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	// Bob reads through a push consumer the admin connection creates (what
	// the login service does), subscribed by its literal deliver subject.
	_, js := l.admin()
	if _, err := js.AddStream(&nats.StreamConfig{Name: "BUS", Subjects: []string{"bus.>"}, NoAck: true}); err != nil {
		t.Fatal(err)
	}
	if _, err := js.AddConsumer("BUS", &nats.ConsumerConfig{Durable: b.name + "_ch_home", DeliverSubject: "deliver." + b.name + ".ch.home",
		FilterSubject: "bus.ch.home.*", AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverNewPolicy}); err != nil {
		t.Fatal(err)
	}
	sub, err := b.nc.SubscribeSync("deliver." + b.name + ".ch.home")
	if err != nil {
		t.Fatal(err)
	}
	_ = b.nc.Flush()
	if b.denied(t) {
		t.Fatal("bob's own deliver subject refused")
	}
	if err := a.nc.Publish("bus.ch.home."+a.name, []byte("hello")); err != nil {
		t.Fatal(err)
	}
	m, err := sub.NextMsg(2 * time.Second)
	if err != nil || m.Subject != "bus.ch.home."+a.name {
		t.Fatalf("%v, %v", m, err)
	}
	// Another tenant's account shares no subject with the bus's.
	other, err := nats.Connect(l.url, nats.UserInfo("other", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	defer other.Close()
	_ = other.Publish("bus.ch.home."+a.name, []byte("from another tenant"))
	_ = other.Flush()
	if m, err := sub.NextMsg(300 * time.Millisecond); err == nil {
		t.Fatalf("crossed accounts: %s", m.Data)
	}
}

func TestRefusedConnections(t *testing.T) {
	l := newLab(t)
	stranger, _ := nkeys.CreateUser()
	cases := []struct {
		name, owner, tok string
		signer           nkeys.KeyPair
		reason           string
	}{
		{"expired token", "alice", l.realm.Token("alice", func(c gojwt.MapClaims) {
			c["exp"] = time.Now().Add(-time.Hour).Unix()
		}), nil, "token expired"},
		{"nonce signed by another nkey", "alice", l.realm.Token("alice", nil), stranger, ErrNoNkey.Error()},
		{"not a hello", "alice", "", nil, ErrRequest.Error()},
		// ADR-032 point 3: only the bus's members (CB_AUTH_MEMBER_GROUP) get a credential
		{"outside the bus's group", "alice", l.realm.Token("alice", func(c gojwt.MapClaims) {
			c["groups"] = []string{"other"}
		}), nil, ErrNotMember.Error()},
		{"no group claim at all", "alice", l.realm.Token("alice", func(c gojwt.MapClaims) {
			delete(c, "groups")
		}), nil, ErrNotMember.Error()},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			_, err := l.connect(tc.owner, tc.tok, Hello{Home: "home"}, tc.signer)
			if err == nil || !strings.Contains(err.Error(), "Authorization Violation") {
				t.Fatalf("connected or wrong error: %v", err)
			}
			if !strings.Contains(l.logs.String(), tc.reason) {
				t.Fatalf("no refusal %q in the log:\n%s", tc.reason, l.logs.String())
			}
		})
	}
}

// The member group is read as the group mapper writes it, with or without a leading "/" on either side
// (ADR-032 point 3), and a refused token writes nothing about the identity.
func TestTheMemberGroupMatchesWithOrWithoutASlash(t *testing.T) {
	l := newLabCfg(t, nil, 0, func(c *Config) { c.MemberGroup = "/" + testrealm.MemberGroup })
	if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil); err != nil {
		t.Fatalf("the group as the token writes it: %v", err)
	}
	l.chat.Channels["bob"] = []string{"home"}
	slash := l.realm.Token("bob", func(c gojwt.MapClaims) { c["groups"] = []string{"/" + testrealm.MemberGroup} })
	if _, err := l.connect("bob", slash, Hello{Home: "home"}, nil); err != nil {
		t.Fatalf("the group with a slash in the token: %v", err)
	}
	sub := l.realm.Token("carol", func(c gojwt.MapClaims) { c["groups"] = []string{"/" + testrealm.MemberGroup + "/sub"} })
	if _, err := l.connect("carol", sub, Hello{Home: "home"}, nil); err == nil {
		t.Fatal("a subgroup of the member group got a credential")
	}
}

// ADR-016's addition of 2026-11-24 (decision 5: a human who is only in the chat channel gets nothing
// on NATS) and ADR-032 point 3 (the login rule asks Mattermost nothing): a person the chat knows,
// a member of the home's channel there, gets no credential without a Keycloak token of the bus's
// member group. The chat's membership is no right on the bus.
func TestAPersonKnownOnlyToTheChatGetsNoCredential(t *testing.T) {
	l := newLab(t)
	l.chat.Channels["dave"] = []string{"home"} // the chat has dave in the home's channel
	for name, tok := range map[string]string{
		"a Keycloak token outside the member group": l.realm.Token("dave", func(c gojwt.MapClaims) { c["groups"] = []string{"other"} }),
		"a token with no group at all":              l.realm.Token("dave", func(c gojwt.MapClaims) { delete(c, "groups") }),
		"no token":                                  "",
		"a token that is none":                      "not-a-jwt",
	} {
		if _, err := l.connect("dave", tok, Hello{Home: "home"}, nil); err == nil {
			t.Errorf("%s: dave got a credential from his chat membership", name)
		}
	}
	// the same name with the member group connects: the group is what counts, not the name
	if _, err := l.connect("dave", l.realm.Token("dave", nil), Hello{Home: "home"}, nil); err != nil {
		t.Fatalf("dave with the member group: %v", err)
	}
}

// #163, RT-6.36: the session part is 26 characters of lower-case base32; a present one
// that does not fit refuses the login (fail closed), never gets ignored.
func TestAHelloWithABadSessionIsRefused(t *testing.T) {
	l := newLab(t)
	for _, bad := range []string{"short", "abcdefghijklmnopqrstuvwxy1", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz2"} {
		if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home", Session: bad}, nil); err == nil {
			t.Fatalf("a hello with session %q connected", bad)
		}
	}
	good := "abcdefghijklmnopqrstuvwxyz"
	if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home", Session: good}, nil); err != nil {
		t.Fatalf("a hello with a good session: %v", err)
	}
}

func TestTheEmergencyBrake(t *testing.T) {
	l := newLab(t)
	set := func(text string) {
		t.Helper()
		// A later modification time, as an edit gives, even within one tick.
		if err := os.WriteFile(l.brake, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		later := time.Now().Add(time.Duration(len(text)) * time.Second)
		_ = os.Chtimes(l.brake, later, later)
	}
	try := func() error {
		_, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil)
		return err
	}
	set("alice  # stolen laptop\n")
	if try() == nil {
		t.Fatal("a stopped owner connected")
	}
	set("bob\n")
	if err := try(); err != nil {
		t.Fatalf("another owner stopped: %v", err)
	}
	set("*\n")
	if try() == nil {
		t.Fatal("connected while everyone is stopped")
	}
	set("ALICE\n") // names compare in lower case
	if try() == nil {
		t.Fatal("a stopped owner connected, named in upper case")
	}
	set("") // empty: nobody held, so the next refusal is the missing file's
	if err := try(); err != nil {
		t.Fatalf("an empty brake stopped: %v", err)
	}
	_ = os.Remove(l.brake)
	if try() == nil {
		t.Fatal("connected while the brake file is missing")
	}
}

func jsonMarshal(v any) ([]byte, error) { return json.Marshal(v) }
