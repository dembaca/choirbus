// Package requests is the bridge's side of the request scaffold (ADR-014
// phase 5): an agent asks for what is not a channel message (a history read,
// file parts, the header line) on <req>.<kind>.<agent>, and the bridge answers
// on deliver.<agent>.req.<request id>. Nothing is kept: a lost message fails
// the request, and a kind without a piece answers that it is not built. A
// piece plugs in as one entry of Handler.Handlers and may answer in parts
// (1..n, `last` on the last), which a caller reads until it has them all.
package requests

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/nats-io/nats.go"
)

// kindOK says whether kind is one of the scaffold's: the history read, file
// parts, the header line, a tool permission prompt's DM (ADR-014 phase 5,
// plan B piece 10, RT-6.13), the goal record (RT-6.46), the DM relay of a host
// up to 0.133.0 (#460, RT-6.47; no piece answers it since 0.134.0, so such a
// request gets "not built" at once, never a timeout), the agent's reply to a
// person's DM (RT-6.67 step 11) and the console's chat links (#796).
func kindOK(kind string) bool {
	return kind == "history" || kind == "file" || kind == "header" || kind == "permission" ||
		kind == "goal" || kind == "dm" || kind == "persondm" || kind == "chatlinks"
}

// agentRE is an agent name as the bus writes it: the subject's last token, the
// bus's rule (the login service's callout nameRE, which grants <req>.*.<name>
// to every name it allows, and the MCP server's natsbus.AGENT_RE). A narrower
// rule here would leave such an agent's requests unanswered; each piece then
// answers by its own limits (a name that is no Mattermost username has no bot
// of its own: no header line, its permission DMs come from the bridge bot;
// RT-6.38 step 11).
var agentRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`)

// requestRE is a request id: 16 characters of [a-z0-9].
var requestRE = regexp.MustCompile(`^[a-z0-9]{16}$`)

// personLoginRE is a person's login as the login service writes it: the whole
// public key lower-cased (a user key: "u" and 55 of base32). The console's
// session connects with one, and its chat link request (#796) is answered on
// the person's own deliver subject, which its credential subscribes; an agent
// named in that form loses its answers to a subject it cannot read, which is
// its own choice of a name, and poisons nobody: a person's console matches an
// answer by its own request id.
var personLoginRE = regexp.MustCompile(`^u[a-z2-7]{55}$`)

// answerSubject is where the asker's answers go: an agent's on deliver.<agent>,
// a person login's on deliver.person.<login> (chatlinks, #796).
func answerSubject(agent string) string {
	if personLoginRE.MatchString(agent) {
		return "deliver.person." + agent
	}
	return "deliver." + agent
}

// anchorRE is a person's anchor as a subject names it: "." as "~" (the login service's
// anchorToken), the token the person's credential fixes in the chat link request's subject.
var anchorRE = regexp.MustCompile(`^[a-z0-9][a-z0-9~_-]{0,63}$`)

// The request envelope's own limits, checked before the body is decoded. A
// history read and a header line carry an anchor, never the messages
// themselves; only a file part carries bytes, and then one part of a file.
const (
	maxBody     = 64 << 10 // history, header and permission
	maxFileBody = 1 << 20  // file
)

// The receive loop hands validated requests to a small pool, so a handler
// reading history cannot stall the subscription: a full queue drops the
// request with the throttled warning, never grows the bridge's memory.
const (
	queueLen    = 64
	workerCount = 4
	// busyWorkers bounds the "busy" answers in flight: they run off the receive
	// loop too, since each one decodes and flush-checks a publish.
	busyWorkers = 8
)

// The per-agent rate: a request a second (Handler.Rate, defaultRate when
// unset), with a burst of twice that. An agent asking faster is dropped with
// the throttled warning; its request fails by timeout, never silently.
const (
	defaultRate = 10
	burstFactor = 2
)

// warnEvery is the least time between two log lines about one agent: a flood
// writes a line every 10 s, not one per message.
const warnEvery = 10 * time.Second

// flushMax is how long one answer may wait for the server's word that it came.
const flushMax = 10 * time.Second

// subscribeRetry is how long Run waits before it tries a refused <Prefix>.>
// again: the rights are fixed by hand in the server's configuration, so a
// minute is soon enough, and one Error line a minute says requests stay
// unanswered meanwhile.
const subscribeRetry = time.Minute

// clipRunes is the longest a logged value (subject, error, body excerpt) is
// written: a body from an agent or an error from a piece must not fill the
// log. The ellipsis comes on top.
const clipRunes = 80

// answerErrorRunes bounds the error text an answer carries; a piece's error
// message is its own, but one answer is no place for a megabyte.
const answerErrorRunes = 256

// Request is the body an agent publishes on <req>.<kind>.<agent>. The answer
// carries Part and Last, the request not: a piece answers in parts and the
// bridge numbers them. The envelope is read leniently (a field it does not know
// is ignored), the payloads strictly by each piece.
type Request struct {
	V       int             `json:"v"`
	Request string          `json:"request"`
	Kind    string          `json:"kind"`
	Payload json.RawMessage `json:"payload"`
	// WaitMs is how long the host waits for this request's answer, in ms, for any
	// kind; a permission prompt states it (RT-6.13 step 7), so its piece posts
	// nothing once the host stopped waiting (Late). 0 or less, or left out (an
	// older host): no bound, as before.
	WaitMs int64 `json:"wait_ms,omitempty"`
	// Who is the asking person's anchor as the chat link request's subject names it
	// (#796): "." as "~", fixed by the person's credential. Empty for an agent's
	// request; never on the wire.
	Who string `json:"-"`
	// Received is when the bridge took the request off its subscription (accept);
	// never on the wire.
	Received time.Time `json:"-"`
}

// MaxWait caps a request's WaitMs: a host cannot make the bridge hold a post
// back for longer than this.
const MaxWait = 60 * time.Second

// ErrLate is a piece's answer when the host's wait for a request passed before
// anything was posted (Request.Late): nothing was posted, code "late".
var ErrLate error = lateError{}

type lateError struct{}

func (lateError) Error() string {
	return "late: the agent had stopped waiting before this was posted; nothing was posted"
}

func (lateError) Code() string { return "late" }

// Late is ErrLate once the host's wait for r (WaitMs from Received, at most
// MaxWait) has passed at now, else nil; nil too for a request with no WaitMs.
// A piece asks it before each Mattermost call that would post (RT-6.13 step 7);
// it cancels no call already under way.
func (r Request) Late(now time.Time) error {
	if r.WaitMs <= 0 || r.Received.IsZero() {
		return nil
	}
	wait := MaxWait
	if r.WaitMs < MaxWait.Milliseconds() {
		wait = time.Duration(r.WaitMs) * time.Millisecond
	}
	if now.After(r.Received.Add(wait)) {
		return ErrLate
	}
	return nil
}

// Answer is the body the bridge publishes on deliver.<agent>.req.<request id>.
// Result carries a piece's JSON; Error says why there is none, and Code names
// that error's case for a caller that acts on it rather than reads its text
// (history's "not this channel", RT-6.42 step 11). An error without a code
// carries no code, and the caller falls back to the text or raises.
type Answer struct {
	V       int             `json:"v"`
	Request string          `json:"request"`
	Kind    string          `json:"kind"`
	Part    int             `json:"part"`
	Last    bool            `json:"last"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   string          `json:"error,omitempty"`
	Code    string          `json:"code,omitempty"`
	// Header is the part's NATS headers (Reply.Header), never in the body.
	Header nats.Header `json:"-"`
}

// Coder is an error that names its case in machine-readable form: a caller
// must be able to tell an answer's kind without comparing its text, which a
// reword would break. A piece's error type implements it; the scaffold finds
// it through wrapping (errors.As), so a wrapped refusal keeps its code.
type Coder interface {
	Code() string
}

// notBuilt is this phase's answer: the scaffold answers, the pieces do not.
const notBuilt = "not built"

// Reply is one part of a piece's answer: its result as raw JSON. A piece that
// answers in parts returns more than one, in order; the bridge numbers them
// from 1 and marks the last, so a piece never counts them and a caller reading
// parts until `last` gets every one (the MCP client does).
type Reply struct {
	Result json.RawMessage
	// Header is the NATS headers the part goes out with (nil: none), such as the
	// prompt post's time on a permission answer (RT-6.13 step 7).
	Header nats.Header
}

// Piece answers one validated request of one kind. It returns the answer's
// parts in order (usually one), or the error that answer carries instead; the
// agent is the subject's last token, never a body field. It is the
// Handler.Handlers entry's type, named for the doc.
type Piece = func(ctx context.Context, agent string, req Request) ([]Reply, error)

// Handler answers requests on <Prefix>.>: it validates each message strictly,
// hands it to the piece for its kind, and publishes the answer. A kind
// without an entry in Handlers gets this phase's "not built" answer, so a
// piece is one entry and nothing else changes. Prefix is one subject token,
// the request subjects' prefix (CB_BRIDGE_REQ_PREFIX, default req). Rate is
// the requests a second one agent may make, and the burst twice that; zero
// uses defaultRate. Failure names why the handler is not answering while the
// server refuses <Prefix>.> or an answer subject: the bridge runs on either
// way, so a deployment before the rights leaves requests unanswered, never the
// bridge down.
type Handler struct {
	Log      *slog.Logger
	Prefix   string
	Handlers map[string]Piece
	Rate     int
	// Lane takes the requests that would hold a worker and much memory for long;
	// nil: every request runs on the pool.
	Lane *Lane

	// failure is why the handler is not answering, nil while it is: a refused
	// subscribe and a refused answer subject set it, a (re)subscribe the
	// server takes clears it. A pointer, so Failure reads it while Run works.
	failure atomic.Pointer[string]

	// retry is the wait before a refused <Prefix>.> is tried again; zero uses
	// subscribeRetry. The tests shorten it.
	retry time.Duration
}

// Failure names why the handler is not answering - the server refused
// <Prefix>.> or an answer subject - and is false while it answers. The bridge
// reads it for /healthz and runs on either way.
func (h *Handler) Failure() (string, bool) {
	if p := h.failure.Load(); p != nil {
		return *p, true
	}
	return "", false
}

// setFailure records why the handler is not answering.
func (h *Handler) setFailure(err error) {
	s := err.Error()
	h.failure.Store(&s)
}

// bucket is one agent's token bucket: tokens at last, refilled at rate.
type bucket struct {
	tokens float64
	last   time.Time
}

// job is one validated request on its way to a worker.
type job struct {
	agent string
	req   Request
}

// runner is a Handler's state for one Run: the connection, the workers' queue
// and what the rate limit and the warnings have seen.
type runner struct {
	h      *Handler
	log    *slog.Logger
	nc     *nats.Conn
	rate   int
	jobs   chan job
	busyCh chan struct{} // bounds the busy answers in flight, off the receive loop
	lane   *lane         // the documents' own way past the pool, nil without one

	mu     sync.Mutex
	tokens map[string]*bucket
	warned map[string]time.Time
}

// Run subscribes <Prefix>.> and answers until ctx ends. A message that does
// not validate is logged and left unanswered; the caller's request then fails.
// A refused subscription, or a refused answer subject, is no error: the bridge
// keeps carrying people's posts and requests stay unanswered until the rights
// are granted, with Failure naming what is missing (/healthz) and one Error
// line a minute while the subscription is refused. Only an empty Prefix is
// fatal.
func (h *Handler) Run(ctx context.Context, nc *nats.Conn) error {
	if h.Prefix == "" {
		return errors.New("requests: no prefix")
	}
	log := h.Log
	if log == nil {
		log = slog.Default()
	}
	subject := h.Prefix + ".>"
	ch := make(chan *nats.Msg, queueLen)
	sub := h.subscribe(ctx, nc, subject, ch, log)
	if sub == nil { // ctx ended while the server refused the subscription
		return nil
	}
	defer func() { _ = sub.Unsubscribe() }()
	rate := h.Rate
	if rate <= 0 {
		rate = defaultRate
	}
	r := &runner{
		h: h, log: log, nc: nc, rate: rate,
		jobs:   make(chan job, queueLen),
		busyCh: make(chan struct{}, busyWorkers),
		lane:   newLane(h.Lane),
		tokens: map[string]*bucket{},
		warned: map[string]time.Time{},
	}
	// The workers take the slow part off the receive loop; the run's end
	// stops them before the connection goes away.
	wctx, stop := context.WithCancel(ctx)
	var wg sync.WaitGroup
	for range workerCount {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r.work(wctx)
		}()
	}
	defer func() {
		stop()
		close(r.jobs)
		wg.Wait()
		r.lane.wait()
	}()
	for {
		select {
		case <-ctx.Done():
			return nil
		case m := <-ch:
			if m == nil { // a closed channel is no message
				continue
			}
			r.accept(wctx, m)
		}
	}
}

// subscribe makes the <Prefix>.> subscription, and while the server refuses it
// sets Failure, writes the Error line and waits subscribeRetry before it tries
// again: a missing right leaves requests unanswered, never the bridge down. It
// returns nil when ctx ends first.
func (h *Handler) subscribe(ctx context.Context, nc *nats.Conn, subject string,
	ch chan *nats.Msg, log *slog.Logger) *nats.Subscription {
	retry := h.retry
	if retry <= 0 {
		retry = subscribeRetry
	}
	for {
		sub, err := attempt(nc, subject, ch)
		if err == nil {
			h.failure.Store(nil) // the server took the (re)subscribe
			return sub
		}
		h.setFailure(err)
		log.Error("requests: the request subject is refused; the bridge keeps running, requests stay unanswered",
			"subject", clip(subject), "error", clip(err.Error()), "retry", retry.String())
		t := time.NewTimer(retry)
		select {
		case <-ctx.Done():
			t.Stop()
			return nil
		case <-t.C:
		}
	}
}

// attempt makes one <Prefix>.> subscription. ChanSubscribe's refusal arrives
// asynchronously: the server's -ERR is read before the flush's PONG, so a
// refused subscription is LastError by now. A bridge without this check would
// run deaf.
func attempt(nc *nats.Conn, subject string, ch chan *nats.Msg) (*nats.Subscription, error) {
	sub, err := nc.ChanSubscribe(subject, ch)
	if err != nil {
		return nil, fmt.Errorf("subscribe %s: %w", subject, err)
	}
	if err := nc.Flush(); err != nil {
		_ = sub.Unsubscribe()
		return nil, fmt.Errorf("subscribe %s: %w", subject, err)
	}
	if err := nc.LastError(); err != nil && errors.Is(err, nats.ErrPermissionViolation) {
		// A refusal we cannot attribute is taken as ours: the subscribe is
		// the one this connection just made.
		if _, refused, ok := violation(err); !ok || refused == subject {
			_ = sub.Unsubscribe()
			return nil, fmt.Errorf("subscribe %s: %w", subject, err)
		}
	}
	return sub, nil
}

// accept validates one message and queues it. Only the validation and the
// queue run on the receive loop; a handler and its publish run on a worker.
// The rate is checked on the subject alone, before the body is decoded, so a
// flooding agent costs no decode; the refusal it gets still names its request.
// A request of the Lane passes the queue and the workers.
func (r *runner) accept(ctx context.Context, m *nats.Msg) {
	agent, kind, who, err := r.h.subject(m.Subject)
	if err != nil {
		if r.throttle("refused:" + lastToken(m.Subject)) {
			r.log.Warn("requests: refused", "subject", clip(m.Subject), "error", clip(err.Error()))
		}
		return
	}
	if !r.allow(agent, time.Now()) {
		if r.throttle("rate:" + agent) {
			r.log.Warn("requests: throttled, the agent asks too fast", "agent", clip(agent), "rate", r.rate)
		}
		r.sendBusy(m, agent, kind)
		return
	}
	received := time.Now() // before the queue: a wait in it counts against the host's (Request.Late)
	req, err := r.h.body(m, kind, agent)
	if err == nil {
		req.Who = who
	}
	if err != nil {
		if r.throttle("refused:" + lastToken(m.Subject)) {
			r.log.Warn("requests: refused", "subject", clip(m.Subject), "error", clip(err.Error()),
				"body", clip(string(m.Data)))
		}
		return
	}
	req.Received = received
	r.enqueue(ctx, job{agent: agent, req: req})
}

// enqueue hands a validated request to the lane it belongs to, or to the workers.
func (r *runner) enqueue(ctx context.Context, j job) {
	if r.lane.takes(j.req) {
		r.detour(ctx, j)
		return
	}
	select {
	case r.jobs <- j:
	default:
		if r.throttle("queue:" + j.agent) {
			r.log.Warn("requests: busy, the workers' queue is full", "agent", clip(j.agent))
		}
		r.busyJob(j.agent, busyTo(j.req, "busy: the bridge's queue is full, ask again"))
	}
}

// work answers queued requests until the queue is closed or the run ends.
func (r *runner) work(ctx context.Context) {
	for j := range r.jobs {
		if ctx.Err() != nil { // the run ended: a late answer is no answer
			return
		}
		r.answer(ctx, j)
	}
}

// answer runs the piece for one request and publishes its answer. A request
// that cannot be answered is logged and left unanswered: the agent's request
// then fails, never a wrong answer. A piece's parts go out in order, numbered
// 1..n with `last` on the last, so a caller that reads until `last` has the
// whole answer; an error is one part, the last. After a part that did not go
// out, or once ctx has ended, the rest is given up: the caller cannot use an
// answer with a hole, and its parts hold memory and a lane's slot.
func (r *runner) answer(ctx context.Context, j job) {
	parts, err := r.ask(ctx, j)
	if err != nil {
		r.sendAnswer(ctx, j.agent, failed(j.req, err))
		return
	}
	a := Answer{V: 1, Request: j.req.Request, Kind: j.req.Kind}
	for i, part := range parts {
		a.Result, a.Header, a.Part, a.Last = part.Result, part.Header, i+1, i == len(parts)-1
		if ctx.Err() != nil || !r.sendAnswer(ctx, j.agent, a) {
			r.log.Debug("requests: the rest of an answer is given up", "agent", clip(j.agent),
				"part", a.Part, "of", len(parts))
			return
		}
	}
}

// failed is the request's one-part answer that says why there is none.
func failed(req Request, err error) Answer {
	a := Answer{V: 1, Request: req.Request, Kind: req.Kind, Part: 1, Last: true,
		Error: clipN(err.Error(), answerErrorRunes)}
	var coded Coder
	if errors.As(err, &coded) {
		a.Code = coded.Code()
	}
	return a
}

// ask runs the request's piece; no answer at all is an error.
func (r *runner) ask(ctx context.Context, j job) ([]Reply, error) {
	piece := r.h.Handlers[j.req.Kind]
	if piece == nil { // the scaffold
		return nil, errors.New(notBuilt)
	}
	parts, err := piece(ctx, j.agent, j.req)
	if err == nil && len(parts) == 0 {
		err = errors.New("the piece answered nothing")
	}
	return parts, err
}

// sendAnswer publishes one answer for agent and flush-checks it: the publish is
// buffered, so only the flush's round trip says whether the server took it, and
// an answer that cannot go out must not look answered: false then. A permanent
// refusal of the answer subject sets Failure, so /healthz names a bridge that
// cannot answer, and the run goes on: the rest of the bridge must not go down
// with it. Any other async error is only debug, since the connection's last
// error may be another subject's.
func (r *runner) sendAnswer(ctx context.Context, agent string, a Answer) bool {
	subject := answerSubject(agent) + ".req." + a.Request
	if err := r.publish(ctx, subject, a); err != nil {
		if r.throttle("answer:" + subject) {
			r.log.Warn("requests: answer", "subject", clip(subject), "error", clip(err.Error()))
		}
		return false
	}
	err := r.nc.LastError()
	if err == nil {
		return true
	}
	action, refused, ok := violation(err)
	if ok && action == "publish" && refused == subject {
		r.h.setFailure(fmt.Errorf("answer on %s: %w", subject, err))
		if r.throttle("answer:" + subject) {
			r.log.Error("requests: the answer subject is refused; the bridge keeps running, the agent gets no answer",
				"subject", clip(subject), "error", clip(err.Error()))
		}
		return false
	}
	r.log.Debug("requests: answer", "subject", clip(subject), "error", clip(err.Error()))
	return true
}

// publish sends one answer and waits until the server has it: at most flushMax,
// and no longer than ctx where that has a deadline (a lane's). Without one the
// run's end does not cut the wait short.
func (r *runner) publish(ctx context.Context, subject string, a Answer) error {
	body, err := json.Marshal(a)
	if err != nil {
		return err
	}
	if err := r.nc.PublishMsg(&nats.Msg{Subject: subject, Data: body, Header: a.Header}); err != nil {
		return err
	}
	if _, ok := ctx.Deadline(); !ok {
		return r.nc.FlushTimeout(flushMax)
	}
	ctx, cancel := context.WithTimeout(ctx, flushMax)
	defer cancel()
	return r.nc.FlushWithContext(ctx)
}

// allow takes one token from the agent's bucket: burstFactor*rate requests at
// once, refilled at rate a second. A dropped request costs no token.
func (r *runner) allow(agent string, now time.Time) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	burst := float64(r.rate * burstFactor)
	b := r.tokens[agent]
	if b == nil {
		if len(r.tokens) >= 1024 { // an agent list, not a log: drop the idle ones
			r.pruneLocked(now)
		}
		b = &bucket{tokens: burst, last: now}
		r.tokens[agent] = b
	}
	b.tokens += now.Sub(b.last).Seconds() * float64(r.rate)
	if b.tokens > burst {
		b.tokens = burst
	}
	b.last = now
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

// pruneLocked drops the buckets and the warnings that have refilled or
// expired, so neither map grows with every agent the bridge ever saw.
func (r *runner) pruneLocked(now time.Time) {
	for agent, b := range r.tokens {
		if now.Sub(b.last) > time.Minute {
			delete(r.tokens, agent)
		}
	}
	for key, at := range r.warned {
		if now.Sub(at) > warnEvery {
			delete(r.warned, key)
		}
	}
}

// throttle reports whether a warning about key may be written now, and
// records it: one line per key per warnEvery. The caller builds the line only
// when it says yes, so a flood allocates nothing and the log keeps its bounds.
func (r *runner) throttle(key string) bool {
	now := time.Now()
	r.mu.Lock()
	defer r.mu.Unlock()
	if last, ok := r.warned[key]; ok && now.Sub(last) < warnEvery {
		return false
	}
	if len(r.warned) >= 1024 { // an agent list, not a log: drop the expired ones
		r.pruneLocked(now)
	}
	r.warned[key] = now
	return true
}

// subject checks the subject alone, before any body is read: exactly the
// prefix, the kind and the agent. The agent is the subject's last token, never
// a body field.
func (h *Handler) subject(subject string) (agent, kind, who string, err error) {
	tokens := strings.Split(subject, ".")
	if tokens[0] != h.Prefix {
		return "", "", "", fmt.Errorf("subject is no %s.<kind>.<agent>", h.Prefix)
	}
	if len(tokens) == 4 && tokens[1] == "chatlinks" {
		// the console's chat link request (#796): the asker is the person's login,
		// under the anchor the credential fixes; the piece checks the anchor against
		// the home's owner and members
		who, agent = tokens[2], tokens[3]
		if !anchorRE.MatchString(who) || !personLoginRE.MatchString(agent) {
			return "", "", "", fmt.Errorf("chatlinks is asked by a person's anchor and login")
		}
		return agent, "chatlinks", who, nil
	}
	if len(tokens) != 3 {
		return "", "", "", fmt.Errorf("subject is no %s.<kind>.<agent>", h.Prefix)
	}
	kind, agent = tokens[1], tokens[2]
	if !kindOK(kind) {
		return "", "", "", fmt.Errorf("kind %q is not history, file, header, permission, goal, dm, persondm or chatlinks", kind)
	}
	if kind == "chatlinks" {
		// the console's chat link request is a person's alone: its anchor and login
		return "", "", "", fmt.Errorf("chatlinks is asked by a person's anchor and login")
	}
	if personLoginRE.MatchString(agent) {
		// only the console's chat link request is a person login's; every other kind is
		// an agent's alone, and an agent named in that form loses its answers to a
		// subject it cannot read
		return "", "", "", fmt.Errorf("kind %q is an agent's, not a person login's", kind)
	}
	if !agentRE.MatchString(agent) {
		return "", "", "", fmt.Errorf("agent %q is no agent name", agent)
	}
	return agent, kind, "", nil
}

// body checks the rest of one message, once the rate let it through: a body
// within the kind's limit, of v 1, whose kind is the subject's and whose
// request id has the one shape.
func (h *Handler) body(m *nats.Msg, kind, agent string) (Request, error) {
	var req Request
	limit := maxBody
	if kind == "file" {
		limit = maxFileBody
	}
	if len(m.Data) > limit {
		return req, fmt.Errorf("body is %d bytes, more than the %d a %s request may carry",
			len(m.Data), limit, kind)
	}
	if err := json.Unmarshal(m.Data, &req); err != nil {
		return req, fmt.Errorf("body: %w", err)
	}
	switch {
	case req.V != 1:
		return req, fmt.Errorf("body v %d is not 1", req.V)
	case !requestRE.MatchString(req.Request):
		return req, fmt.Errorf("request %q is no 16 characters of a-z0-9", req.Request)
	case req.Kind != kind:
		return req, fmt.Errorf("body kind %q is not the subject's %q", req.Kind, kind)
	}
	return req, nil
}

// busy answers a request the rate refused. The request id is in the body, so
// the envelope is decoded for it - but only up to maxBody, so a flood pays the
// rate check and at most a small decode; a larger body is only logged.
// sendBusy answers a rate-refused request off the receive loop: the decode and the
// flush-check of a busy answer are the slow part, and a flood must not hold the
// subscription. A full busy pool only logs, never blocks the loop.
func (r *runner) sendBusy(m *nats.Msg, agent, kind string) {
	select {
	case r.busyCh <- struct{}{}:
		go func() {
			defer func() { <-r.busyCh }()
			r.busyAnswer(m, agent, kind)
		}()
	default:
		if r.throttle("busy:" + agent) {
			r.log.Warn("requests: busy, no answer went out", "agent", clip(agent))
		}
	}
}

// busyJob is the same for a validated request, whose answer is already built.
func (r *runner) busyJob(agent string, a Answer) {
	select {
	case r.busyCh <- struct{}{}:
		go func() {
			defer func() { <-r.busyCh }()
			r.sendAnswer(context.Background(), agent, a)
		}()
	default:
		if r.throttle("busy:" + agent) {
			r.log.Warn("requests: busy, no answer went out", "agent", clip(agent))
		}
	}
}

func (r *runner) busyAnswer(m *nats.Msg, agent, kind string) {
	if len(m.Data) > maxBody {
		return
	}
	var envelope struct {
		Request string `json:"request"`
	}
	if err := json.Unmarshal(m.Data, &envelope); err != nil || !requestRE.MatchString(envelope.Request) {
		return
	}
	r.sendAnswer(context.Background(), agent, Answer{V: 1, Request: envelope.Request, Kind: kind, Part: 1, Last: true,
		Error: "busy: too many requests, ask again"})
}

// violationRE is the server's -ERR for a refused subject. nats.go keeps the
// text in LastError; only a subscription's subject comes as a field.
var violationRE = regexp.MustCompile(`Permissions Violation for (Publish|Subscription) to "([^"]+)"`)

// violation splits a refused subject's error into the action ("publish" or
// "subscription", lower case) and the subject. ok is false for any other
// error.
func violation(err error) (action, subject string, ok bool) {
	if !errors.Is(err, nats.ErrPermissionViolation) {
		return "", "", false
	}
	m := violationRE.FindStringSubmatch(err.Error())
	if len(m) < 3 {
		return "", "", false
	}
	return strings.ToLower(m[1]), m[2], true
}

// lastToken is a subject's last token, the key a refusal is throttled by.
func lastToken(subject string) string {
	if i := strings.LastIndex(subject, "."); i >= 0 {
		return subject[i+1:]
	}
	return subject
}

// clip shortens a logged value to clipRunes runes plus an ellipsis.
func clip(s string) string { return clipN(s, clipRunes) }

// clipN shortens s to n runes plus an ellipsis.
func clipN(s string, n int) string {
	runes := []rune(s)
	if len(runes) <= n {
		return s
	}
	return string(runes[:n]) + "..."
}
