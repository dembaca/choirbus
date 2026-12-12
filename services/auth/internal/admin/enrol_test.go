package admin

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// RT-6.50 step 1: a member of the bus's group the directory does not know yet is
// enrolled on their first person route (Config.Enrol, the callout's EnrolMember),
// since a member without a home cannot log an agent in (#863) and would never
// get to the console's Homes page otherwise. A token outside the group or
// without the realm role never reaches the hook; a refusal of the hook keeps the
// person out and writes nothing.
func TestConsoleEnrolsAMemberOnTheFirstRoute(t *testing.T) {
	var e *homesEnv
	var enrolled []string
	var fail error
	e = setupHomes(t, Config{Enrol: func(c context.Context, id token.Identity) error {
		enrolled = append(enrolled, id.Owner)
		if fail != nil {
			return fail
		}
		a := directory.Anchors{Store: e.store}
		if _, err := a.Anchor(c, id.Subject, id.Owner); err != nil {
			return err
		}
		return a.Account(c, id.Subject, id.Owner)
	}})

	// a member, unknown: enrolled once, let in, and not asked again
	e.send(t, "GET", "/v1/homes", e.console("newbie", false), "", 200)
	e.send(t, "GET", "/v1/homes", e.console("newbie", false), "", 200)
	if fmt.Sprint(enrolled) != "[newbie]" {
		t.Fatalf("enrolled %v, want newbie once", enrolled)
	}
	if _, _, known, err := e.store.Identity(ctx(t), "sub-newbie"); err != nil || !known {
		t.Fatalf("the directory does not hold newbie: %v %v", known, err)
	}

	// outside the group, or without the realm role: the hook is never asked
	outside := e.realm.Token("outsider", func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access"}}
		c["groups"] = []string{"other"}
	})
	e.send(t, "GET", "/v1/homes", outside, "", 403)
	noRole := e.realm.Token("norole", func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["groups"] = []string{"other", testrealm.MemberGroup}
	})
	e.send(t, "GET", "/v1/homes", noRole, "", 403)
	if len(enrolled) != 1 {
		t.Fatalf("the hook ran for %v", enrolled)
	}

	// a refusal of the hook: 403 with its reason, nothing written
	fail = errors.New("the emergency brake holds you")
	out := e.send(t, "GET", "/v1/homes", e.console("stopped", false), "", 403)
	if !strings.Contains(out, "not under the bus's login rule: the directory cannot enrol you: the emergency brake holds you") {
		t.Fatalf("%s", out)
	}
	if _, _, known, _ := e.store.Identity(ctx(t), "sub-stopped"); known {
		t.Fatal("a refused enrolment wrote an entry")
	}

	// the directory cannot be asked: 503, not a refusal
	fail = fmt.Errorf("%w: down", token.ErrDirectory)
	e.send(t, "GET", "/v1/homes", e.console("later", false), "", 503)
}
