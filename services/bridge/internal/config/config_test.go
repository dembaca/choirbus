package config

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

// The homes' servers refuse a props prefix longer than 16 characters
// (a2a.PREFIX_MAX), and the bridge's prop keys must use the homes' prefix: the
// same limit here turns a misconfiguration into a start-up error instead of a
// mismatch discovered later.
func TestThePropsPrefixHasTheHomesLimit(t *testing.T) {
	base := map[string]string{
		"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
		"CB_BRIDGE_MM_URL": "https://chat.example", "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
		"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot",
	}
	load := func(prefix string) (Config, error) {
		env := map[string]string{}
		for k, v := range base {
			env[k] = v
		}
		env["CB_BRIDGE_PROPS_PREFIX"] = prefix
		return Load(mapEnv(env, nil))
	}
	if _, err := load("abcdefghijklmno_"); err != nil { // 16 characters: the limit itself
		t.Fatalf("a 16-character prefix: %v", err)
	}
	if _, err := load("abcdefghijklmnop_"); err == nil { // 17
		t.Fatal("a 17-character prefix was accepted")
	}
}

// ADR-014 phase 5: the request subjects have a prefix of their own beside the
// bus's, defaulting to req, and an empty setting defaults like the bus's. A
// prefix that is no token of its own is refused: an agent's request right is
// <req>.*.<agent>.
func TestTheRequestPrefix(t *testing.T) {
	load := func(req, deliver string) (Config, error) {
		env := map[string]string{
			"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
			"CB_BRIDGE_MM_URL": "https://chat.example", "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
			"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot",
		}
		if req != "" {
			env["CB_BRIDGE_REQ_PREFIX"] = req
		}
		if deliver != "" {
			env["CB_BRIDGE_DELIVER"] = deliver
		}
		return Load(mapEnv(env, nil))
	}
	for _, tc := range []struct{ set, want string }{
		{"", "req"},
		{"rq", "rq"},
	} {
		c, err := load(tc.set, "")
		if err != nil {
			t.Fatalf("CB_BRIDGE_REQ_PREFIX %q: %v", tc.set, err)
		}
		if c.ReqPrefix != tc.want {
			t.Errorf("CB_BRIDGE_REQ_PREFIX %q: got %q, want %q", tc.set, c.ReqPrefix, tc.want)
		}
	}
	for _, tc := range []struct{ name, req, deliver, want string }{
		{"deliver", "deliver", "", "deliver prefix"},
		{"inbox", "_INBOX_bridge", "", "_INBOX"},
		{"dollar", "$req", "", "$"},
		{"dot", "req.subjects", "", "no subject token"},
		{"wildcard", ">", "", "no subject token"},
		{"slash", "req/x", "", "no subject token"},
		{"bus prefix", "bus", "", "CB_BRIDGE_BUS_PREFIX"},
		{"deliver setting", "", "req", "CB_BRIDGE_DELIVER"},
	} {
		if _, err := load(tc.req, tc.deliver); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: %v, want an error naming %s", tc.name, err, tc.want)
		}
	}
}

// The bot token goes to Mattermost on every call: an http CB_BRIDGE_MM_URL is
// accepted only for a loopback host or with CB_BRIDGE_MM_ALLOW_HTTP (#131).
func TestPlainHTTPNeedsLoopbackOrTheOptIn(t *testing.T) {
	load := func(mmURL, allow string) (Config, error) {
		env := map[string]string{
			"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
			"CB_BRIDGE_MM_URL": mmURL, "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
			"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot", "CB_BRIDGE_MM_ALLOW_HTTP": allow,
		}
		return Load(mapEnv(env, nil))
	}
	for _, tc := range []struct {
		url, allow string
		ok, plain  bool
	}{
		{"https://chat.example", "", true, false},
		{"https://chat.example", "true", true, false},
		{"http://chat.example", "", false, false},
		{"http://chat.example", "false", false, false},
		{"http://chat.example", "true", true, true},
		{"HTTP://chat.example", "true", true, true},
		{"http://chat.example", "yes please", false, false},
		{"http://127.0.0.1:8065", "", true, false},
		{"http://localhost:8065", "true", true, false},
		{"ftp://chat.example", "true", false, false},
		{"chat.example", "", false, false},
		{"http://:8065", "true", false, false},
	} {
		c, err := load(tc.url, tc.allow)
		if (err == nil) != tc.ok {
			t.Errorf("CB_BRIDGE_MM_URL %s, CB_BRIDGE_MM_ALLOW_HTTP %q: got error %v, want ok %v", tc.url, tc.allow, err, tc.ok)
		}
		if err == nil && c.MMAllowHTTP != (tc.allow == "true") {
			t.Errorf("%s %q: MMAllowHTTP %v", tc.url, tc.allow, c.MMAllowHTTP)
		}
		if err == nil && c.MMPlainHTTP != tc.plain {
			t.Errorf("%s %q: MMPlainHTTP %v, want %v (the start-up warning)", tc.url, tc.allow, c.MMPlainHTTP, tc.plain)
		}
	}
}

// RT-6.44: the agents' own bots are off without an admin token; with one the
// prefix is required and must be a username's start, as the hosts decode it.
func TestTheAgentBotSettings(t *testing.T) {
	load := func(extra map[string]string) (Config, error) {
		env := map[string]string{
			"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
			"CB_BRIDGE_MM_URL": "https://chat.example", "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
			"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot",
		}
		for k, v := range extra {
			env[k] = v
		}
		return Load(mapEnv(env, nil))
	}
	c, err := load(nil)
	if err != nil || c.AdminToken != "" || c.BotPrefix != "" || !c.HideBotDM {
		t.Fatalf("off: %+v %v", c, err)
	}
	for _, tc := range []struct {
		env map[string]string
		ok  bool
	}{
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "bb-"}, true},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "a" + strings.Repeat("b", 31)}, true},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin"}, false},
		{map[string]string{"CB_BRIDGE_MM_BOT_PREFIX": "bb-"}, false},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "a"}, false},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "bb"}, true},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "Bb-"}, false},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "-bb"}, false},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "a" + strings.Repeat("b", 32)}, false},
		{map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "bb@"}, false},
		{map[string]string{"CB_BRIDGE_MM_HIDE_BOT_DM": "maybe"}, false},
	} {
		if _, err := load(tc.env); (err == nil) != tc.ok {
			t.Errorf("%v: %v", tc.env, err)
		}
	}
	if c, _ := load(map[string]string{"CB_BRIDGE_MM_HIDE_BOT_DM": "false"}); c.HideBotDM {
		t.Fatal("CB_BRIDGE_MM_HIDE_BOT_DM=false kept it on")
	}
}

// RT-6.44 step 8: the sweep's keep time is a duration of at least 1h,
// 24h when unset, and set only with the agent bots; anything else refuses
// the start, naming the setting.
func TestRT644ABadKeepTimeRefusesTheStart(t *testing.T) {
	load := func(keep string, bots bool) (Config, error) {
		env := map[string]string{
			"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
			"CB_BRIDGE_MM_URL": "https://chat.example", "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
			"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot",
		}
		if bots {
			env["CB_BRIDGE_MM_ADMIN_TOKEN_FILE"], env["CB_BRIDGE_MM_BOT_PREFIX"] = "/run/admin", "bb-"
		}
		if keep != "" {
			env["CB_BRIDGE_MM_BOT_KEEP"] = keep
		}
		return Load(mapEnv(env, nil))
	}
	for keep, want := range map[string]time.Duration{"": 24 * time.Hour, "1h": time.Hour, "36h": 36 * time.Hour} {
		if c, err := load(keep, true); err != nil || c.BotKeep != want {
			t.Errorf("%q: %s %v", keep, c.BotKeep, err)
		}
	}
	for _, keep := range []string{"59m", "a day", "-2h", "0", "${KEEP}"} {
		if _, err := load(keep, true); err == nil || !strings.Contains(err.Error(), "CB_BRIDGE_MM_BOT_KEEP") {
			t.Errorf("%q: %v", keep, err)
		}
	}
	if _, err := load("48h", false); err == nil || !strings.Contains(err.Error(), "CB_BRIDGE_MM_BOT_KEEP") {
		t.Errorf("without the agent bots: %v", err)
	}
}

// RT-6.44: the admin token must not be the posting bot's token.
func TestTheAdminTokenIsNotThePostingToken(t *testing.T) {
	dir := t.TempDir()
	write := func(name, v string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(v), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	post, same, other, empty := write("post", "s3cr3t\n"), write("same", "s3cr3t"), write("other", "adm"), write("empty", " ")
	for _, tc := range []struct {
		admin string
		ok    bool
	}{{other, true}, {same, false}, {empty, false}, {filepath.Join(dir, "missing"), false}} {
		for k, v := range map[string]string{
			"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
			"CB_BRIDGE_MM_URL": "https://chat.example", "CB_BRIDGE_MM_TOKEN_FILE": post,
			"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot",
			"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": tc.admin, "CB_BRIDGE_MM_BOT_PREFIX": "bb-",
		} {
			t.Setenv(k, v)
		}
		c, err := FromEnv(nil)
		if (err == nil) != tc.ok {
			t.Errorf("%s: %v", tc.admin, err)
		}
		if err == nil && c.AdminToken != "adm" {
			t.Errorf("admin token not read")
		}
		if err != nil && strings.Contains(err.Error(), "s3cr3t") {
			t.Errorf("the error names a token: %v", err)
		}
	}
}

// #597: the bridge reads the hosts' own CB_CROWN_BEAT_SEC as
// lease.crown_beat_sec does: unset 60 s, digits at least 15 s. A value the two
// could read differently (blanks, signs, other scripts' digits, too big) is
// refused, never read as 60 s.
func TestTheCrownBeatIsTheHostsSetting(t *testing.T) {
	base := map[string]string{
		"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
		"CB_BRIDGE_MM_URL": "https://chat.example", "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
		"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot",
	}
	load := func(v string) (Config, error) {
		env := map[string]string{}
		for k, val := range base {
			env[k] = val
		}
		if v != "" {
			env["CB_CROWN_BEAT_SEC"] = v
		}
		return Load(mapEnv(env, nil))
	}
	for v, want := range map[string]time.Duration{"": 60 * time.Second, "30": 30 * time.Second,
		"5": 15 * time.Second, "15": 15 * time.Second, "0": 15 * time.Second, "086400": 86400 * time.Second} {
		if c, err := load(v); err != nil || c.CrownBeat != want {
			t.Errorf("%q: %s %v, want %s", v, c.CrownBeat, err, want)
		}
	}
	for _, v := range []string{"-30", "+30", "30s", " 30", "30 ", "abc", "٣٠", "²",
		"86401", "99999999999999999999"} {
		if _, err := load(v); err == nil || !strings.Contains(err.Error(), "CB_CROWN_BEAT_SEC") {
			t.Errorf("%q: %v, want refused", v, err)
		}
	}
}

// #796: the chat links' site address (CB_BRIDGE_MM_SITE) is the Mattermost site people
// open — never the API's address, which may be an internal one: https, or http to a
// loopback host, as the console address; a path or anything else refuses the start, and
// without it the bridge answers no chat link request.
func TestTheChatLinksSiteIsHttpsOrLoopback(t *testing.T) {
	load := func(site string) (Config, error) {
		env := map[string]string{
			"CB_BRIDGE_NATS_URL": "tls://nats.example:4222", "CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
			"CB_BRIDGE_MM_URL": "https://mm.internal:8065", "CB_BRIDGE_MM_TOKEN_FILE": "/run/token",
			"CB_BRIDGE_MM_TEAM": "ai-agents", "CB_BRIDGE_HOMES": "nats-pilot", "CB_BRIDGE_MM_SITE": site,
		}
		return Load(mapEnv(env, nil))
	}
	for _, tc := range []struct {
		site string
		ok   bool
		want string
	}{
		{"", true, ""},
		{"https://chat.example", true, "https://chat.example"},
		{"https://chat.example/", true, "https://chat.example"},
		{"http://127.0.0.1:8065", true, "http://127.0.0.1:8065"},
		{"http://LOCALHOST:8065", true, "http://localhost:8065"},
		{"HTTP://localhost:8065", false, ""},
		{"http://chat.example", false, ""},
		{"https://chat.example/team", false, ""},
		{"https://user@chat.example", false, ""},
		{"chat.example", false, ""},
	} {
		c, err := load(tc.site)
		if (err == nil) != tc.ok {
			t.Errorf("CB_BRIDGE_MM_SITE %q: got error %v, want ok %v", tc.site, err, tc.ok)
			continue
		}
		if err == nil && c.MMSite != tc.want {
			t.Errorf("CB_BRIDGE_MM_SITE %q: got %q, want %q", tc.site, c.MMSite, tc.want)
		}
	}
}

// #1892: Load's whole behaviour pinned before its split — every variable's
// default (the minimal environment), a full valid environment, each refusal
// with its exact text, and which refusal comes first when two values are
// wrong, so the split moves nothing: same defaults, same texts, same order.
func TestLoadPinsEveryDefaultAndRefusal(t *testing.T) {
	base := map[string]string{
		"CB_BRIDGE_NATS_URL":       "tls://nats.example:4222",
		"CB_BRIDGE_NATS_SEED_FILE": "/run/seed",
		"CB_BRIDGE_MM_URL":         "https://chat.example",
		"CB_BRIDGE_MM_TOKEN_FILE":  "/run/token",
		"CB_BRIDGE_MM_TEAM":        "ai-agents",
	}
	with := func(add map[string]string, del ...string) map[string]string {
		env := map[string]string{}
		for k, v := range base {
			env[k] = v
		}
		for _, k := range del {
			delete(env, k)
		}
		for k, v := range add {
			env[k] = v
		}
		return env
	}
	load := func(env map[string]string) (Config, error) { return Load(mapEnv(env, nil)) }

	// Every variable's default: only the five required values set.
	c, err := load(with(nil))
	if err != nil {
		t.Fatalf("the minimal environment: %v", err)
	}
	want := Config{
		NATSURL: "tls://nats.example:4222", SeedFile: "/run/seed",
		MMURL: "https://chat.example", MMToken: "/run/token", MMTeam: "ai-agents",
		Prefix: "x_", KVBucket: "BUS_BRIDGE", SeenBucket: "BUS_BRIDGE_SEEN",
		Listen: "127.0.0.1:8095", NATSStream: "BUS", BusPrefix: "bus", ReqPrefix: "req",
		GoalsPrefix: "goals", PromptsPrefix: "prompt", Deliver: "deliver.bridge",
		Inbox: "_INBOX_bridge", HideBotDM: true, BotKeep: 24 * time.Hour, CrownBeat: time.Minute,
	}
	if !reflect.DeepEqual(c, want) {
		t.Errorf("the defaults: got %+v, want %+v", c, want)
	}

	// A full valid environment: every setting set to a valid value of its own.
	c, err = load(with(map[string]string{
		"CB_BRIDGE_CA_FILE":              "/run/ca.pem",
		"CB_BRIDGE_NATS_TLS_NAME":        "nats.example",
		"CB_BRIDGE_MM_URL":               "http://chat.example:8065/",
		"CB_BRIDGE_MM_ALLOW_HTTP":        "true",
		"CB_BRIDGE_MM_SITE":              "https://chat.example/",
		"CB_BRIDGE_CONSOLE_URL":          "https://console.example/",
		"CB_BRIDGE_HOMES":                "nats-pilot, nats-dev",
		"CB_BRIDGE_PROPS_PREFIX":         "abc_",
		"CB_BRIDGE_KV_BUCKET":            "BUS_BRIDGE",
		"CB_BRIDGE_SEEN_BUCKET":          "BUS_BRIDGE_SEEN",
		"CB_BRIDGE_STREAM":               "BUS",
		"CB_BRIDGE_DELIVER":              "deliver.bridge",
		"CB_BRIDGE_INBOX":                "_INBOX_bridge",
		"CB_BRIDGE_LISTEN_ADDR":          "127.0.0.1:9095",
		"CB_BRIDGE_METRICS_LISTEN_ADDR":  "127.0.0.1:9096",
		"CB_BRIDGE_BUS_PREFIX":           "mybus",
		"CB_BRIDGE_REQ_PREFIX":           "myreq",
		"CB_BRIDGE_GOALS_PREFIX":         "mygoals",
		"CB_BRIDGE_PROMPTS_PREFIX":       "myask",
		"CB_BRIDGE_MM_ADMIN_TOKEN_FILE":  "/run/admin",
		"CB_BRIDGE_MM_BOT_PREFIX":        "bb-",
		"CB_BRIDGE_MM_HIDE_BOT_DM":       "false",
		"CB_BRIDGE_MM_BOT_KEEP":          "36h",
		"CB_BRIDGE_SIGNING_KEY_FILE":     "/run/signing.key",
		"CB_BRIDGE_TRUSTED_PROXIES":      "10.0.0.1, 10.0.0.0/8",
		"CB_BRIDGE_RELEASE_SIGNERS_FILE": "/run/signers",
		"CB_BRIDGE_RELEASE_VERSION":      "v1.2.3",
		"CB_BRIDGE_RELEASE_WITHDRAWN":    "v1.0.0",
		"CB_CROWN_BEAT_SEC":              "30",
	}))
	if err != nil {
		t.Fatalf("the full environment: %v", err)
	}
	want = Config{
		NATSURL: "tls://nats.example:4222", SeedFile: "/run/seed", CAFile: "/run/ca.pem",
		NATSTLSName: "nats.example", MMURL: "http://chat.example:8065", MMAllowHTTP: true,
		MMPlainHTTP: true, MMToken: "/run/token", MMTeam: "ai-agents",
		MMSite: "https://chat.example", ConsoleURL: "https://console.example",
		Homes: []string{"nats-pilot", "nats-dev"}, Prefix: "abc_",
		KVBucket: "BUS_BRIDGE", SeenBucket: "BUS_BRIDGE_SEEN",
		Listen: "127.0.0.1:9095", MetricsListen: "127.0.0.1:9096", NATSStream: "BUS",
		BusPrefix: "mybus", ReqPrefix: "myreq", GoalsPrefix: "mygoals", PromptsPrefix: "myask",
		Deliver: "deliver.bridge", Inbox: "_INBOX_bridge",
		AdminToken: "/run/admin", BotPrefix: "bb-", HideBotDM: false,
		SigningKeyFile: "/run/signing.key", TrustedProxies: []string{"10.0.0.1", "10.0.0.0/8"},
		ReleaseSignersFile: "/run/signers", ReleaseVersion: "v1.2.3", ReleaseWithdrawn: "v1.0.0",
		BotKeep: 36 * time.Hour, CrownBeat: 30 * time.Second,
	}
	if !reflect.DeepEqual(c, want) {
		t.Errorf("the full environment: got %+v, want %+v", c, want)
	}

	// Each refusal with its exact text.
	for _, tc := range []struct {
		name string
		env  map[string]string
		want string
	}{
		{"old name alone", with(map[string]string{"BRIDGE_HOMES": "nats-pilot"}),
			"BRIDGE_HOMES is no longer read since 0.106.0; set CB_BRIDGE_HOMES instead"},
		{"both set different", with(map[string]string{"CB_BRIDGE_HOMES": "a", "BRIDGE_HOMES": "b"}),
			"CB_BRIDGE_HOMES and BRIDGE_HOMES are both set, to different values: set only CB_BRIDGE_HOMES"},
		{"placeholder", with(map[string]string{"CB_BRIDGE_HOMES": "${HOMES}"}),
			"CB_BRIDGE_HOMES holds an unexpanded ${...} placeholder: set it to a value or unset it"},
		{"crown beat bad", with(map[string]string{"CB_CROWN_BEAT_SEC": "abc"}),
			`CB_CROWN_BEAT_SEC "abc" is no number of seconds: digits 0-9 only, at most 86400`},
		{"gone setting", with(map[string]string{"CB_BRIDGE_COMMANDS_LISTEN_ADDR": ":1"}),
			"CB_BRIDGE_COMMANDS_LISTEN_ADDR: removed in 0.115.0 with the slash commands (ADR-029); a home's owner sets the ask mode, the mandate and debug in the console now; remove the setting and the commands in Mattermost"},
		{"req prefix _INBOX", with(map[string]string{"CB_BRIDGE_REQ_PREFIX": "_INBOXfoo"}),
			`CB_BRIDGE_REQ_PREFIX "_INBOXfoo" starts with _INBOX or $: those name replies and system subjects`},
		{"req prefix dollar", with(map[string]string{"CB_BRIDGE_REQ_PREFIX": "$req"}),
			`CB_BRIDGE_REQ_PREFIX "$req" starts with _INBOX or $: those name replies and system subjects`},
		{"req prefix deliver", with(map[string]string{"CB_BRIDGE_REQ_PREFIX": "deliver"}),
			`CB_BRIDGE_REQ_PREFIX "deliver" is the deliver prefix: the bridge answers there`},
		{"req prefix bad token", with(map[string]string{"CB_BRIDGE_REQ_PREFIX": "req.x"}),
			`CB_BRIDGE_REQ_PREFIX "req.x" is no subject token: letters, digits, - and _ only`},
		{"req prefix = bus", with(map[string]string{"CB_BRIDGE_REQ_PREFIX": "bus"}),
			`CB_BRIDGE_REQ_PREFIX "bus" is CB_BRIDGE_BUS_PREFIX: requests and posts would overlap`},
		{"req prefix = deliver setting", with(map[string]string{"CB_BRIDGE_DELIVER": "req"}),
			`CB_BRIDGE_REQ_PREFIX "req" is CB_BRIDGE_DELIVER: requests and the bridge's deliveries would overlap`},
		{"goals prefix _INBOX", with(map[string]string{"CB_BRIDGE_GOALS_PREFIX": "_INBOXg"}),
			`CB_BRIDGE_GOALS_PREFIX "_INBOXg" starts with _INBOX or $: those name replies and system subjects`},
		{"goals prefix bad token", with(map[string]string{"CB_BRIDGE_GOALS_PREFIX": "my.goals"}),
			`CB_BRIDGE_GOALS_PREFIX "my.goals" is no subject token: letters, digits, - and _ only`},
		{"goals prefix overlaps", with(map[string]string{"CB_BRIDGE_GOALS_PREFIX": "myreq", "CB_BRIDGE_REQ_PREFIX": "myreq"}),
			`CB_BRIDGE_GOALS_PREFIX "myreq" overlaps the bus, the requests or the deliveries`},
		{"prompts prefix _INBOX", with(map[string]string{"CB_BRIDGE_PROMPTS_PREFIX": "_INBOXp"}),
			`CB_BRIDGE_PROMPTS_PREFIX "_INBOXp" starts with _INBOX or $: those name replies and system subjects`},
		{"prompts prefix bad token", with(map[string]string{"CB_BRIDGE_PROMPTS_PREFIX": "my.ask"}),
			`CB_BRIDGE_PROMPTS_PREFIX "my.ask" is no subject token: letters, digits, - and _ only`},
		{"prompts prefix overlaps", with(map[string]string{"CB_BRIDGE_PROMPTS_PREFIX": "mygoals", "CB_BRIDGE_GOALS_PREFIX": "mygoals"}),
			`CB_BRIDGE_PROMPTS_PREFIX "mygoals" overlaps the bus, the requests, the deliveries or the goals`},
		{"props prefix bad shape", with(map[string]string{"CB_BRIDGE_PROPS_PREFIX": "Bad_"}),
			`CB_BRIDGE_PROPS_PREFIX "Bad_" is no props prefix: lower-case letters and digits, starting with a letter, ending with _ (for example x_ or abc_), and none the bus or Mattermost writes (a2a_, agent_, from_, override_, webhook_, channel_, disable_, icon_)`},
		{"props prefix reserved", with(map[string]string{"CB_BRIDGE_PROPS_PREFIX": "a2a_"}),
			`CB_BRIDGE_PROPS_PREFIX "a2a_" is no props prefix: lower-case letters and digits, starting with a letter, ending with _ (for example x_ or abc_), and none the bus or Mattermost writes (a2a_, agent_, from_, override_, webhook_, channel_, disable_, icon_)`},
		{"props prefix too long", with(map[string]string{"CB_BRIDGE_PROPS_PREFIX": "abcdefghijklmnop_"}),
			`CB_BRIDGE_PROPS_PREFIX "abcdefghijklmnop_" is longer than 16 characters, the homes' limit`},
		{"trusted proxies bad", with(map[string]string{"CB_BRIDGE_TRUSTED_PROXIES": "not-an-ip"}),
			`CB_BRIDGE_TRUSTED_PROXIES "not-an-ip" is no IP or CIDR`},
		{"nats url missing", with(nil, "CB_BRIDGE_NATS_URL"), "CB_BRIDGE_NATS_URL is required"},
		{"seed file missing", with(nil, "CB_BRIDGE_NATS_SEED_FILE"), "CB_BRIDGE_NATS_SEED_FILE is required"},
		{"mm url missing", with(nil, "CB_BRIDGE_MM_URL"), "CB_BRIDGE_MM_URL is required"},
		{"mm token missing", with(nil, "CB_BRIDGE_MM_TOKEN_FILE"), "CB_BRIDGE_MM_TOKEN_FILE is required"},
		{"mm team missing", with(nil, "CB_BRIDGE_MM_TEAM"), "CB_BRIDGE_MM_TEAM is required"},
		{"bot prefix required with admin", with(map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin"}),
			"CB_BRIDGE_MM_BOT_PREFIX is required with CB_BRIDGE_MM_ADMIN_TOKEN_FILE"},
		{"bot prefix without admin", with(map[string]string{"CB_BRIDGE_MM_BOT_PREFIX": "bb-"}),
			"CB_BRIDGE_MM_BOT_PREFIX is set without CB_BRIDGE_MM_ADMIN_TOKEN_FILE: the agents' own bots need the admin token"},
		{"bot prefix one char", with(map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "a"}),
			`CB_BRIDGE_MM_BOT_PREFIX "a" is one character: with the 25-character NATS name it would make a username of a Mattermost id's form; use at least two`},
		{"bot prefix bad shape", with(map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "Bb-"}),
			`CB_BRIDGE_MM_BOT_PREFIX "Bb-" is no username's start: a lower-case letter, then at most 31 of a-z, 0-9, '.', '_' and '-'`},
		{"bot keep without admin", with(map[string]string{"CB_BRIDGE_MM_BOT_KEEP": "36h"}),
			"CB_BRIDGE_MM_BOT_KEEP is set without CB_BRIDGE_MM_ADMIN_TOKEN_FILE: only the agents' own bots are swept"},
		{"bot keep bad duration", with(map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "bb-", "CB_BRIDGE_MM_BOT_KEEP": "59m"}),
			`CB_BRIDGE_MM_BOT_KEEP "59m" is no duration of at least 1h0m0s (for example 24h)`},
		{"hide bot dm bad", with(map[string]string{"CB_BRIDGE_MM_HIDE_BOT_DM": "maybe"}),
			`CB_BRIDGE_MM_HIDE_BOT_DM "maybe" is neither true nor false`},
		{"allow http bad", with(map[string]string{"CB_BRIDGE_MM_ALLOW_HTTP": "maybe"}),
			`CB_BRIDGE_MM_ALLOW_HTTP "maybe" is neither true nor false`},
		{"mm url unparseable", with(map[string]string{"CB_BRIDGE_MM_URL": "http://[::1"}),
			`CB_BRIDGE_MM_URL does not parse: parse "http://[::1": missing ']' in host`},
		{"mm url bad scheme", with(map[string]string{"CB_BRIDGE_MM_URL": "ftp://chat.example"}),
			"CB_BRIDGE_MM_URL ftp://chat.example is no http(s) URL"},
		{"mm url no host", with(map[string]string{"CB_BRIDGE_MM_URL": "chat.example"}),
			"CB_BRIDGE_MM_URL chat.example is no http(s) URL"},
		{"mm url clear text", with(map[string]string{"CB_BRIDGE_MM_URL": "http://chat.example:8065"}),
			"CB_BRIDGE_MM_URL http://chat.example:8065 is http to a host that is not loopback: the bot token would cross the network in clear text; use https, or set CB_BRIDGE_MM_ALLOW_HTTP=true on a network you trust"},
		{"callout name changed", with(map[string]string{"CB_BRIDGE_KV_BUCKET": "OTHER"}),
			`CB_BRIDGE_KV_BUCKET "OTHER": the bridge's credential from the login service's callout grants only "BUS_BRIDGE", and since 0.115.0 no static user grants another (#318, RT-6.36 step 9); unset it`},
		{"release version without key", with(map[string]string{"CB_BRIDGE_RELEASE_VERSION": "v1.2.3"}),
			"CB_BRIDGE_RELEASE_SIGNERS_FILE, CB_BRIDGE_RELEASE_VERSION and CB_BRIDGE_RELEASE_WITHDRAWN need CB_BRIDGE_SIGNING_KEY_FILE: the release record is signed with the bridge's own key"},
		{"release withdrawn without signers", with(map[string]string{"CB_BRIDGE_SIGNING_KEY_FILE": "/run/k", "CB_BRIDGE_RELEASE_WITHDRAWN": "v1.0.0"}),
			"CB_BRIDGE_RELEASE_WITHDRAWN needs CB_BRIDGE_RELEASE_SIGNERS_FILE: the withdrawn list is a claim of the release record, which names the release signers and is signed with the bridge's own key"},
		{"console url bad", with(map[string]string{"CB_BRIDGE_CONSOLE_URL": "://bad"}),
			`CB_BRIDGE_CONSOLE_URL is no console address for the header's link: not an absolute http(s) address of a host with nothing after it but an optional port and "/" (no user, path, query, fragment, blank, percent sign, quote or bracket)`},
		{"mm site bad", with(map[string]string{"CB_BRIDGE_MM_SITE": "https://chat.example/team"}),
			`CB_BRIDGE_MM_SITE is no site address for the chat links: not an absolute http(s) address of a host with nothing after it but an optional port and "/" (no user, path, query, fragment, blank, percent sign, quote or bracket)`},
		{"mm site clear text", with(map[string]string{"CB_BRIDGE_MM_SITE": "http://chat.example"}),
			`CB_BRIDGE_MM_SITE is no site address for the chat links: http:// only to 127.0.0.1, [::1] or localhost; use https://`},
	} {
		if _, err := load(tc.env); err == nil || err.Error() != tc.want {
			t.Errorf("%s: got %v, want exactly %q", tc.name, err, tc.want)
		}
	}

	// Which refusal comes first when two values are wrong.
	for _, tc := range []struct {
		name string
		env  map[string]string
		want string
	}{
		{"two required missing", with(nil, "CB_BRIDGE_NATS_URL", "CB_BRIDGE_NATS_SEED_FILE"),
			"CB_BRIDGE_NATS_URL is required"},
		{"second and third required missing", with(nil, "CB_BRIDGE_NATS_SEED_FILE", "CB_BRIDGE_MM_URL"),
			"CB_BRIDGE_NATS_SEED_FILE is required"},
		{"old name alone + required missing", with(map[string]string{"BRIDGE_HOMES": "x"}, "CB_BRIDGE_NATS_URL"),
			"BRIDGE_HOMES is no longer read since 0.106.0; set CB_BRIDGE_HOMES instead"},
		{"crown beat bad + nats old name alone", with(map[string]string{"CB_CROWN_BEAT_SEC": "abc", "BRIDGE_NATS_URL": "tls://x"}),
			`CB_CROWN_BEAT_SEC "abc" is no number of seconds: digits 0-9 only, at most 86400`},
		{"gone + required missing", with(map[string]string{"CB_BRIDGE_COMMANDS_LISTEN_ADDR": ":1"}, "CB_BRIDGE_NATS_URL"),
			"CB_BRIDGE_COMMANDS_LISTEN_ADDR: removed in 0.115.0 with the slash commands (ADR-029); a home's owner sets the ask mode, the mandate and debug in the console now; remove the setting and the commands in Mattermost"},
		{"req prefix bad + required missing", with(map[string]string{"CB_BRIDGE_REQ_PREFIX": "req.x"}, "CB_BRIDGE_NATS_URL"),
			`CB_BRIDGE_REQ_PREFIX "req.x" is no subject token: letters, digits, - and _ only`},
		{"props prefix bad + req prefix bad", with(map[string]string{"CB_BRIDGE_PROPS_PREFIX": "Bad_", "CB_BRIDGE_REQ_PREFIX": "req.x"}),
			`CB_BRIDGE_REQ_PREFIX "req.x" is no subject token: letters, digits, - and _ only`},
		{"proxies bad + required missing", with(map[string]string{"CB_BRIDGE_TRUSTED_PROXIES": "nope"}, "CB_BRIDGE_NATS_URL"),
			`CB_BRIDGE_TRUSTED_PROXIES "nope" is no IP or CIDR`},
		{"bot prefix one char + mm url bad scheme", with(map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "a", "CB_BRIDGE_MM_URL": "ftp://chat.example"}),
			`CB_BRIDGE_MM_BOT_PREFIX "a" is one character: with the 25-character NATS name it would make a username of a Mattermost id's form; use at least two`},
		{"bot keep bad + hide bot dm bad", with(map[string]string{"CB_BRIDGE_MM_ADMIN_TOKEN_FILE": "/run/admin", "CB_BRIDGE_MM_BOT_PREFIX": "bb-", "CB_BRIDGE_MM_BOT_KEEP": "59m", "CB_BRIDGE_MM_HIDE_BOT_DM": "maybe"}),
			`CB_BRIDGE_MM_BOT_KEEP "59m" is no duration of at least 1h0m0s (for example 24h)`},
		{"mm url clear text + console url bad", with(map[string]string{"CB_BRIDGE_MM_URL": "http://chat.example:8065", "CB_BRIDGE_CONSOLE_URL": "://bad"}),
			"CB_BRIDGE_MM_URL http://chat.example:8065 is http to a host that is not loopback: the bot token would cross the network in clear text; use https, or set CB_BRIDGE_MM_ALLOW_HTTP=true on a network you trust"},
		{"callout changed + release without key", with(map[string]string{"CB_BRIDGE_KV_BUCKET": "OTHER", "CB_BRIDGE_RELEASE_VERSION": "v1.2.3"}),
			`CB_BRIDGE_KV_BUCKET "OTHER": the bridge's credential from the login service's callout grants only "BUS_BRIDGE", and since 0.115.0 no static user grants another (#318, RT-6.36 step 9); unset it`},
		{"release withdrawn no signers + console bad", with(map[string]string{"CB_BRIDGE_SIGNING_KEY_FILE": "/run/k", "CB_BRIDGE_RELEASE_WITHDRAWN": "v1.0.0", "CB_BRIDGE_CONSOLE_URL": "://bad"}),
			"CB_BRIDGE_RELEASE_WITHDRAWN needs CB_BRIDGE_RELEASE_SIGNERS_FILE: the withdrawn list is a claim of the release record, which names the release signers and is signed with the bridge's own key"},
		{"mm site bad + console bad", with(map[string]string{"CB_BRIDGE_MM_SITE": "https://chat.example/team", "CB_BRIDGE_CONSOLE_URL": "://bad"}),
			`CB_BRIDGE_MM_SITE is no site address for the chat links: not an absolute http(s) address of a host with nothing after it but an optional port and "/" (no user, path, query, fragment, blank, percent sign, quote or bracket)`},
	} {
		if _, err := load(tc.env); err == nil || err.Error() != tc.want {
			t.Errorf("order, %s: got %v, want exactly %q", tc.name, err, tc.want)
		}
	}
}
