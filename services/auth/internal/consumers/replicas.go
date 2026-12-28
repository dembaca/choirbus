package consumers

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/jsready"
	"github.com/dembaca/choirbus/services/auth/internal/kvmake"
)

// The replica count (RT-6.45, #1253): CB_AUTH_JS_REPLICAS says how many
// replicas the streams and the buckets have. Unset (Config.Replicas 0) the
// service leaves an existing stream as it is and makes a new one with 1; set
// it makes a new one with that count (1 when the server refuses the count at
// creation, with a warning) and EnsureReplicas brings an existing one to it.

// ValidReplicas says whether n is a replica count the service accepts:
// JetStream wants an odd number of replicas, and more than five gains nothing.
func ValidReplicas(n int) bool { return n == 1 || n == 3 || n == 5 }

// replicasWait is how long EnsureReplicas waits for each answer of JetStream.
var replicasWait = 5 * time.Second

// withReplicas is a creation request with its num_replicas set to n; n < 2
// leaves the request as it is (every request is made with 1).
func withReplicas(cfg string, n int) string {
	if n < 2 {
		return cfg
	}
	var m map[string]json.RawMessage
	if err := json.Unmarshal([]byte(cfg), &m); err != nil {
		return cfg
	}
	m["num_replicas"] = json.RawMessage(strconv.Itoa(n))
	out, err := json.Marshal(m)
	if err != nil {
		return cfg
	}
	return string(out)
}

// create sends STREAM.CREATE with the configured replica count and waits for
// a cluster that is still starting (jsready: 10008 is tried again for two
// minutes, one line per attempt, and is no refusal of the count). With the
// count above 1 a request that gets no answer (no meta leader yet, each try on
// its own timeout) and 10005 (a peer is still offline) are waited for too; when
// the budget is spent on 10005 the stream is made with 1 copy and a warning
// that says what the operator does, since nothing but the explicit setting
// raises an existing stream.
func (m *Manager) create(ctx context.Context, name, cfg string) error {
	step := func(c context.Context) error { return m.createOnce(c, name, cfg) }
	if m.cfg.Replicas < 2 {
		return jsready.Wait(ctx, m.log, name, step, notReady)
	}
	err := jsready.WaitCluster(ctx, m.log, name, step, clusterNotReady)
	if !isAPI(err, errPeersDown) {
		return err
	}
	m.log.Warn(kvmake.OneCopyWarning(name), "stream", name, "want", m.cfg.Replicas, "reason", err.Error())
	return m.api(ctx, "$JS.API.STREAM.CREATE."+name, cfg, nil)
}

// apiReady is a request with no body that waits for a cluster that is still starting.
func (m *Manager) apiReady(ctx context.Context, stream, subject string, out any) error {
	step := func(c context.Context) error { return m.api(c, subject, nil, out) }
	if m.cfg.Replicas < 2 {
		return jsready.Wait(ctx, m.log, stream, step, notReady)
	}
	return jsready.WaitCluster(ctx, m.log, stream, step, clusterNotReady)
}

// notReady says err is the API's "JetStream system temporarily unavailable".
func notReady(err error) bool {
	var e *apiError
	return errors.As(err, &e) && e.ErrCode == errNotReady
}

// clusterNotReady is what a configured cluster that is still starting gives:
// 10008, 10005 (a leader, a peer offline) or no answer.
func clusterNotReady(err error) bool {
	return notReady(err) || isAPI(err, errPeersDown) || noAnswer(err)
}

// createOnce is one STREAM.CREATE. A server that refuses the count with an
// answer (a single server, fewer nodes than replicas, no room) gets the same
// stream with 1 replica and a warning; a later start, with the nodes there,
// raises it (EnsureReplicas). No answer and "not ready" are not a refusal.
func (m *Manager) createOnce(ctx context.Context, name, cfg string) error {
	n := m.cfg.Replicas
	err := m.api(ctx, "$JS.API.STREAM.CREATE."+name, withReplicas(cfg, n), nil)
	var refused *apiError
	if n < 2 || err == nil || isAPI(err, errStreamNameInUse) || clusterNotReady(err) || !errors.As(err, &refused) {
		return err
	}
	m.log.Warn("consumers: replicas refused at creation, made with 1; a later start raises it", "stream", name,
		"want", n, "reason", err.Error())
	return m.api(ctx, "$JS.API.STREAM.CREATE."+name, cfg, nil)
}

// consumerReplicas gives an in-memory or ephemeral consumer the configured
// replica count when that is set above 1. Measured on nats-server 2.15: without
// num_replicas an ephemeral consumer gets one node even on a replicated
// stream, and a memory consumer on one node is silent, and never made again,
// when its node dies, where one with 3 comes back within seconds with its
// state. Unset or 1 the configuration is not touched (byte for byte as before).
func (m *Manager) consumerReplicas(c *nats.ConsumerConfig) *nats.ConsumerConfig {
	if n := m.cfg.Replicas; n > 1 && !m.noConsumerReplicas.Load() {
		c.Replicas = n
	}
	return c
}

// sameReplicas says the existing consumer has the replica count wanted. Only
// a count that was asked for counts: want 0 or 1 accepts whatever is there,
// and have is what the consumer was made with (CONSUMER.INFO reports 0 for a
// consumer made without one, though its placement is its stream's).
func sameReplicas(have, want nats.ConsumerConfig) bool {
	return want.Replicas < 2 || have.Replicas == want.Replicas
}

// addConsumer is AddConsumer for a consumer that consumerReplicas touched. A
// server that cannot give it the count (its stream is still of one node, the
// operator has not raised it, EnsureReplicas) gets the consumer without it and
// a warning, and every later one is asked without it until the next start: a
// login must not fail for the count.
func (m *Manager) addConsumer(ctx context.Context, stream string, want *nats.ConsumerConfig) error {
	_, err := m.js.AddConsumer(stream, want, nats.Context(ctx))
	var api *nats.APIError
	if err == nil || want.Replicas < 2 || !errors.As(err, &api) || api.ErrorCode == nats.JSErrCodeConsumerNameExists {
		return err
	}
	m.noConsumerReplicas.Store(true)
	m.log.Warn("consumers: replicas refused for a consumer, made with the server's default; a later start asks again",
		"stream", stream, "consumer", want.Durable, "want", want.Replicas, "reason", err.Error())
	want.Replicas = 0
	_, err = m.js.AddConsumer(stream, want, nats.Context(ctx))
	return err
}

// EnsureReplicas brings each of the named streams (a bucket's is KV_<bucket>)
// to Config.Replicas when that is set; unset it does nothing. It never fails
// the start: a stream that is not there is skipped; a refusal or no answer
// (the JetStream user lacks $JS.API.STREAM.UPDATE.<name>, which the operator
// grants only while the count changes) logs a warning that names the stream
// and the right, and the next stream is tried. The update sends the whole
// current configuration with only num_replicas changed.
func (m *Manager) EnsureReplicas(ctx context.Context, names []string) {
	want := m.cfg.Replicas
	if want == 0 {
		return
	}
	for _, name := range names {
		if ctx.Err() != nil {
			return
		}
		m.ensureReplicas(ctx, name, want)
	}
}

func (m *Manager) ensureReplicas(ctx context.Context, name string, want int) {
	warn := func(what string, err error) {
		m.log.Warn("consumers: replica count of a stream not changed", "stream", name, "want", want, "what", what,
			"reason", err.Error(), "right", "$JS.API.STREAM.UPDATE."+name)
	}
	c, cancel := context.WithTimeout(ctx, replicasWait)
	defer cancel()
	var info struct {
		Config map[string]json.RawMessage `json:"config"`
	}
	if err := m.api(c, "$JS.API.STREAM.INFO."+name, nil, &info); err != nil {
		if !isAPI(err, errStreamNotFound) {
			warn("info", err)
		}
		return
	}
	have := 1 // a configuration without the field has 1
	if raw, ok := info.Config["num_replicas"]; ok {
		if n, err := strconv.Atoi(string(raw)); err == nil && n > 0 {
			have = n
		}
	}
	if have == want || info.Config == nil {
		return
	}
	info.Config["num_replicas"] = json.RawMessage(strconv.Itoa(want))
	c2, cancel2 := context.WithTimeout(ctx, replicasWait)
	defer cancel2()
	if err := m.api(c2, "$JS.API.STREAM.UPDATE."+name, info.Config, nil); err != nil {
		warn("update", fmt.Errorf("the login service's JetStream user needs publish on $JS.API.STREAM.UPDATE.%s while the count changes: %w", name, err))
		return
	}
	m.log.Info("consumers: replica count of a stream changed", "stream", name, "was", have, "now", want)
}
