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
	if mr.Console != cfg.ConsoleURL || mr.Prefix != cfg.Prefix || mr.Home != "dev" {
		t.Fatalf("mirror: console %q, prefix %q, home %q", mr.Console, mr.Prefix, mr.Home)
	}
}
