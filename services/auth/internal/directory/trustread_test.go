package directory

import (
	"context"
	"errors"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/kvlist"
)

// countingKV counts the watchers on the trust index and the Gets of its records.
type countingKV struct {
	jetstream.KeyValue
	watches, gets *atomic.Int32
}

func (k countingKV) WatchFiltered(ctx context.Context, keys []string, opts ...jetstream.WatchOpt) (jetstream.KeyWatcher, error) {
	if slices.ContainsFunc(keys, func(f string) bool { return strings.HasPrefix(f, agentTrustPrefix) }) {
		k.watches.Add(1)
	}
	return k.KeyValue.WatchFiltered(ctx, keys, opts...)
}

func (k countingKV) Get(ctx context.Context, key string) (jetstream.KeyValueEntry, error) {
	if strings.HasPrefix(key, agentTrustPrefix) {
		k.gets.Add(1)
	}
	return k.KeyValue.Get(ctx, key)
}

// #1547: a login's passes over the trust index (its channels, answer homes, own homes and sphere)
// under WithTrustRead read it once, keys and values in one watcher, no Get per record, and give
// what each pass gives alone.
func TestALoginReadsTheTrustIndexOnce(t *testing.T) {
	s, _ := open(t)
	now := time.Unix(1_800_000_000, 0)
	p := Persons{Store: s, Now: func() time.Time { return now }}
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutChannel(ctx(t), Channel{Name: "big", Owner: "sub-ann"}, 0); err != nil {
		t.Fatal(err)
	}
	putAll(t, s, big("a-run", "ann.k", now.Add(time.Hour), 2), big("a-end", "ann.k", now.Add(-time.Hour), 1),
		big("x-run", "x", now.Add(time.Hour), 3))
	alone := loginLists(t, p, ctx(t))
	var watches, gets atomic.Int32
	s.kv = countingKV{s.kv, &watches, &gets}
	once := loginLists(t, p, WithTrustRead(ctx(t)))
	if watches.Load() != 1 || gets.Load() != 0 {
		t.Fatalf("%d watchers, %d gets of trust records", watches.Load(), gets.Load())
	}
	if !slices.Equal(once, alone) || !slices.Equal(alone, []string{"big", "big", "big", "a-run,x-run;a-end"}) {
		t.Fatalf("with one read %v, alone %v", once, alone)
	}
}

// loginLists makes a login's passes under c: visible, answerable, trust homes and the sphere.
func loginLists(t *testing.T, p Persons, c context.Context) []string {
	t.Helper()
	var out []string
	// the homes of the trust right as the callout reads them from 0.134.0 (RT-6.52 step 10a)
	trustHomes := func(c context.Context, sub string) ([]string, error) {
		homes, _, err := p.TrustHomesOf(c, Who{Sub: sub})
		return homes, err
	}
	for _, read := range []func(context.Context, string) ([]string, error){p.Visible, p.Answerable, trustHomes} {
		got, err := read(c, "sub-ann")
		if err != nil {
			t.Fatal(err)
		}
		out = append(out, strings.Join(got, ","))
	}
	sp, err := p.Sphere(c, "sub-ann")
	if err != nil {
		t.Fatal(err)
	}
	return append(out, names(sp.Agents)+";"+names(sp.Ended))
}

// names joins the agents' names.
func names(agents []SphereAgent) string {
	var n []string
	for _, a := range agents {
		n = append(n, a.Name)
	}
	return strings.Join(n, ",")
}

// #579, RT-6.39 under one read (#1547): a short listing fails the pass that reads it and every
// later pass of the login, never an empty index.
func TestAShortTrustReadFailsEveryPassOfTheLogin(t *testing.T) {
	s, _ := open(t)
	if _, err := s.Login(ctx(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	s.kv = closedKV{s.kv}
	c := WithTrustRead(ctx(t))
	now := time.Now()
	if _, _, err := s.AnswerHomes(c, "ann.k", now); !errors.Is(err, kvlist.ErrShortListing) {
		t.Fatalf("answer homes: %v", err)
	}
	if _, err := s.AgentsOf(c, "ann.k", now); !errors.Is(err, kvlist.ErrShortListing) {
		t.Fatalf("agents of: %v", err)
	}
	if _, err := s.EndedAgents(c, "ann.k", nil, now); !errors.Is(err, kvlist.ErrShortListing) {
		t.Fatalf("ended agents: %v", err)
	}
}
