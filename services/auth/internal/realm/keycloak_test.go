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
	k := startKeycloak(t)
	k.issuer = keycloakIssuer(t, k)
	waitKeycloak(t, k)
	return k.issuer
}

// container is the Keycloak container's name and, once known, its realm's issuer.
type container struct{ name, issuer string }

// startKeycloak runs the container, removes it at the end and gives its name.
func startKeycloak(t *testing.T) container {
	t.Helper()
	realmFile, err := filepath.Abs("testdata/realm-groups.json")
	must(t, err)
	name := fmt.Sprintf("cb-realm-groups-%d", time.Now().UnixNano())
	out, err := exec.Command("docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::8080",
		"-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin", "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD=admin-test-only",
		"-v", realmFile+":/opt/keycloak/data/import/realm-groups.json:ro", keycloakImage, "start-dev", "--import-realm").CombinedOutput()
	if err != nil {
		t.Fatalf("docker run: %v %s", err, out)
	}
	t.Cleanup(func() { _ = exec.Command("docker", "rm", "-f", name).Run() })
	return container{name: name}
}

// keycloakIssuer is the realm's issuer on the container's published port.
func keycloakIssuer(t *testing.T, k container) string {
	t.Helper()
	port, err := exec.Command("docker", "port", k.name, "8080/tcp").Output()
	must(t, err)
	addr := strings.TrimSpace(strings.Split(string(port), "\n")[0])
	return "http://127.0.0.1:" + addr[strings.LastIndex(addr, ":")+1:] + "/realms/groups"
}

// keycloakUp is whether the realm's discovery document is served.
func keycloakUp(k container) bool {
	resp, err := http.Get(k.issuer + "/.well-known/openid-configuration")
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusOK
}

// waitKeycloak waits for the realm and stops the test with the container's logs when it does not come.
func waitKeycloak(t *testing.T, k container) {
	t.Helper()
	deadline := time.Now().Add(150 * time.Second)
	for !keycloakUp(k) {
		if time.Now().After(deadline) {
			logs, _ := exec.Command("docker", "logs", "--tail", "30", k.name).CombinedOutput()
			t.Fatalf("Keycloak did not start: %s", logs)
		}
		time.Sleep(time.Second)
	}
}

const ann, bob, cat, dan = "0a000000-0000-4000-8000-00000000000a", "0b000000-0000-4000-8000-00000000000b",
	"0c000000-0000-4000-8000-00000000000c", "0d000000-0000-4000-8000-00000000000d"

// wantPeople checks the group's direct members, sorted.
func wantPeople(t *testing.T, c *Client, path string, people []string) {
	t.Helper()
	got, err := membersOf(c, path)
	slices.Sort(got)
	want(t, err == nil && slices.Equal(got, people), "%s: %v %v, want %v", path, got, err, people)
}

func TestAHomeGroupsPeopleFromARealKeycloak(t *testing.T) {
	issuer := liveKeycloak(t)
	c, err := New(Config{Issuer: issuer, ClientID: "authd-realm", Secret: "authd-realm-test-only"})
	must(t, err)
	wantPeople(t, c, "/teams/alpha", []string{ann, bob}) // direct members only: cat is in its subgroup
	wantPeople(t, c, "/teams/alpha/sub", []string{cat})
	wantPeople(t, c, "/teams/alpha/with space", []string{dan})
	wantPeople(t, c, "/Team Blue", []string{dan})
	wantPeople(t, c, "/bus-members", []string{ann, cat, dan})
	_, err = membersOf(c, "/teams/none")
	want(t, errors.Is(err, homegroups.ErrNoGroup), "a missing group: %v", err)
	ctx := context.Background()
	e := homegroups.NewExpander(c, "bus-members")
	_, err = e.CheckMemberGroup(ctx)
	must(t, err)
	got, err := e.GroupMembers(ctx, "/teams/alpha")
	if err != nil || !slices.Equal(got, []string{ann}) {
		t.Fatalf("bob is not in the member group: %v %v", got, err)
	}
	// a realm role passes token.InGroup by its short name, but is no group
	_, err = homegroups.NewExpander(c, "bus-role").CheckMemberGroup(ctx)
	if !errors.Is(err, homegroups.ErrNoGroup) {
		t.Fatalf("a role as the member group: %v", err)
	}
}
