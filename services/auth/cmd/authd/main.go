// Command authd is the login service: agents log in with Keycloak's device
// flow and receive short-lived NATS credentials from it (ADR-014,
// docs/arc42/09-architecture-decisions.md).
//
// It reads its configuration, serves a health probe and, with CB_AUTH_NATS_URL
// set, answers the NATS server's auth callout; it stops on SIGINT or SIGTERM.
package main

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"syscall"

	"github.com/dembaca/choirbus/services/auth/internal/app"
	"github.com/dembaca/choirbus/services/auth/internal/config"
	"github.com/dembaca/choirbus/services/auth/internal/dircli"
	"github.com/dembaca/choirbus/services/auth/internal/envname"
	"github.com/dembaca/choirbus/services/auth/internal/httpserver"
	"github.com/dembaca/choirbus/services/auth/internal/metrics"
)

// Exit codes. 0 is a clean stop; 2 is a configuration the service refuses to
// start with; 1 is anything else.
const (
	exitOK          = 0
	exitFailure     = 1
	exitConfigError = 2
)

func main() {
	if code, ok := dispatch(os.Args, os.LookupEnv, os.Stdout, os.Stderr); ok {
		os.Exit(code)
	}
	os.Exit(run(os.LookupEnv))
}

// dispatch runs the directory command line when args (os.Args) ask for it
// (`authd dir …`); ok is false for the service.
func dispatch(args []string, lookup envname.Lookup, stdout, stderr io.Writer) (code int, ok bool) {
	if len(args) > 1 && args[1] == "dir" {
		return dircli.Main(args[2:], lookup, stdout, stderr), true
	}
	return 0, false
}

// run is main with the environment injected, so the configuration path is
// testable without touching the process environment.
func run(lookup envname.Lookup) int {
	// JSON from the first line on, a refused configuration included: one
	// format for everything this program writes.
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))

	// One reader for the process: each old name set beside its new name is
	// warned about once; one set alone refuses here.
	env := envname.New(lookup, logger.Warn)
	cfg, err := config.Load(env)
	if err != nil {
		logger.Error("configuration", "err", err.Error())
		return exitConfigError
	}
	callout, withCallout, err := app.LoadSettings(env)
	if err != nil {
		logger.Error("configuration", "err", err.Error())
		return exitConfigError
	}

	// The level is known only now; a fresh handler keeps the first line above
	// at its default level, which is the one an operator wants to see.
	logger = slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{
		Level: cfg.LogLevel,
	}))
	logger.Info("starting", "service", "authd", "version", httpserver.Version)
	if withCallout {
		// #428 way 2: the operator's CB_AUTH_LOBBY stays the setting; unset, the start says
		// what that costs (a session without a bot gets no lobby and falls back to a bot).
		app.WarnLobbyUnset(callout, logger)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	// Release the handler as soon as the stop begins, not when it ends: a
	// second signal during a slow stop then ends the program the usual way
	// instead of being swallowed, which is what an operator expects of
	// "press again to force".
	go func() {
		<-ctx.Done()
		stop()
	}()

	// Bind before announcing readiness: a taken port is a start failure, not
	// a line saying the service is up.
	ln, err := httpserver.Bind(cfg.ListenAddr)
	if err != nil {
		stop()
		logger.Error("bind", "addr", cfg.ListenAddr, "err", err.Error())
		return exitFailure
	}

	// The metrics page's own listener (ADR-044 point 3), bound before the start
	// is announced as well: an address it cannot take fails the start.
	reg, metricsDone, err := startMetrics(ctx, stop, cfg, logger)
	if err != nil {
		stop()
		_ = ln.Close()
		logger.Error("bind", "addr", cfg.MetricsListenAddr, "setting", "CB_AUTH_METRICS_LISTEN_ADDR", "err", err.Error())
		return exitFailure
	}
	callout.Metrics = reg

	srv := httpserver.New(httpserver.Config{Logger: logger})

	// The callout runs beside the health server; when it fails, the whole
	// service stops, so the platform restarts it rather than keeping a
	// healthy-looking process that issues nothing.
	calloutErr := make(chan error, 1)
	if withCallout {
		go func() {
			err := app.RunCallout(ctx, callout, logger)
			calloutErr <- err
			if err != nil {
				stop()
			}
		}()
	} else {
		logger.Warn("no auth callout: CB_AUTH_NATS_URL is not set")
		calloutErr <- nil
	}

	runErr := httpserver.Run(ctx, srv, ln, cfg.ShutdownTimeout, logger)
	stop() // the metrics page ends with the main listener, also when that one failed
	if err := cmp.Or(runErr, metricsDone()); err != nil {
		logger.Error("server", "err", err.Error())
		return exitFailure
	}
	if err := <-calloutErr; err != nil {
		logger.Error("auth callout", "err", err.Error())
		if errors.Is(err, app.ErrConfig) {
			return exitConfigError
		}
		return exitFailure
	}

	logger.Info("stopped")
	return exitOK
}

// startMetrics binds the metrics page's own listener when CB_AUTH_METRICS_LISTEN_ADDR
// is set and serves GET /metrics on it until ctx ends, without a token (ADR-044
// point 3; docs/arc42/08-crosscutting-concepts.md, section 8.4). It returns the
// page's registry (nil without the page) and a wait for the listener's end; a
// failure while serving stops the service. An address it cannot bind is the
// returned error.
func startMetrics(ctx context.Context, stop context.CancelFunc, cfg config.Config,
	logger *slog.Logger) (*metrics.Registry, func() error, error) {
	if cfg.MetricsListenAddr == "" {
		return nil, func() error { return nil }, nil
	}
	ln, err := httpserver.Bind(cfg.MetricsListenAddr)
	if err != nil {
		return nil, nil, err
	}
	reg := &metrics.Registry{}
	srv := httpserver.NewMetrics(httpserver.Config{Logger: logger}, metrics.Handler(reg))
	done := make(chan error, 1)
	go func() {
		err := httpserver.Run(ctx, srv, ln, cfg.ShutdownTimeout, logger)
		if err != nil {
			err = fmt.Errorf("metrics page: %w", err)
			stop()
		}
		done <- err
	}()
	return reg, func() error { return <-done }, nil
}
