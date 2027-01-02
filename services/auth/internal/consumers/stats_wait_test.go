package consumers

import (
	"encoding/json"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/jsready"
)

// RT-6.45 (#1253): Stats.Update's STREAM.INFO waits for a cluster that is still
// starting (10008) when the replica count is above 1, and only then.
func TestStatsUpdateWaitsOnTenThousandAndEightOnlyAboveOne(t *testing.T) {
	for n, wantInfos := range map[int]int32{0: 1, 1: 1, 3: 3} {
		srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true})
		if err != nil {
			t.Fatal(err)
		}
		go srv.Start()
		if !srv.ReadyForConnections(5 * time.Second) {
			t.Fatal("nats-server not ready")
		}
		t.Cleanup(srv.Shutdown)
		nc, err := nats.Connect(srv.ClientURL())
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(nc.Close)
		var infos atomic.Int32
		if _, err := nc.Subscribe("$JS.API.STREAM.INFO.STATS", func(m *nats.Msg) {
			out := map[string]any{"config": map[string]any{}} // fails checkStream: the end of the test's way
			if infos.Add(1) <= 2 {
				out = map[string]any{"error": map[string]any{"code": 503, "err_code": 10008, "description": "JetStream system temporarily unavailable"}}
			}
			b, _ := json.Marshal(out)
			_ = m.Respond(b)
		}); err != nil {
			t.Fatal(err)
		}
		b, f, mx := jsready.Budget, jsready.First, jsready.Max
		jsready.Budget, jsready.First, jsready.Max = 2*time.Second, time.Millisecond, 4*time.Millisecond
		t.Cleanup(func() { jsready.Budget, jsready.First, jsready.Max = b, f, mx })
		err = replicaManager(t, nc, &logRecorder{}, n).Stats().Update(tctx(t))
		if err == nil {
			t.Fatalf("setting %d: an empty configuration passed", n)
		}
		if got := infos.Load(); got != wantInfos {
			t.Errorf("setting %d: %d INFO requests, want %d (err %v)", n, got, wantInfos, err)
		}
		if n > 1 && strings.Contains(err.Error(), "10008") {
			t.Errorf("setting %d: still the 10008 answer: %v", n, err)
		}
	}
}
