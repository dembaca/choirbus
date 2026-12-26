package app

import (
	"cmp"
	"context"
	"sync"
	"time"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/metrics"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// Bounds of the streams' read for the metrics page (ADR-044).
const (
	streamSizesEvery   = time.Minute
	streamSizesTimeout = 5 * time.Second // per stream
)

// streamInfo reads one stream's bytes and byte limit (MaxBytes; 0 or less: none).
type streamInfo func(ctx context.Context, name string) (bytes uint64, limit int64, err error)

// jsStreamInfo is streamInfo through JetStream's STREAM.INFO, a right the login service's
// JetStream user holds for each of its own streams and buckets already, since it makes them
// (section 8.3; services/auth/nats-server.example.conf).
func jsStreamInfo(js jetstream.JetStream) streamInfo {
	return func(ctx context.Context, name string) (uint64, int64, error) {
		st, err := js.Stream(ctx, name)
		if err != nil {
			return 0, 0, err
		}
		info := st.CachedInfo()
		return info.State.Bytes, info.Config.MaxBytes, nil
	}
}

// ownStreams is the fixed list of the streams and key-value buckets the login service makes, by
// stream name: the label values of choirbus_auth_stream_bytes. None names a person, an agent or a
// home; the directory's bucket is the operator's CB_AUTH_DIRECTORY_BUCKET.
func ownStreams(directoryBucket string) []string {
	return []string{
		consumers.BusStream, consumers.PresenceStream, consumers.StatsStream, consumers.GoalsStream,
		consumers.AskCardsStream, consumers.TrustStream, consumers.KeysStream, consumers.PromptsStream,
		"KV_" + cmp.Or(directoryBucket, directory.DefaultBucket), notices.Stream,
		"KV_BUS_BRIDGE", "KV_BUS_BRIDGE_SEEN",
	}
}

// streamSize is one stream's last read.
type streamSize struct {
	bytes uint64
	limit int64
}

// streamSizes keeps the last read of each stream. A stream that could not be read at the last
// read has no entry, so the page shows nothing for it rather than an old value.
type streamSizes struct {
	names []string
	info  streamInfo

	mu   sync.Mutex
	last map[string]streamSize
}

// read reads every stream once.
func (s *streamSizes) read(ctx context.Context) {
	for _, name := range s.names {
		rctx, cancel := context.WithTimeout(ctx, streamSizesTimeout)
		b, l, err := s.info(rctx, name)
		cancel()
		s.note(name, streamSize{bytes: b, limit: l}, err)
	}
}

// note keeps one stream's read; a failed one drops the stream's last value.
func (s *streamSizes) note(name string, size streamSize, err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.last == nil {
		s.last = map[string]streamSize{}
	}
	delete(s.last, name)
	if err == nil {
		s.last[name] = size
	}
}

// run reads at once and then every every until ctx ends.
func (s *streamSizes) run(ctx context.Context, every time.Duration) {
	t := time.NewTicker(every)
	defer t.Stop()
	for ctx.Err() == nil {
		s.read(ctx)
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}

// families is the page's part: the bytes of each stream read, and the limit of each that has one,
// in the list's order. A family without a sample is left out.
func (s *streamSizes) families() []metrics.Family {
	s.mu.Lock()
	defer s.mu.Unlock()
	var bytes, limits []metrics.Sample
	for _, name := range s.names {
		v, ok := s.last[name]
		if !ok {
			continue
		}
		label := []metrics.Label{{Name: "stream", Value: name}}
		bytes = append(bytes, metrics.Sample{Labels: label, Value: float64(v.bytes)})
		if v.limit > 0 {
			limits = append(limits, metrics.Sample{Labels: label, Value: float64(v.limit)})
		}
	}
	var out []metrics.Family
	if len(bytes) > 0 {
		out = append(out, metrics.Family{Name: "choirbus_auth_stream_bytes", Type: "gauge", Samples: bytes,
			Help: "Bytes held by each stream and key-value bucket the login service makes, read once a minute."})
	}
	if len(limits) > 0 {
		out = append(out, metrics.Family{Name: "choirbus_auth_stream_limit_bytes", Type: "gauge", Samples: limits,
			Help: "The byte limit (max_bytes) of each such stream that has one."})
	}
	return out
}
