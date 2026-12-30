package app

import (
	"context"
	"errors"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/metrics"
)

func pageOf(t *testing.T, fams []metrics.Family) string {
	t.Helper()
	var b strings.Builder
	if err := metrics.Write(&b, fams); err != nil {
		t.Fatal(err)
	}
	return b.String()
}

// fakeInfo answers from a map; a name not in it cannot be read.
func fakeInfo(sizes map[string][2]int64) streamInfo {
	return func(_ context.Context, name string) (uint64, int64, error) {
		v, ok := sizes[name]
		if !ok {
			return 0, 0, errors.New("stream not found")
		}
		return uint64(v[0]), v[1], nil
	}
}

// ADR-044 (the reviewer's decision on #1681): the login service reports its
// own streams' bytes and byte limit. The exact text with two streams; a
// stream without a byte limit has no limit series.
func TestTheStreamsPageText(t *testing.T) {
	s := &streamSizes{names: []string{"BUS", "PROMPTS", "KV_BUS_BRIDGE"},
		info: fakeInfo(map[string][2]int64{"BUS": {1234, 1 << 30}, "KV_BUS_BRIDGE": {5, -1}})}
	s.read(context.Background())
	want := `# HELP choirbus_auth_stream_bytes Bytes held by each stream and key-value bucket the login service makes, read once a minute.
# TYPE choirbus_auth_stream_bytes gauge
choirbus_auth_stream_bytes{stream="BUS"} 1234
choirbus_auth_stream_bytes{stream="KV_BUS_BRIDGE"} 5
# HELP choirbus_auth_stream_limit_bytes The byte limit (max_bytes) of each such stream that has one.
# TYPE choirbus_auth_stream_limit_bytes gauge
choirbus_auth_stream_limit_bytes{stream="BUS"} 1.073741824e+09
`
	// 1 GiB in the writer's shortest form (strconv 'g', -1), which Prometheus reads as the number
	if got := pageOf(t, s.families()); got != want {
		t.Fatalf("page:\n%s\nwant:\n%s", got, want)
	}
}

// A stream that cannot be read at the last read has no series: its old value
// is dropped, never served stale; nothing read, no family at all.
func TestAnUnreadableStreamHasNoSeries(t *testing.T) {
	sizes := map[string][2]int64{"BUS": {10, 100}, "STATS": {20, 200}}
	s := &streamSizes{names: []string{"BUS", "STATS"}, info: fakeInfo(sizes)}
	s.read(context.Background())
	if got := pageOf(t, s.families()); !strings.Contains(got, `stream="STATS"} 20`) {
		t.Fatalf("STATS missing:\n%s", got)
	}
	delete(sizes, "STATS")
	s.read(context.Background())
	if got := pageOf(t, s.families()); strings.Contains(got, "STATS") || !strings.Contains(got, `stream="BUS"} 10`) {
		t.Fatalf("a stale STATS, or BUS gone:\n%s", got)
	}
	delete(sizes, "BUS")
	s.read(context.Background())
	if fams := s.families(); len(fams) != 0 {
		t.Fatalf("families without a stream read: %+v", fams)
	}
}

// The label values are the fixed list of the service's own streams and
// buckets, the directory's bucket as the operator names it.
func TestOwnStreamsIsTheFixedList(t *testing.T) {
	want := []string{"BUS", "PRESENCE", "STATS", "GOALS", "ASKCARDS", "TRUST", "KEYS", "PROMPTS",
		"KV_BUS_DIRECTORY", "KV_BUS_NOTICES", "KV_BUS_BRIDGE", "KV_BUS_BRIDGE_SEEN"}
	if got := ownStreams(""); !slices.Equal(got, want) {
		t.Fatalf("%v, want %v", got, want)
	}
	if got := ownStreams("OTHER_DIR"); got[8] != "KV_OTHER_DIR" {
		t.Fatalf("the operator's bucket: %v", got)
	}
}

// natsLab is an in-process NATS server on loopback with JetStream, ended with the
// test, and a connection to it.
func natsLab(t *testing.T) *nats.Conn {
	t.Helper()
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true, StoreDir: t.TempDir(), NoLog: true, NoSigs: true})
	must(t, err)
	srv.Start()
	t.Cleanup(srv.Shutdown)
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("no server")
	}
	nc, err := nats.Connect(srv.ClientURL())
	must(t, err)
	t.Cleanup(nc.Close)
	return nc
}

// jsLab is a JetStream client of a natsLab.
func jsLab(t *testing.T) jetstream.JetStream {
	t.Helper()
	js, err := jetstream.New(natsLab(t))
	must(t, err)
	return js
}

// jsStreamInfo reads a real stream's bytes and limit through STREAM.INFO, a
// stream without a limit as no limit, and a missing stream as an error.
func TestJSStreamInfoReadsAStream(t *testing.T) {
	js := jsLab(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := js.CreateStream(ctx, jetstream.StreamConfig{Name: "BUS", Subjects: []string{"bus.>"}, MaxBytes: 1 << 20})
	must(t, err)
	_, err = js.CreateStream(ctx, jetstream.StreamConfig{Name: "OPEN", Subjects: []string{"open.>"}})
	must(t, err)
	_, err = js.Publish(ctx, "bus.x", []byte("hello"))
	must(t, err)

	info := jsStreamInfo(js)
	b, l, err := info(ctx, "BUS")
	must(t, err)
	if b == 0 {
		t.Error("BUS: no bytes after a message")
	}
	if l != 1<<20 {
		t.Errorf("BUS: limit %d, want 1 MiB", l)
	}
	_, l, err = info(ctx, "OPEN")
	must(t, err)
	if l > 0 {
		t.Errorf("OPEN: limit %d, want none", l)
	}
	if _, _, err := info(ctx, "NONE"); err == nil {
		t.Error("a missing stream read")
	}
}
