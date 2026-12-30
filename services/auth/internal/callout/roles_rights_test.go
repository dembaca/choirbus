package callout

// The steering roles' rights (RT-6.70, ADR-026's amendment of 2026-12-30). A home's owner wishes
// that one of their own agents coordinate or review: the owner's console login (the Operator
// credential and the Member reader alike) publishes exactly two fixed subjects per own agent in each
// home the owner owns, <presence>.wish.<home>.<agent>.crown|reviewer.<own anchor>, at any time in the
// login; nobody else, no other agent, no other home, no wildcard (step 2). The crown holder writes
// the role record <presence>.role.<home>.<agent> under its own name, in its home alone (step 5).
// Through the real server, with the real directory and trust index.

import (
	"context"
	"encoding/base64"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	natsjwt "github.com/nats-io/jwt/v2"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

// rolesLab is answerLab with: ann (ann.k) owning annhome, annsecond and the halted annhalted; bob
// (bob.k) owning bobhome and a member of annhome. ann's agents: agent-ann1 and agent-ann2 in
// annhome, agent-ann3 in annsecond, agent-ann4 in bobhome (a home of another owner), agent-ann5 in
// annhalted and agent-annold, expired, in annhome. bob's agent-bob2 in annhome (another person's
// agent in her home); answerLab's agent-bob1 (bobhome, trusts ann) and agent-cat1.
func rolesLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := answerLab(t)
	if _, err := dir.Login(ctx5(t), "sub-bob", "bob.k", "bob.k"); err != nil {
		t.Fatal(err)
	}
	for _, ch := range []directory.Channel{
		{Name: "annhome", Owner: "sub-ann", Members: []string{"sub-ann", "sub-bob"}},
		{Name: "annsecond", Owner: "sub-ann", Members: []string{"sub-ann"}},
		{Name: "annhalted", Owner: "sub-ann", Members: []string{"sub-ann"}, Halt: &directory.Halt{By: "sub-ann", At: time.Now()}},
		{Name: "bobhome", Owner: "sub-bob", Members: []string{"sub-bob", "sub-ann"}},
	} {
		if _, err := dir.PutChannel(ctx5(t), ch, 0); err != nil {
			t.Fatal(err)
		}
	}
	exp := time.Now().Add(Lifetime).Unix()
	for _, r := range []directory.AgentTrust{
		{Agent: "agent-ann1", Owner: "ann.k", Channels: []string{"annhome"}, Home: "annhome", Exp: exp},
		{Agent: "agent-ann2", Owner: "ann.k", Channels: []string{"annhome", "annsecond"}, Home: "annhome", Exp: exp},
		{Agent: "agent-ann3", Owner: "ann.k", Channels: []string{"annsecond"}, Home: "annsecond", Exp: exp},
		{Agent: "agent-ann4", Owner: "ann.k", Channels: []string{"bobhome"}, Home: "bobhome", Exp: exp},
		{Agent: "agent-ann5", Owner: "ann.k", Channels: []string{"annhalted"}, Home: "annhalted", Exp: exp},
		{Agent: "agent-annold", Owner: "ann.k", Channels: []string{"annhome"}, Home: "annhome", Exp: time.Now().Add(-time.Minute).Unix()},
		{Agent: "agent-bob2", Owner: "bob.k", Channels: []string{"annhome"}, Home: "annhome", Exp: exp},
	} {
		if err := dir.PutAgentTrust(ctx5(t), r); err != nil {
			t.Fatal(err)
		}
	}
	return c, dir
}

// annWishes are the wish subjects of ann's credential: her three own running agents in her two
// open homes, two roles each.
var annWishes = []string{
	"presence.wish.annhome.agent-ann1.crown.ann~k", "presence.wish.annhome.agent-ann1.reviewer.ann~k",
	"presence.wish.annhome.agent-ann2.crown.ann~k", "presence.wish.annhome.agent-ann2.reviewer.ann~k",
	"presence.wish.annsecond.agent-ann3.crown.ann~k", "presence.wish.annsecond.agent-ann3.reviewer.ann~k",
}

// notAnnsWishes are subjects ann's login may not publish: another agent, another home, another
// anchor, another role, a token more or less, and every wildcard.
var notAnnsWishes = []string{
	"presence.wish.annhome.agent-bob2.crown.ann~k",    // another person's agent in her home
	"presence.wish.annhome.agent-bob2.reviewer.ann~k", //
	"presence.wish.bobhome.agent-ann4.crown.ann~k",    // her own agent in another owner's home
	"presence.wish.bobhome.agent-bob1.crown.ann~k",    // another owner's agent in another owner's home
	"presence.wish.annhalted.agent-ann5.crown.ann~k",  // a halted home
	"presence.wish.annhome.agent-annold.crown.ann~k",  // an agent whose credential expired
	"presence.wish.annhome.agent-ann3.crown.ann~k",    // her agent of another home
	"presence.wish.annhome.agent-ann1.crown.bob~k",    // another anchor
	"presence.wish.annhome.agent-ann1.coordinator.ann~k",
	"presence.wish.annhome.agent-ann1.crown.ann~k.x", "presence.wish.annhome.agent-ann1.crown",
	"presence.wish.annhome.agent-ann1.*.ann~k", "presence.wish.annhome.*.crown.ann~k", "presence.wish.annhome.>", "presence.wish.>",
	"presence.role.annhome.agent-ann1", // a role record is the holder's, never a person's
}

// wishesOf are the wish subjects among a credential's publish rights.
func wishesOf(p natsjwt.Permissions) []string {
	var out []string
	for _, s := range p.Pub.Allow {
		if strings.HasPrefix(s, "presence."+WishToken+".") {
			out = append(out, s)
		}
	}
	slices.Sort(out)
	return out
}

// claimsOf is the user JWT the service issues for the console token tok, kind as the connect
// option name ("" for an operator's login, MemberReadKind for a member's reader).
func (c *cl) claimsOf(t *testing.T, tok, kind string) *natsjwt.UserClaims {
	t.Helper()
	now := time.Now()
	srv, _ := nkeys.CreateServer()
	key := newHost()
	pub, _ := key.PublicKey()
	nonce := "nonce-wish"
	sig, _ := key.Sign([]byte(nonce))
	req, err := c.svc.request(serverRequest(t, srv, func(q *natsjwt.AuthorizationRequestClaims) {
		q.ClientInformation.Nonce = nonce
		q.ConnectOptions.Nkey = pub
		q.ConnectOptions.SignedNonce = base64.RawURLEncoding.EncodeToString(sig)
		q.ConnectOptions.Token = tok
		q.ConnectOptions.Name = kind
	}), now)
	if err != nil {
		t.Fatal(err)
	}
	userJWT, _, err := c.svc.authorize(ctx5(t), req, now)
	if err != nil {
		t.Fatal(err)
	}
	uc, err := natsjwt.DecodeUserClaims(userJWT)
	if err != nil {
		t.Fatal(err)
	}
	return uc
}

// publishedPresence says whether a publish on subject was taken by the server and stored in
// PRESENCE.
func (c *cl) publishedPresence(t *testing.T, a *agent, subject string) bool {
	t.Helper()
	before := c.last("PRESENCE")
	if err := a.nc.Publish(subject, []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if a.denied(t) {
		return false
	}
	m, err := c.js.GetLastMsg("PRESENCE", subject)
	if err != nil || m.Sequence <= before {
		t.Fatalf("%s: not denied, but not in PRESENCE either (%v)", subject, err)
	}
	return true
}

func TestTheOwnersConsoleLoginWishesOnlyForItsOwnAgentsInItsOwnHomes(t *testing.T) {
	c, _ := rolesLab(t)
	for kind, tok := range map[string]string{
		"an operator":       c.consoleToken("ann", nil),
		"a member's reader": c.memberTok(nil),
	} {
		t.Run(kind, func(t *testing.T) {
			name := map[string]string{"an operator": "", "a member's reader": MemberReadKind}[kind]
			uc := c.claimsOf(t, tok, name)
			if got := wishesOf(uc.Permissions); !slices.Equal(got, annWishes) {
				t.Errorf("wish rights\n%v\nwant\n%v", got, annWishes)
			}
			if len(uc.Permissions.Pub.Deny) != 0 {
				t.Errorf("a deny %v", uc.Permissions.Pub.Deny)
			}
			a, err := c.reader(tok, name, newHost())
			if err != nil {
				t.Fatal(err)
			}
			for _, s := range []string{annWishes[0], annWishes[5]} {
				if !c.publishedPresence(t, a, s) {
					t.Errorf("publish %s refused", s)
				}
			}
			for _, s := range notAnnsWishes {
				if c.publishedPresence(t, a, s) {
					t.Errorf("publish %s allowed", s)
				}
			}
		})
	}
}

// RT-6.70 step 2: the right does not depend on the ten-minute window of a fresh login (the trust
// right's, RT-6.52 step 10a): a click works at any time in the login.
func TestTheWishRightOutlastsTheFreshLoginWindow(t *testing.T) {
	c, _ := rolesLab(t)
	old := func(m jwt.MapClaims) { m["auth_time"] = time.Now().Add(-2 * time.Hour).Unix() }
	uc := c.claimsOf(t, c.consoleToken("ann", old), "")
	if got := wishesOf(uc.Permissions); !slices.Equal(got, annWishes) {
		t.Errorf("wish rights of an old login %v", got)
	}
	for _, s := range uc.Permissions.Pub.Allow {
		if strings.HasPrefix(s, "trust.") {
			t.Errorf("an old login keeps the trust right %s", s)
		}
	}
	if uc.Expires-uc.IssuedAt < int64(Lifetime/time.Second)-5 {
		t.Errorf("the credential lives %d s", uc.Expires-uc.IssuedAt)
	}
}

// A member of the owner's home who owns another home: wishes for their own agents in their own home,
// none in the home they are only a member of.
func TestAMemberWhoIsNotTheOwnerWishesNothingInThatHome(t *testing.T) {
	c, dir := rolesLab(t)
	for _, kind := range []string{"", MemberReadKind} {
		uc := c.claimsOf(t, c.consoleToken("bob", func(m jwt.MapClaims) {
			if kind == MemberReadKind {
				m["groups"] = []string{testrealm.MemberGroup}
			}
		}), kind)
		want := []string{"presence.wish.bobhome.agent-bob1.crown.bob~k", "presence.wish.bobhome.agent-bob1.reviewer.bob~k"}
		if got := wishesOf(uc.Permissions); !slices.Equal(got, want) {
			t.Errorf("%q: bob's wish rights %v, want %v", kind, got, want)
		}
	}
	// carl owns nothing and has no agent: no wish right at all
	if _, err := dir.Login(ctx5(t), "sub-carl", "carl.k", "carl.k"); err != nil {
		t.Fatal(err)
	}
	uc := c.claimsOf(t, c.consoleToken("carl", nil), "")
	if got := wishesOf(uc.Permissions); len(got) != 0 {
		t.Errorf("carl's wish rights %v", got)
	}
}

// No agent and not the bridge may publish a wish (RT-6.70 step 2); an agent writes its role record
// under its own name in its home alone (step 5), never in a guest channel and never another agent's.
func TestAnAgentWritesItsRoleRecordOnlyUnderItsOwnNameInItsHome(t *testing.T) {
	c, _ := rolesLab(t)
	c.setup() // bob's channels: home and secret
	bob, err := c.login("bob", newHost(), Hello{Home: "home", Guests: []string{"secret"}})
	if err != nil {
		t.Fatal(err)
	}
	if !c.publishedPresence(t, bob, "presence.role.home."+bob.name) {
		t.Fatalf("its own role record refused")
	}
	for _, s := range []string{
		"presence.role.secret." + bob.name, // a guest channel
		"presence.role.home.agent-ann1",    // another agent's
		"presence.role.home.*", "presence.role.>", "presence.role.home." + bob.name + ".x",
		"presence.wish.home." + bob.name + ".crown.bob", // no agent wishes
		"presence.wish.home." + bob.name + ".reviewer.bob~k",
	} {
		if c.publishedPresence(t, bob, s) {
			t.Errorf("publish %s allowed", s)
		}
	}
	key := newHost()
	pub, err := key.PublicKey()
	if err != nil {
		t.Fatal(err)
	}
	c.svc.cfg.Bridge = Bridge{Nkey: pub}
	br, err := connectBridge(c.lab, key, key)
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{annWishes[0], "presence.role.annhome.agent-ann1"} {
		if c.publishedPresence(t, br, s) {
			t.Errorf("the bridge published %s", s)
		}
	}
}

// The agent's permission set itself: the role record in the home alone, none without a granted
// home, and no wish subject an agent's right could match.
func TestAnAgentsRoleRecordRightIsItsHomesAlone(t *testing.T) {
	s := Subjects{Prefix: "bus", Presence: "presence", Req: "req"}
	p := s.permissions("agent-x", "alice", "home", []string{"home", "guest"})
	if !p.Pub.Allow.Contains("presence.role.home.agent-x") {
		t.Errorf("no role record right: %v", p.Pub.Allow)
	}
	for _, r := range p.Pub.Allow {
		if strings.HasPrefix(r, "presence.role.") && r != "presence.role.home.agent-x" {
			t.Errorf("a role record right %s", r)
		}
		for _, w := range []string{"presence.wish.home.agent-x.crown.alice", "presence.wish.home.agent-x.reviewer.alice"} {
			if subjectMatches(r, w) {
				t.Errorf("the right %s matches the wish %s", r, w)
			}
		}
	}
	for _, r := range s.permissions("agent-x", "alice", "home", []string{"guest"}).Pub.Allow {
		if strings.HasPrefix(r, "presence.role.") {
			t.Errorf("a role record right without the home: %s", r)
		}
	}
}

// allowWishes skips what is no subject token and an anchor token that is not one; no wildcard ever.
func TestAWishTargetThatIsNoTokenGivesNoRight(t *testing.T) {
	w := wishRight{prefix: "presence", targets: []directory.WishTarget{
		{Home: "home", Agent: "Agent-Ok_1"}, {Home: "Home", Agent: "a"}, {Home: "h.x", Agent: "a"},
		{Home: "home", Agent: "*"}, {Home: "home", Agent: ">"}, {Home: "home", Agent: "a.b"}, {Home: "home", Agent: ""},
		{Home: "", Agent: "a"}, {Home: "home", Agent: strings.Repeat("a", 129)},
	}}
	var p natsjwt.Permissions
	allowWishes(&p.Pub.Allow, w, "ann~k")
	want := []string{"presence.wish.home.Agent-Ok_1.crown.ann~k", "presence.wish.home.Agent-Ok_1.reviewer.ann~k"}
	if !slices.Equal(p.Pub.Allow, want) {
		t.Errorf("rights %v", p.Pub.Allow)
	}
	for _, tok := range []string{"-", "", "ann.k", "*", ">", "Ann~k"} {
		var q natsjwt.Permissions
		allowWishes(&q.Pub.Allow, w, tok)
		if len(q.Pub.Allow) != 0 {
			t.Errorf("anchor token %q: rights %v", tok, q.Pub.Allow)
		}
	}
}

// wishResponseBytes is the size of the callout's sealed answer to the server for an operator owning
// homes homes with agents agents each, names of the given lengths: the user JWT inside the signed
// authorization response, encrypted to the server's xkey, as reply sends it.
func wishResponseBytes(t *testing.T, homes, agents, homeLen, agentLen, anchorLen int) (userJWT, sealed int) {
	t.Helper()
	tok := strings.Repeat("a", anchorLen)
	var targets []directory.WishTarget
	for h := range homes {
		home := fmt.Sprintf("%0*d", homeLen, h)
		for a := range agents {
			targets = append(targets, directory.WishTarget{Home: home, Agent: fmt.Sprintf("a%0*d", agentLen-1, h*agents+a)})
		}
	}
	owned := make([]string, 0, homes)
	for h := range homes {
		owned = append(owned, fmt.Sprintf("%0*d", homeLen, h))
	}
	issuer, _ := nkeys.CreateAccount()
	user, _ := nkeys.CreateUser()
	userPub, _ := user.PublicKey()
	uc := natsjwt.NewUserClaims(userPub)
	uc.Name = "person-" + tok
	uc.Expires = time.Now().Add(Lifetime).Unix()
	uc.Permissions = personPermissions(DefaultPrefix, tok, loginOf(userPub), personRights{homes: owned,
		trust: trustRight{prefix: "trust", owned: owned}, wish: wishRight{prefix: DefaultPresence, targets: targets}})
	uc.Limits.Subs, uc.Limits.Payload = maxPersonSubs, MaxPersonPayload
	jwtOut, err := uc.Encode(issuer)
	if err != nil {
		t.Fatal(err)
	}
	resp := natsjwt.NewAuthorizationResponseClaims(userPub)
	srv, _ := nkeys.CreateServer()
	resp.Audience, _ = srv.PublicKey()
	resp.Jwt = jwtOut
	out, err := resp.Encode(issuer)
	if err != nil {
		t.Fatal(err)
	}
	xkey, _ := nkeys.CreateCurveKeys()
	srvX, _ := nkeys.CreateCurveKeys()
	srvXPub, _ := srvX.PublicKey()
	box, err := xkey.Seal([]byte(out), srvXPub)
	if err != nil {
		t.Fatal(err)
	}
	return len(jwtOut), len(box)
}

// natsDefaultMaxPayload is nats-server's default max_payload (1 MiB), which neither the chart nor
// the example configuration raises: the callout's answer with the user JWT is one message.
const natsDefaultMaxPayload = 1 << 20

// RT-6.70 step 2: two subjects per own agent in each owned home, for at most
// directory.WishTargetsMax agents. The most a person gets, WishTargetsMax agents in SphereHomesMax
// homes, with names as long as they come (homes 64, agents 26 with a short name prefix, anchors
// 64), stays far below the server's payload limit for the callout's answer; with every name at its
// longest (agent names of 128) still under half of it.
func TestTheWishRightsFitTheCalloutsAnswer(t *testing.T) {
	const homes = directory.SphereHomesMax
	const each = directory.WishTargetsMax / homes
	for _, tc := range []struct {
		name                                        string
		homes, agents, homeLen, agentLen, anchorLen int
		under                                       int
	}{
		{"WishTargetsMax agents, hashed names", homes, each, 64, 26, 64, natsDefaultMaxPayload / 4},
		{"WishTargetsMax agents, longest names", homes, each, 64, 128, 64, natsDefaultMaxPayload / 2},
	} {
		if tc.homes*tc.agents != directory.WishTargetsMax {
			t.Fatalf("%s: %d targets", tc.name, tc.homes*tc.agents)
		}
		j, s := wishResponseBytes(t, tc.homes, tc.agents, tc.homeLen, tc.agentLen, tc.anchorLen)
		t.Logf("%s: user JWT %d bytes, sealed answer %d bytes (limit %d)", tc.name, j, s, natsDefaultMaxPayload)
		if s >= tc.under {
			t.Errorf("%s: the sealed answer is %d bytes, over %d", tc.name, s, tc.under)
		}
	}
}

// The same through the real server: an operator owning 20 homes with 30 agents each logs in, and
// the credential holds the wish subjects of the directory.WishTargetsMax agents with the newest
// credentials, none of the older ones.
func TestAnOwnerOfManyAgentsStillLogsIn(t *testing.T) {
	c, dir := answerLab(t)
	exp := time.Now().Add(Lifetime).Unix()
	var want []string
	for h := range 20 {
		home := fmt.Sprintf("annhome-%02d", h)
		if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: home, Owner: "sub-ann", Members: []string{"sub-ann"}}, 0); err != nil {
			t.Fatal(err)
		}
		for a := range 30 {
			i := h*30 + a
			agent := fmt.Sprintf("%025d", i)
			if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: agent, Owner: "ann.k", Channels: []string{home},
				Home: home, Exp: exp, Iat: int64(1000 + i)}); err != nil {
				t.Fatal(err)
			}
			if i >= 600-directory.WishTargetsMax {
				want = append(want, WishSubject("presence", home, agent, "crown", "ann~k"), WishSubject("presence", home, agent, "reviewer", "ann~k"))
			}
		}
	}
	slices.Sort(want)
	a, err := c.operator(c.consoleToken("ann", nil), newHost())
	if err != nil {
		t.Fatalf("the owner of 600 agents was refused: %v", err)
	}
	if !c.publishedPresence(t, a, want[len(want)-1]) {
		t.Errorf("publish %s refused", want[len(want)-1])
	}
	uc := c.claimsOf(t, c.consoleToken("ann", nil), "")
	if got := wishesOf(uc.Permissions); !slices.Equal(got, want) {
		t.Errorf("%d wish rights, want %d", len(got), len(want))
	}
}

// cutWishDir is a directory whose wish targets were cut at the bound.
type cutWishDir struct {
	Persons
	cut int
}

func (d cutWishDir) WishTargets(context.Context, string) ([]directory.WishTarget, int, error) {
	return []directory.WishTarget{{Home: "home", Agent: "agent-x"}}, d.cut, nil
}

// RT-6.70 step 2: a cut at directory.WishTargetsMax never refuses the credential; it logs one line
// with the number cut, and none without a cut.
func TestAWishTargetCutLogsOneLineAndRefusesNothing(t *testing.T) {
	for _, cut := range []int{0, 7} {
		var logs syncBuffer
		s := &Service{cfg: Config{Subjects: Subjects{Presence: "presence"}}, log: slogTo(&logs)}
		w, err := s.wishRightOf(context.Background(), cutWishDir{cut: cut}, "sub-ann")
		if err != nil || len(w.targets) != 1 {
			t.Fatalf("cut %d: %v, %v", cut, w, err)
		}
		lines := strings.Count(logs.String(), `"event":"wish targets cut"`)
		if cut == 0 && lines != 0 || cut > 0 && (lines != 1 || !strings.Contains(logs.String(), `"cut":7,"max":256`)) {
			t.Errorf("cut %d: log %s", cut, logs.String())
		}
	}
}
