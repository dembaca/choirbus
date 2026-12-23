package homegroups

// RT-6.61 step 7: a request whose context is already done starts no read of the realm.

import (
	"context"
	"sync/atomic"
	"testing"
)

// gateRealm counts the reads started and holds each until gate closes.
type gateRealm struct {
	gate    chan struct{}
	started atomic.Int32
}

func (g *gateRealm) GroupMembers(context.Context, string) ([]string, error) {
	g.started.Add(1)
	<-g.gate
	return []string{"a"}, nil
}

func (g *gateRealm) MemberGroupMembers(ctx context.Context, path string) ([]string, error) {
	return g.GroupMembers(ctx, path)
}

func TestADoneRequestStartsNoRead(t *testing.T) {
	r := &gateRealm{gate: make(chan struct{})}
	t.Cleanup(func() { close(r.gate) })
	e := NewExpander(r, "/bus")
	done, cancel := context.WithCancel(context.Background())
	cancel()
	_, err := e.GroupMembers(done, "/teams/alpha")
	wantErr(t, err, context.Canceled)
	e.mu.Lock()
	under := len(e.reads)
	e.mu.Unlock()
	want(t, under == 0, "a done request started %d read(s)", under)
}
