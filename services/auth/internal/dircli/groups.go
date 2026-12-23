package dircli

// `authd dir group ls|add|rm` (ADR-043 point 4, RT-6.61): an administrator's view and change of a
// home's Keycloak groups. A group added here is set under the home's owner, as the owner's own
// would be, and only from the operator's allowed list.

import (
	"encoding/json"
	"fmt"
	"strings"
)

type groupRow struct {
	Path          string   `json:"path"`
	Owner         string   `json:"owner"`
	By            string   `json:"by"`
	Allowed       bool     `json:"allowed"`
	Counts        bool     `json:"counts"`
	PreviousOwner bool     `json:"previous_owner"`
	Members       []string `json:"members"`
	MembersUnread bool     `json:"members_unread"`
}

type groupsView struct {
	Home          string     `json:"home"`
	State         string     `json:"state"`
	Groups        []groupRow `json:"groups"`
	Allowed       []string   `json:"allowed"`
	AllowedParent string     `json:"allowed_parent"`
	MembersListed bool       `json:"members_listed"`
	Note          string     `json:"note"`
}

// checkGroup validates `group ls <home>` and `group add|rm <home> <path>`.
func checkGroup(pos []string) error {
	words := map[string]int{"ls": 3, "add": 4, "rm": 4}
	if len(pos) < 2 || words[pos[1]] == 0 {
		return usageError("group wants ls, add or rm")
	}
	if len(pos) != words[pos[1]] {
		return usageError("group " + pos[1] + " wants a home, and add and rm one group path (quote a path with spaces)")
	}
	return nil
}

// group runs the command: ls reads the groups, add and rm change them over the revision just read
// (no revision: the record is created).
func (c *cli) group(pos []string) error {
	path := "/v1/admin/homes/" + esc(pos[2]) + "/groups"
	cur, err := c.call("GET", path, nil, nil)
	if err != nil || pos[1] == "ls" {
		return c.printGroups(cur, err)
	}
	b := map[string][]string{"add": {}, "remove": {}}
	if pos[1] == "add" {
		b["add"] = []string{pos[3]}
	} else {
		b["remove"] = []string{pos[3]}
	}
	hdr := map[string]string{}
	if cur.etag != "" {
		hdr["If-Match"] = cur.etag
	}
	r, err := c.call("PATCH", path, hdr, b)
	return c.printGroups(r, err)
}

func (c *cli) printGroups(r reply, err error) error {
	if err != nil {
		return err
	}
	if c.s.json {
		return c.raw(r.body)
	}
	var v groupsView
	if err := json.Unmarshal(r.body, &v); err != nil {
		return fmt.Errorf("the server's answer is not a home's groups")
	}
	fmt.Fprintf(c.out, "home %s (%s)\n", clean(v.Home), clean(v.State))
	for _, g := range v.Groups {
		fmt.Fprintf(c.out, "  %s  %s\n", clean(g.Path), groupWords(g))
	}
	if len(v.Groups) == 0 {
		fmt.Fprintln(c.out, "  no groups")
	}
	fmt.Fprintf(c.out, "allowed: %s\n", allowedText(v))
	if v.Note != "" {
		fmt.Fprintf(c.out, "warning: %s\n", clean(v.Note))
	}
	return nil
}

// groupWords says whether a group counts and why not, and its people where they were read.
func groupWords(g groupRow) string {
	var w []string
	switch {
	case g.Counts:
		w = append(w, "counts")
	case !g.Allowed:
		w = append(w, "no longer allowed")
	case g.PreviousOwner:
		w = append(w, "set by a previous owner: the owner confirms or removes it")
	default:
		w = append(w, "does not count while the home is not open")
	}
	w = append(w, "set by "+clean(g.By))
	if g.MembersUnread {
		w = append(w, "members unread")
	} else if g.Counts && g.Members != nil {
		w = append(w, "members: "+strings.Join(cleanAll(g.Members), ", "))
	}
	return strings.Join(w, "; ")
}

func allowedText(v groupsView) string {
	parts := cleanAll(v.Allowed)
	if v.AllowedParent != "" {
		parts = append(parts, "everything below "+clean(v.AllowedParent))
	}
	if len(parts) == 0 {
		return "none (CB_AUTH_HOME_GROUPS_FILE and CB_AUTH_HOME_GROUP_PARENT are unset)"
	}
	return strings.Join(parts, ", ")
}
