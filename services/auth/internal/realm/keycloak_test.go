package realm

// RT-6.61 against a real Keycloak 26.4.2 (the version the repo pins), as mcp/tests/test_login_keycloak.py
// runs one: skipped unless CB_TEST_KEYCLOAK=1, and with it no docker is a failure. The container's
// port is bound to 127.0.0.1 only and the container is removed at the end.

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

const keycloakImage = "quay.io/keycloak/keycloak:26.4.2"

func liveKeycloak(t *testing.T) string {
	t.Helper()
	if os.Getenv("CB_TEST_KEYCLOAK") != "1" {
		t.Skip("CB_TEST_KEYCLOAK=1 runs it against a Keycloak container")
	}
	if exec.Command("docker", "info").Run() != nil {
		t.Fatal("CB_TEST_KEYCLOAK=1 is set but docker is not available")
	}
	realmFile, err := filepath.Abs("testdata/realm-groups.json")
	if err != nil {
		t.Fatal(err)
	}
	name := fmt.Sprintf("cb-realm-groups-%d", time.Now().UnixNano())
	out, err := exec.Command("docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::8080",
		"-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin", "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD=admin-test-only",
		"-v", realmFile+":/opt/keycloak/data/import/realm-groups.json:ro", keycloakImage, "start-dev", "--import-realm").CombinedOutput()
	if err != nil {
		t.Fatalf("docker run: %v %s", err, out)
	}
	t.Cleanup(func() { _ = exec.Command("docker", "rm", "-f", name).Run() })
	port, err := exec.Command("docker", "port", name, "8080/tcp").Output()
	if err != nil {
		t.Fatal(err)
	}
	addr := strings.TrimSpace(strings.Split(string(port), "\n")[0])
	issuer := "http://127.0.0.1:" + addr[strings.LastIndex(addr, ":")+1:] + "/realms/groups"
	for deadline := time.Now().Add(150 * time.Second); ; {
		if resp, err := http.Get(issuer + "/.well-known/openid-configuration"); err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return issuer
			}
		}
		if time.Now().After(deadline) {
			logs, _ := exec.Command("docker", "logs", "--tail", "30", name).CombinedOutput()
			t.Fatalf("Keycloak did not start: %s", logs)
		}
		time.Sleep(time.Second)
	}
}

func TestAHomeGroupsPeopleFromARealKeycloak(t *testing.T) {
	issuer := liveKeycloak(t)
	c, err := New(Config{Issuer: issuer, ClientID: "authd-realm", Secret: "authd-realm-test-only"})
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	const ann, bob, cat, dan = "0a000000-0000-4000-8000-00000000000a", "0b000000-0000-4000-8000-00000000000b",
		"0c000000-0000-4000-8000-00000000000c", "0d000000-0000-4000-8000-00000000000d"
	for path, want := range map[string][]string{
		"/teams/alpha":            {ann, bob}, // direct members only: cat is in its subgroup
		"/teams/alpha/sub":        {cat},
		"/teams/alpha/with space": {dan},
		"/Team Blue":              {dan},
		"/bus-members":            {ann, cat, dan},
	} {
		got, err := c.GroupMembers(ctx, path)
		slices.Sort(got)
		if err != nil || !slices.Equal(got, want) {
			t.Errorf("%s: %v %v, want %v", path, got, err, want)
		}
	}
	if _, err := c.GroupMembers(ctx, "/teams/none"); !errors.Is(err, homegroups.ErrNoGroup) {
		t.Errorf("a missing group: %v", err)
	}
	e := homegroups.NewExpander(c, "bus-members")
	if err := e.CheckMemberGroup(ctx); err != nil {
		t.Fatalf("the member group: %v", err)
	}
	if got, err := e.GroupMembers(ctx, "/teams/alpha"); err != nil || !slices.Equal(got, []string{ann}) {
		t.Fatalf("bob is not in the member group: %v %v", got, err)
	}
	// a realm role passes token.InGroup by its short name, but is no group
	if err := homegroups.NewExpander(c, "bus-role").CheckMemberGroup(ctx); !errors.Is(err, homegroups.ErrNoGroup) {
		t.Fatalf("a role as the member group: %v", err)
	}
}
