package app

// RT-6.61 (ADR-043 point 3 and 7): the operator's list refuses the start at a bad line by its
// number and when it is or holds a role group; the start says when the member group is no group
// of the realm, or when the realm client is missing.

import (
	"bytes"
	"context"
	"errors"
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

func TestTheHomeGroupsListIsReadAtTheStart(t *testing.T) {
	s, _, err := LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "# teams\n/teams/alpha\n/Team Blue\n"),
		"CB_AUTH_HOME_GROUP_PARENT": "/projects"}))
	if err != nil || !s.HomeGroups.Allows("/Team Blue") || !s.HomeGroups.Allows("/projects/x") || s.HomeGroups.Allows("/other") {
		t.Fatalf("%v", err)
	}
	if s, _, err := LoadSettings(env(nil)); err != nil || s.HomeGroups.On() {
		t.Fatalf("without the settings groups are on: %v", err)
	}
	_, _, err = LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "/teams/alpha\n/teams/beta \n")}))
	if !errors.Is(err, ErrConfig) || !strings.Contains(err.Error(), "line 2") {
		t.Fatalf("a bad line: %v", err)
	}
	_, _, err = LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "/bus-members\n")}))
	if !errors.Is(err, ErrConfig) || !strings.Contains(err.Error(), "CB_AUTH_MEMBER_GROUP") {
		t.Fatalf("the member group listed: %v", err)
	}
	_, _, err = LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUP_PARENT": "/ops", "CB_AUTH_OPERATOR_GROUP": "/ops/console"}))
	if !errors.Is(err, ErrConfig) || !strings.Contains(err.Error(), "CB_AUTH_OPERATOR_GROUP") {
		t.Fatalf("a parent holding the operators' group: %v", err)
	}
	_, _, err = LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": filepath.Join(t.TempDir(), "none")}))
	if !errors.Is(err, ErrConfig) {
		t.Fatalf("a missing file: %v", err)
	}
}

type realmOf map[string][]string

func (r realmOf) GroupMembers(_ context.Context, path string) ([]string, error) {
	if subs, ok := r[path]; ok {
		return subs, nil
	}
	return nil, homegroups.ErrNoGroup
}

// The reviewer's first build point: a member group that is no group of the realm (a role that
// token.InGroup takes by its short name) is said clearly at the start.
func TestTheStartSaysWhenTheMemberGroupIsNoGroup(t *testing.T) {
	var logs bytes.Buffer
	log := slog.New(slog.NewTextHandler(&logs, nil))
	checkMemberGroup(context.Background(), homegroups.NewExpander(realmOf{"/bus-members": {"a"}}, "bus-members"), log)
	if !strings.Contains(logs.String(), "home groups on") || strings.Contains(logs.String(), "level=ERROR") {
		t.Fatalf("a real member group: %s", logs.String())
	}
	logs.Reset()
	checkMemberGroup(context.Background(), homegroups.NewExpander(realmOf{}, "bus-role"), log)
	if !strings.Contains(logs.String(), "level=ERROR") || !strings.Contains(logs.String(), "CB_AUTH_MEMBER_GROUP is no group of the realm") ||
		!strings.Contains(logs.String(), "read_as=/bus-role") {
		t.Fatalf("a role as the member group: %s", logs.String())
	}
}

func TestAllowedGroupsWithoutTheRealmClientWarnAtTheStart(t *testing.T) {
	var logs bytes.Buffer
	s, _, err := LoadSettings(env(map[string]string{"CB_AUTH_HOME_GROUPS_FILE": listFile(t, "/teams/alpha\n")}))
	if err != nil {
		t.Fatal(err)
	}
	if r := groupReader(context.Background(), s, nil, slog.New(slog.NewTextHandler(&logs, nil))); r != nil {
		t.Fatal("a reader without the realm client")
	}
	if !strings.Contains(logs.String(), "the realm client is not set") || !strings.Contains(logs.String(), "CB_AUTH_REALM_CLIENT_ID") {
		t.Fatalf("%s", logs.String())
	}
}
