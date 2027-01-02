package consumers

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"time"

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
	if cerr := ctx.Err(); cerr != nil {
		// the caller's time ended in a pause: no spent budget, no fallback; both errors return,
		// so the cause (the peer that is offline) shows and the log does not blame the rights
		return fmt.Errorf("%w; the last JetStream answer: %w", cerr, err)
	}
	// the warning says the stream was created with 1 copy: only after it was
	if ferr := m.api(ctx, "$JS.API.STREAM.CREATE."+name, cfg, nil); ferr != nil {
		return fmt.Errorf("%w (the first try with %d copies: %v)", ferr, m.cfg.Replicas, err)
	}
	m.log.Warn(kvmake.OneCopyWarning(name), "stream", name, "want", m.cfg.Replicas, "reason", err.Error())
	return nil
}

// apiReady is a request with no body that waits for a cluster that is still starting.
func (m *Manager) apiReady(ctx context.Context, stream, subject string, out any) error {
	step := func(c context.Context) error { return m.api(c, subject, nil, out) }
	if m.cfg.Replicas < 2 {
		return jsready.Wait(ctx, m.log, stream, step, notReady)
	}
	return jsready.WaitCluster(ctx, m.log, stream, step, clusterNotReady)
}

// infoReady is STREAM.INFO of a stream that is there already; with the replica count above 1
// it waits for a cluster that is still starting like apiReady (RT-6.45: the same helper and
// budget, and only above 1), otherwise it is one request as before.
func (m *Manager) infoReady(ctx context.Context, stream string, out any) error {
	subject := "$JS.API.STREAM.INFO." + stream
	if m.cfg.Replicas < 2 {
		return m.api(ctx, subject, nil, out)
	}
	return m.apiReady(ctx, stream, subject, out)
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
	if ferr := m.api(ctx, "$JS.API.STREAM.CREATE."+name, cfg, nil); ferr != nil {
		return fmt.Errorf("%w (the first try with %d copies: %v)", ferr, n, err)
	}
	m.log.Warn("consumers: replicas refused at creation, made with 1; a later start raises it", "stream", name,
		"want", n, "reason", err.Error())
	return nil
}

// A durable consumer is given no replica count: nats-server places it on its
// stream's nodes (only a non-durable one gets 1), CONSUMER.INFO reports
// num_replicas 0 for it, and the service's lasting consumers are all durable (the
// alias check's one-second consumer in callout is not, and gets 1)
// (TestAPlainDurableConsumerFollowsItsStreamAndSurvivesItsLeader, file and memory).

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
	checked, off := 0, 0
	defer func() {
		line := fmt.Sprintf("consumers: replica check: %d of %d checked, %d not at the count", checked, len(names), off)
		if off > 0 || checked < len(names) {
			m.log.Warn(line, "want", want)
			return
		}
		m.log.Info(line, "want", want)
	}()
	for _, name := range names {
		if ctx.Err() != nil {
			return
		}
		ok, notAt := m.ensureReplicas(ctx, name, want)
		if ok {
			checked++
		}
		if notAt {
			off++
		}
	}
}

// ensureReplicas brings one stream to want. checked says the stream's INFO was answered (a stream
// that is not there counts: it was looked at), notAt that it is not at the count afterwards
// (under it, or over it when a lowering was refused).
func (m *Manager) ensureReplicas(ctx context.Context, name string, want int) (checked, notAt bool) {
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
			return false, false
		}
		return true, false
	}
	have := 1 // a configuration without the field has 1
	if raw, ok := info.Config["num_replicas"]; ok {
		if n, err := strconv.Atoi(string(raw)); err == nil && n > 0 {
			have = n
		}
	}
	if have == want || info.Config == nil {
		return true, have != want
	}
	info.Config["num_replicas"] = json.RawMessage(strconv.Itoa(want))
	c2, cancel2 := context.WithTimeout(ctx, replicasWait)
	defer cancel2()
	if err := m.api(c2, "$JS.API.STREAM.UPDATE."+name, info.Config, nil); err != nil {
		warn("update", fmt.Errorf("the login service's JetStream user needs publish on $JS.API.STREAM.UPDATE.%s while the count changes: %w", name, err))
		return true, true
	}
	m.log.Info("consumers: replica count of a stream changed", "stream", name, "was", have, "now", want)
	return true, false
}
