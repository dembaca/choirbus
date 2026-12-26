package main

import (
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// Without the console's address the mirror writes no line under an ask that needs a signature
// (#1312), and nothing else would notice.
func TestAHomesMirrorGetsTheConsoleAddressAndThePropsPrefix(t *testing.T) {
	cfg := config.Config{ConsoleURL: "https://console.example", Prefix: "x_"}
	mr := withSettings(cfg, &mirror.Mirror{Home: "dev"})
	got := [3]string{mr.Console, mr.Prefix, mr.Home}
	if want := [3]string{cfg.ConsoleURL, cfg.Prefix, "dev"}; got != want {
		t.Fatalf("mirror's console, prefix and home: %q, want %q", got, want)
	}
}
