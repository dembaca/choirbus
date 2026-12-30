package directory

import (
	"context"
	"errors"
	"slices"
	"sync"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/kvlist"
)

// One read of the trust index per login (#1547): a person's login asks it for the channels it
// opens (TrustOpened), the answer homes (AnswerHomes), the own agents (AgentsOf), the agents of
// the sphere's homes (AgentsIn) and the ended ones (EndedAgents), each a pass over every record.
// Each pass reads the records, keys and values together, in one watcher (kvlist.Entries), never a
// Get per key; under a context from WithTrustRead only the first pass reads, and the later passes
// of that login take the same read. A read that failed fails them all: no partial index.

type trustReadKey struct{}

// trustRead holds a login's read of the trust index, per store.
type trustRead struct {
	mu   sync.Mutex
	done map[*Store]trustSnapshot
}

// trustSnapshot is one read of the trust index: the readable records, sorted by key, the keys of
// those that cannot be read, or the read's error.
type trustSnapshot struct {
	recs       []AgentTrust
	unreadable []string
	err        error
}

// WithTrustRead returns ctx carrying one read of the trust index for the passes made under it: a
// login's (callout), read at its first pass. A context that outlives a login must not carry it,
// or later passes read records that have changed since.
func WithTrustRead(ctx context.Context) context.Context {
	return context.WithValue(ctx, trustReadKey{}, &trustRead{done: map[*Store]trustSnapshot{}})
}

// trustRecords is the trust index as ctx's read holds it, read now if it holds none yet. The
// caller may not change the records it gets.
func (s *Store) trustRecords(ctx context.Context) ([]AgentTrust, []string, error) {
	tr, _ := ctx.Value(trustReadKey{}).(*trustRead)
	if tr == nil {
		snap := s.readTrust(ctx)
		return snap.recs, snap.unreadable, snap.err
	}
	tr.mu.Lock()
	defer tr.mu.Unlock()
	snap, ok := tr.done[s]
	if !ok {
		snap = s.readTrust(ctx)
		tr.done[s] = snap
	}
	return snap.recs, slices.Clone(snap.unreadable), snap.err
}

// readTrust reads every trust record with its value in one listing. A listing that ends short is
// an error (kvlist.ErrShortListing, #579, RT-6.39), no partial index; a record that cannot be read
// opens nothing, its key goes into unreadable.
func (s *Store) readTrust(ctx context.Context) trustSnapshot {
	es, err := kvlist.Entries(ctx, s.kv, agentTrustPrefix+">")
	if errors.Is(err, jetstream.ErrNoKeysFound) {
		return trustSnapshot{}
	}
	s.warnShort(ctx, err, agentTrustPrefix)
	if err != nil {
		return trustSnapshot{err: err}
	}
	var snap trustSnapshot
	for _, e := range es {
		r, err := parseAgentTrust(e.Key(), e.Value())
		if err != nil {
			snap.unreadable = append(snap.unreadable, e.Key())
			continue
		}
		snap.recs = append(snap.recs, r)
	}
	return snap
}
