package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/metrics"
)

// bridgeMetrics is what the bridge's metrics page reads at each scrape
// (ADR-044): counts only, and no label names a person, agent or home.
type bridgeMetrics struct {
	nats, mattermost func() bool
	health           *health
	oldest           func() (time.Time, bool) // the oldest undelivered post's start
}

func flag(on bool) float64 {
	if on {
		return 1
	}
	return 0
}

func gauge(name, help string, v float64) metrics.Family {
	return metrics.Family{Name: name, Help: help, Type: "gauge", Samples: []metrics.Sample{{Value: v}}}
}

func (m bridgeMetrics) families() []metrics.Family {
	var age float64
	if since, ok := m.oldest(); ok {
		age = max(0, time.Since(since).Seconds())
	}
	to := func(name string, on bool) metrics.Sample {
		return metrics.Sample{Labels: []metrics.Label{{Name: "to", Value: name}}, Value: flag(on)}
	}
	return []metrics.Family{
		{Name: "choirbus_bridge_connected", Help: "Whether the bridge's connection is up.", Type: "gauge",
			Samples: []metrics.Sample{to("nats", m.nats()), to("mattermost", m.mattermost())}},
		gauge("choirbus_bridge_homes_stuck", "Homes that have been retrying for too long or whose reader stopped.",
			float64(m.health.stuck.Load())),
		gauge("choirbus_bridge_failed", "Whether a part the bridge cannot run without has stopped.",
			flag(m.health.failed.Load())),
		gauge("choirbus_bridge_oldest_undelivered_seconds",
			"Age of the oldest bus post not yet in Mattermost, 0 with none.", age),
	}
}

// ServeHTTP serves GET and HEAD /metrics, and nothing else.
func (m bridgeMetrics) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/metrics" {
		http.NotFound(w, r)
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	_ = metrics.Write(w, m.families()) // a scraper that went away: nothing to do
}

// serve opens the main listener and, when its address is set, the metrics
// page's own (no token: it holds counts only). An address that cannot be bound
// ends the start. stop shuts both down.
func serve(cfg config.Config, main, page http.Handler, log *slog.Logger) (stop func(), err error) {
	listeners := []struct {
		name, addr string
		handler    http.Handler
	}{
		{"CB_BRIDGE_LISTEN_ADDR", cfg.Listen, main},
		{"CB_BRIDGE_METRICS_LISTEN_ADDR", cfg.MetricsListen, page},
	}
	var servers []*http.Server
	stop = func() {
		for _, srv := range servers {
			_ = srv.Shutdown(context.Background())
		}
	}
	for _, l := range listeners {
		if l.addr == "" {
			continue // the metrics page is off; the main address has a default
		}
		ln, err := net.Listen("tcp", l.addr)
		if err != nil {
			stop()
			return nil, fmt.Errorf("%s: %w", l.name, err)
		}
		srv := &http.Server{Handler: l.handler, ReadHeaderTimeout: 5 * time.Second,
			ReadTimeout: 30 * time.Second, IdleTimeout: 120 * time.Second}
		servers = append(servers, srv)
		go func() {
			if err := srv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
				log.Error("bridge: listener stopped", "setting", l.name, "error", err)
			}
		}()
	}
	return stop, nil
}
