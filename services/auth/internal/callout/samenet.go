package callout

import (
	"fmt"
	"net/netip"
	"strings"
)

// Same-network groups (CB_AUTH_CALLOUT_SAME_NETWORKS, ADR-033 point 7, amended
// 2026-12-19): prefixes an operator knows to be one network for the watch against a
// stolen token, such as a lab's public address and its LAN behind a hairpin NAT, or a
// company's VPN, LAN and public addresses. An address in a group counts as that group
// for the theft guard, so a change within it is neither moved nor copied. The limit per
// source is not touched: it keeps counting by address (limit.go).

// The bounds of CB_AUTH_CALLOUT_SAME_NETWORKS.
const (
	MaxSameNetworkGroups   = 16 // groups
	MaxSameNetworkPrefixes = 16 // prefixes in one group
	// The widest prefix a group may hold: a wider one would hide a move across a
	// large part of the Internet from the guard.
	MinSameNetworkBits4 = 8
	MinSameNetworkBits6 = 32
)

// SameNetwork is one group: its prefixes count as one network.
type SameNetwork []netip.Prefix

// SameNetworks are the configured groups, in the order of the setting.
type SameNetworks []SameNetwork

// ParseSameNetworks reads CB_AUTH_CALLOUT_SAME_NETWORKS: groups separated by `;`,
// each a comma-separated list of IP addresses and CIDR prefixes, for example
// `10.7.0.0/16,203.0.113.135/32;192.0.2.0/24,2001:db8::/48`. Blanks around an entry
// and empty entries and groups are skipped; any other wrong entry is an error, never
// skipped. gateways are CB_AUTH_CALLOUT_GATEWAYS, checked against the groups.
func ParseSameNetworks(v string, gateways []netip.Prefix) (SameNetworks, error) {
	var out SameNetworks
	for raw := range strings.SplitSeq(v, ";") {
		g, err := parseSameNetwork(raw)
		if err != nil {
			return nil, fmt.Errorf("group %d: %w", len(out)+1, err)
		}
		if len(g) > 0 {
			out = append(out, g)
		}
	}
	return out, out.check(gateways)
}

func parseSameNetwork(v string) (SameNetwork, error) {
	var g SameNetwork
	for raw := range strings.SplitSeq(v, ",") {
		raw = strings.TrimSpace(raw)
		if raw == "" {
			continue
		}
		p, err := samePrefix(raw)
		if err != nil {
			return nil, err
		}
		g = append(g, p)
	}
	return g, nil
}

// samePrefix is one entry: a prefix, or an address as its /32 or /128.
func samePrefix(raw string) (netip.Prefix, error) {
	p, err := netip.ParsePrefix(raw)
	if err != nil {
		a, aerr := netip.ParseAddr(raw)
		if aerr != nil || a.Zone() != "" {
			return netip.Prefix{}, fmt.Errorf("%q is no IP address or CIDR prefix", raw)
		}
		p = netip.PrefixFrom(a, a.BitLen())
	}
	if err := checkPrefix(p, raw); err != nil {
		return netip.Prefix{}, err
	}
	return p.Masked(), nil
}

// checkPrefix holds one prefix to the bounds: valid, in its IPv4 form for IPv4, and no
// wider than /8 or /32. raw is how the setting wrote it, for the error.
func checkPrefix(p netip.Prefix, raw string) error {
	if !p.IsValid() {
		return fmt.Errorf("%q is no IP address or CIDR prefix", raw)
	}
	if p.Addr().Is4In6() {
		return fmt.Errorf("%q: write an IPv4 network in its IPv4 form", raw)
	}
	widest := MinSameNetworkBits6
	if p.Addr().Is4() {
		widest = MinSameNetworkBits4
	}
	if p.Bits() < widest {
		return fmt.Errorf("%q is wider than /%d", raw, widest)
	}
	return nil
}

// check holds the bounds, also for groups set in a Config without the parser, and
// refuses what would be ambiguous or blind: a prefix in two groups (overlapping), and a
// group that overlaps a gateway prefix at all. Behind a gateway every client has the
// gateway's address, so a group holding it would count a thief there as the owner's
// network; a gateway prefix stays a network of its own, apart from all groups.
func (gs SameNetworks) check(gateways []netip.Prefix) error {
	if len(gs) > MaxSameNetworkGroups {
		return fmt.Errorf("%d groups, at most %d", len(gs), MaxSameNetworkGroups)
	}
	for i, g := range gs {
		if len(g) > MaxSameNetworkPrefixes {
			return fmt.Errorf("group %d: %d prefixes, at most %d", i+1, len(g), MaxSameNetworkPrefixes)
		}
		if err := g.bounds(i); err != nil {
			return err
		}
		if err := gs.apart(i); err != nil {
			return err
		}
		if err := g.withGateways(i, gateways); err != nil {
			return err
		}
	}
	return nil
}

// apart says whether group i overlaps a later group.
func (gs SameNetworks) apart(i int) error {
	for j := i + 1; j < len(gs); j++ {
		if p, q, ok := gs[i].overlap(gs[j]); ok {
			return fmt.Errorf("groups %d and %d overlap (%s, %s): an address may be in one group only", i+1, j+1, p, q)
		}
	}
	return nil
}

// overlap returns the first pair of prefixes of g and h that overlap.
func (g SameNetwork) overlap(h SameNetwork) (netip.Prefix, netip.Prefix, bool) {
	for _, p := range g {
		for _, q := range h {
			if p.Overlaps(q) {
				return p, q, true
			}
		}
	}
	return netip.Prefix{}, netip.Prefix{}, false
}

// bounds checks each prefix of group i as the parser does, and that it is masked.
func (g SameNetwork) bounds(i int) error {
	for _, p := range g {
		if err := checkPrefix(p, p.String()); err != nil {
			return fmt.Errorf("group %d: %w", i+1, err)
		}
		if p != p.Masked() {
			return fmt.Errorf("group %d: %s has host bits set, write %s", i+1, p, p.Masked())
		}
	}
	return nil
}

func (g SameNetwork) withGateways(i int, gateways []netip.Prefix) error {
	for _, p := range g {
		for _, gw := range gateways {
			if p.Overlaps(gw) {
				return fmt.Errorf("group %d: %s overlaps the gateway %s (CB_AUTH_CALLOUT_GATEWAYS): a group must never hold the addresses the login service sees gateway or proxy clients under, since every client behind them would count as the group", i+1, p, gw)
			}
		}
	}
	return nil
}

// network names the group that holds a (unmapped, without a zone): `same-network
// group <n> (<its first prefix>)`, n counted from 1 in the setting's order.
func (gs SameNetworks) network(a netip.Addr) (string, bool) {
	for i, g := range gs {
		for _, p := range g {
			if p.Contains(a) {
				return fmt.Sprintf("same-network group %d (%s)", i+1, g[0]), true
			}
		}
	}
	return "", false
}
