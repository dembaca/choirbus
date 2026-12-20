package callout

import (
	"log/slog"
	"net/netip"
	"reflect"
	"strconv"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/theft"
)

// sameNetService is a Service with these gateways and same-network groups
// (CB_AUTH_CALLOUT_GATEWAYS, CB_AUTH_CALLOUT_SAME_NETWORKS) and the real guard.
func sameNetService(t *testing.T, gateways, groups string) *Service {
	t.Helper()
	gw, err := ParseGateways(gateways)
	if err != nil {
		t.Fatal(err)
	}
	gs, err := ParseSameNetworks(groups, gw)
	if err != nil {
		t.Fatal(err)
	}
	s := &Service{cfg: Config{SameNetworks: gs}, limit: newSources(Limit{Gateways: gw}, slog.New(slog.DiscardHandler))}
	s.SetWatcher(&theft.Guard{Log: slog.New(slog.DiscardHandler)})
	return s
}

// ADR-033 point 7, amended 2026-12-19 (RT-6.34): a session that alternates between the
// lab's public address and its LAN behind a hairpin NAT, or between a VPN, a LAN and a
// public address, is one network when a group names them; without the group the same
// is a copy, as before.
func TestASameNetworkGroupIsNoCopy(t *testing.T) {
	lab := []string{"10.7.3.4:1", "203.0.113.135:2", "10.7.3.9:3", "203.0.113.135:4"}
	dgi := append(lab, "[2001:db8:1::5]:6", "10.7.3.4:7", "[2001:db8:2::9]:8")
	run := func(s *Service, addrs []string) (last watch) {
		for _, a := range addrs {
			last = s.watchTheft("UAHOST", "sess-1", a)
		}
		return last
	}
	if w := run(sameNetService(t, "", "10.7.0.0/16, 203.0.113.135; 192.0.2.0/24"), lab); w.session != theft.Same || w.host != theft.Same {
		t.Fatalf("hairpin NAT in one group: session %v, host %v, want both the same", w.session, w.host)
	}
	if w := run(sameNetService(t, "", "10.7.0.0/16,203.0.113.135,2001:db8::/32"), dgi); w.session != theft.Same {
		t.Fatalf("VPN, LAN and public in one group: %v, want the same network", w.session)
	}
	if w := run(sameNetService(t, "", ""), lab); w.session != theft.Copied {
		t.Fatalf("without groups: %v, want the session copied", w.session)
	}
}

// A move out of the group stays a move, and alternating between the group and an
// address outside it stays a copy: the group narrows nothing else.
func TestAGroupHidesOnlyItsOwnMoves(t *testing.T) {
	s := sameNetService(t, "", "10.7.0.0/16,203.0.113.135")
	var last watch
	for i, a := range []string{"10.7.3.4:1", "203.0.113.135:2", "198.51.100.7:3"} {
		last = s.watchTheft("UAHOST", "sess-1", a)
		if i == 1 && last.session != theft.Same {
			t.Fatalf("within the group: %v", last.session)
		}
	}
	if last.session != theft.Moved {
		t.Fatalf("out of the group: %v, want moved", last.session)
	}
	for _, a := range []string{"10.7.3.4:4", "198.51.100.7:5"} {
		last = s.watchTheft("UAHOST", "sess-1", a)
	}
	if last.session != theft.Copied {
		t.Fatalf("alternating with an outside network: %v, want copied", last.session)
	}
}

// An address in a group counts as the group; a gateway apart from the groups and an
// address in neither count as before.
func TestTheNetworkOfAGroup(t *testing.T) {
	s := sameNetService(t, "172.12.0.0/14, 10.9.8.7", "10.7.0.0/16,203.0.113.135;172.16.0.0/14,192.0.2.0/24")
	for in, want := range map[string]string{
		"10.7.1.1:1":             "same-network group 1 (10.7.0.0/16)",
		"203.0.113.135":          "same-network group 1 (10.7.0.0/16)",
		"[::ffff:203.0.113.135]": "same-network group 1 (10.7.0.0/16)",
		"203.0.113.136:1":        "203.0.113.0/24",
		"172.13.0.1:1":           "gateway 172.12.0.0/14",
		"172.17.0.1:1":           "same-network group 2 (172.16.0.0/14)",
		"192.0.2.9":              "same-network group 2 (172.16.0.0/14)",
		"10.9.8.7:1":             "gateway 10.9.8.7/32",
		"nats.example":           "nats.example",
	} {
		if got := s.network(in); got != want {
			t.Errorf("network(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestParseSameNetworks(t *testing.T) {
	gs, err := ParseSameNetworks(" 10.7.0.0/16 , 203.0.113.135 ;; 2001:db8::/48,, ; ", nil)
	if err != nil {
		t.Fatal(err)
	}
	want := SameNetworks{
		{netip.MustParsePrefix("10.7.0.0/16"), netip.MustParsePrefix("203.0.113.135/32")},
		{netip.MustParsePrefix("2001:db8::/48")},
	}
	if !reflect.DeepEqual(gs, want) {
		t.Fatalf("%v, want %v", gs, want)
	}
}

// Empty means no group; a prefix is masked to its network.
func TestParseSameNetworksEmptyAndMasked(t *testing.T) {
	if gs, err := ParseSameNetworks("", nil); err != nil {
		t.Fatal(err)
	} else if gs != nil {
		t.Fatalf("empty: %v", gs)
	}
	gs, _ := ParseSameNetworks("10.7.3.9/16", nil)
	if want := (SameNetworks{{netip.MustParsePrefix("10.7.0.0/16")}}); !reflect.DeepEqual(gs, want) {
		t.Fatalf("not masked: %v", gs)
	}
}

// Every wrong value refuses the start with a reason, never skipped.
func TestBadSameNetworksAreRefused(t *testing.T) {
	many := func(n int, sep string, f func(i int) string) string {
		var parts []string
		for i := range n {
			parts = append(parts, f(i))
		}
		return strings.Join(parts, sep)
	}
	for name, c := range map[string]struct{ groups, gateways, says string }{
		"a name":                {"10.7.0.0/16,gw.example.org", "", "no IP address"},
		"a port":                {"10.0.0.1:443", "", "no IP address"},
		"a zone":                {"fe80::1%eth0", "", "no IP address"},
		"IPv4 in IPv6":          {"::ffff:10.0.0.0/104", "", "IPv4 form"},
		"IPv4 wider than /8":    {"10.0.0.0/7", "", "wider than /8"},
		"everything":            {"0.0.0.0/0", "", "wider than /8"},
		"IPv6 wider than /32":   {"2001::/16", "", "wider than /32"},
		"two groups overlap":    {"10.7.0.0/16;10.7.1.0/24,192.0.2.1", "", "groups 1 and 2 overlap"},
		"one address twice":     {"192.0.2.1;192.0.2.1", "", "overlap"},
		"a gateway in part":     {"10.7.1.0/24", "10.7.0.0/16", "overlaps the gateway"},
		"a gateway inside":      {"10.7.0.0/16", "10.7.1.0/24", "overlaps the gateway"},
		"too many groups":       {many(MaxSameNetworkGroups+1, ";", func(i int) string { return "10." + strconv.Itoa(i) + ".0.0/16" }), "", "groups, at most"},
		"too many in one group": {many(MaxSameNetworkPrefixes+1, ",", func(i int) string { return "10." + strconv.Itoa(i) + ".0.0/16" }), "", "prefixes, at most"},
	} {
		gw, err := ParseGateways(c.gateways)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := ParseSameNetworks(c.groups, gw); err == nil || !strings.Contains(err.Error(), c.says) {
			t.Errorf("%s: %v, want an error saying %q", name, err, c.says)
		}
	}
	// A gateway apart from all groups is fine, and so are the widest prefixes allowed.
	g, _ := ParseGateways("10.8.0.0/16")
	if _, err := ParseSameNetworks("10.7.0.0/16,192.0.2.1", g); err != nil {
		t.Errorf("a gateway apart: %v", err)
	}
	for _, widest := range []string{"10.0.0.0/8", "2001:db8::/32"} {
		if _, err := ParseSameNetworks(widest, nil); err != nil {
			t.Errorf("%s: %v", widest, err)
		}
	}
}

// The check New runs refuses groups set in a Config that did not come through the parser.
func TestTheCheckRefusesOverlapsWithoutTheParser(t *testing.T) {
	g := SameNetworks{{netip.MustParsePrefix("10.7.0.0/16")}, {netip.MustParsePrefix("10.7.1.0/24")}}
	if err := g.check(nil); err == nil {
		t.Fatal("overlapping groups passed")
	}
	for _, p := range []string{"0.0.0.0/0", "::/0", "10.7.1.1/16", "::ffff:10.0.0.0/104"} {
		g := SameNetworks{{netip.MustParsePrefix(p)}}
		if err := g.check(nil); err == nil {
			t.Errorf("%s passed the check", p)
		}
	}
	if err := (SameNetworks{{netip.Prefix{}}}).check(nil); err == nil {
		t.Error("an invalid prefix passed the check")
	}
}
