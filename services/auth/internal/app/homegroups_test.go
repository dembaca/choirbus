package app

// RT-6.61 (ADR-043 point 3 and 7): the operator's list refuses the start at a bad line by its
// number and when it is or holds a role group; the start says when the member group is no group
// of the realm, or when the realm client is missing.

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

func listFile(t *testing.T, text string) string {
	t.Helper()
	f := filepath.Join(t.TempDir(), "home-groups")
	if err := os.WriteFile(f, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return f
}

// want fails the test with the message when ok is false.
func want(t *testing.T, ok bool, format string, args ...any) {
	t.Helper()
	if !ok {
		t.Errorf(format, args...)
	}
}

// must stops the test at an unexpected error.
func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// loadErr is the error LoadSettings gives for the environment.
func loadErr(over map[string]string) error {
	_, _, err := LoadSettings(env(over))
	return err
}

// wantConfig checks that err is a configuration error whose text holds part.
func wantConfig(t *testing.T, err error, part string) {
	t.Helper()
	want(t, errors.Is(err, ErrConfig), "not a config error: %v", err)
	want(t, part == "" || strings.Contains(fmt.Sprint(err), part), "%v, want %q in it", err, part)
}

func TestTheHomeGroupsListIsReadAtTheStart(t *testing.T) {
	s, _, err := LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "# teams\n/teams/alpha\n/Team Blue\n"),
		"CB_AUTH_HOME_GROUP_PARENT": "/projects"}))
	must(t, err)
	want(t, s.HomeGroups.Allows("/Team Blue"), "the listed group is refused")
	want(t, s.HomeGroups.Allows("/projects/x"), "a group below the parent is refused")
	want(t, !s.HomeGroups.Allows("/other"), "an unlisted group is allowed")
	s, _, err = LoadSettings(env(nil))
	must(t, err)
	want(t, !s.HomeGroups.On(), "without the settings groups are on")
}

func TestTheHomeGroupsListRefusesWhatItShould(t *testing.T) {
	for name, c := range map[string]struct {
		over map[string]string
		part string
	}{
		"a bad line":       {map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "/teams/alpha\n/teams/beta \n")}, "line 2"},
		"the member group": {map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "/bus-members\n")}, "CB_AUTH_MEMBER_GROUP"},
		"a parent holding the operators' group": {map[string]string{"CB_AUTH_HOME_GROUP_PARENT": "/ops",
			"CB_AUTH_OPERATOR_GROUP": "/ops/console"}, "CB_AUTH_OPERATOR_GROUP"},
		"a missing file": {map[string]string{"CB_AUTH_HOME_GROUPS_FILE": filepath.Join(t.TempDir(), "none")}, ""},
	} {
		t.Run(name, func(t *testing.T) { wantConfig(t, loadErr(c.over), c.part) })
	}
}

type realmOf map[string][]string

func (r realmOf) MemberGroupMembers(ctx context.Context, path string) ([]string, error) {
	return r.GroupMembers(ctx, path)
}

func (r realmOf) GroupMembers(_ context.Context, path string) ([]string, error) {
	if subs, ok := r[path]; ok {
		return subs, nil
	}
	return nil, homegroups.ErrNoGroup
}

// logHas checks that the log holds each of the parts.
func logHas(t *testing.T, logs *bytes.Buffer, parts ...string) {
	t.Helper()
	for _, p := range parts {
		want(t, strings.Contains(logs.String(), p), "%q not in the log: %s", p, logs)
	}
}

// The reviewer's first build point: a member group that is no group of the realm (a role that
// token.InGroup takes by its short name) is said clearly at the start.
func TestTheStartSaysWhenTheMemberGroupIsNoGroup(t *testing.T) {
	var logs bytes.Buffer
	log := slog.New(slog.NewTextHandler(&logs, nil))
	checkMemberGroup(context.Background(), homegroups.NewExpander(realmOf{"/bus-members": {"a"}}, "bus-members"), log)
	logHas(t, &logs, "home groups on", "member_group_size=1", "bound=50000")
	want(t, !strings.Contains(logs.String(), "level=ERROR"), "a real member group: %s", &logs)
	logs.Reset()
	checkMemberGroup(context.Background(), homegroups.NewExpander(realmOf{}, "bus-role"), log)
	logHas(t, &logs, "level=ERROR", "CB_AUTH_MEMBER_GROUP is no group of the realm", "read_as=/bus-role")
}

func TestAllowedGroupsWithoutTheRealmClientWarnAtTheStart(t *testing.T) {
	var logs bytes.Buffer
	s, _, err := LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "/teams/alpha\n")}))
	must(t, err)
	r := groupReader(context.Background(), s, nil, slog.New(slog.NewTextHandler(&logs, nil)))
	if r != nil {
		t.Fatal("a reader without the realm client")
	}
	logHas(t, &logs, "the realm client is not set", "CB_AUTH_REALM_CLIENT_ID")
}
