package app

// The admin API runs on the login service's emergency brake (RT-6.39 step 4): newAdmin, the
// service's only way to the handler, takes the brake the callout asks and refuses to start
// without one.

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/admin"
	"github.com/dembaca/choirbus/services/auth/internal/callout"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

func TestTheAdminAPIRunsOnTheServicesEmergencyBrake(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	dir, err := directory.Open(ctx, jsLab(t), "", false)
	must(t, err)
	realm := testrealm.New(t)
	acfg := admin.Config{AdminGroup: testrealm.Group, MemberGroup: testrealm.MemberGroup}
	if _, err := newAdmin(acfg, nil, nil, realm.Verifier(), dir); err == nil || !strings.Contains(err.Error(), "emergency brake") {
		t.Fatalf("an admin API without the brake: %v", err)
	}
	path := filepath.Join(t.TempDir(), "brake")
	must(t, os.WriteFile(path, []byte("sub:sub-bob\n"), 0o600))
	h, err := newAdmin(acfg, nil, callout.NewBrake(path, nil), realm.Verifier(), dir)
	must(t, err)
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	for owner, code := range map[string]int{"bob": http.StatusForbidden, "carol": http.StatusOK} {
		req, err := http.NewRequestWithContext(ctx, "GET", srv.URL+"/v1/directory/channels", nil)
		must(t, err)
		req.Header.Set("Authorization", "Bearer "+realm.Token(owner, nil))
		resp, err := http.DefaultClient.Do(req)
		must(t, err)
		body, _ := io.ReadAll(resp.Body)
		_ = resp.Body.Close()
		if resp.StatusCode != code {
			t.Fatalf("%s: HTTP %d, want %d: %s", owner, resp.StatusCode, code, body)
		}
	}
}
