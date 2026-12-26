package token

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"
)

// DefaultProbeEvery is how often the probe asks the realm's signing keys'
// address: once a minute, since the keys' own refresh (KeyRefresh) is hourly
// and says nothing between two fetches (ADR-044 point 1).
const DefaultProbeEvery = time.Minute

// Probe asks Keycloak, at the address of the realm's signing keys
// (Config.JWKSURL), whether it answers: an answer 200 that holds a key set
// with at least one key is up, anything else down. It fetches beside the
// verifier's keys (newKeys), never instead of them: the verifier's keys do not
// change by a probe. The login service shows it as the gauge
// choirbus_auth_keycloak_up.
//
// It uses the keys' own client: no redirect, at most maxJWKSBytes, the same
// timeout. The package never logs; OnChange hears of each change of state.
type Probe struct {
	url      string
	client   *http.Client
	onChange func(up bool, err error)

	mu    sync.Mutex
	up    bool
	known bool
}

// NewProbe returns a probe of cfg.JWKSURL, which is checked as New checks it.
// onChange, if set, hears of the first result and of every change after it,
// with the reason of a down; it must be safe for concurrent use.
func NewProbe(cfg Config, onChange func(up bool, err error)) (*Probe, error) {
	if err := checkURL(cfg.JWKSURL); err != nil {
		return nil, fmt.Errorf("token: probe: JWKSURL: %w", err)
	}
	return &Probe{url: cfg.JWKSURL, client: jwksClient(), onChange: onChange}, nil
}

// Up says whether the last probe was answered; false before the first one.
func (p *Probe) Up() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.up
}

// State is Up and whether a probe has been answered or failed yet: the status
// record waits for the first one (RT-6.66).
func (p *Probe) State() (up, known bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.up, p.known
}

// Run probes at once and then every every (DefaultProbeEvery when not
// positive) until ctx ends.
func (p *Probe) Run(ctx context.Context, every time.Duration) {
	if every <= 0 {
		every = DefaultProbeEvery
	}
	t := time.NewTicker(every)
	defer t.Stop()
	for ctx.Err() == nil { // a stop is no down: no check on an ended context
		_ = p.Check(ctx)
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}

// Check probes once and records the result; it returns the reason of a down.
// A probe cut off by the end of ctx (the service stopping) records nothing.
func (p *Probe) Check(ctx context.Context) error {
	fctx, cancel := context.WithTimeout(ctx, jwksTimeout)
	defer cancel()
	err := p.fetch(fctx)
	if ctx.Err() != nil {
		return ctx.Err()
	}
	p.mu.Lock()
	changed := !p.known || p.up != (err == nil)
	p.up, p.known = err == nil, true
	p.mu.Unlock()
	if changed && p.onChange != nil {
		p.onChange(err == nil, err)
	}
	return err
}

// errNoKeys: an answer that is no key set, or one without a key.
var errNoKeys = errors.New("the answer holds no signing key")

func (p *Probe) fetch(ctx context.Context) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, p.url, nil)
	if err != nil {
		return err
	}
	resp, err := p.client.Do(req)
	if err != nil {
		return err
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, resp.Body)
		return fmt.Errorf("answer %d", resp.StatusCode)
	}
	var set struct {
		Keys []json.RawMessage `json:"keys"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&set); err != nil {
		return fmt.Errorf("%w: %v", errNoKeys, err)
	}
	if len(set.Keys) == 0 {
		return errNoKeys
	}
	return nil
}
