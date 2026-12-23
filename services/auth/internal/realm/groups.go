package realm

// A home group's direct members (ADR-043 point 7, RT-6.61), through the same view-users right as
// the orphan check: the group's id by its full path, then its members. Only direct members: no
// parameter of Keycloak 26.4.2's members query brings in a subgroup's (tested for the ADR).

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strconv"
	"strings"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

// GroupMembers are the `sub`s of the group's direct members, the group named by its full path.
// homegroups.ErrNoGroup when the realm has no group there, homegroups.ErrTooMany past
// homegroups.MaxGroupMembers; any other answer is an error, never a shorter list.
func (c *Client) GroupMembers(ctx context.Context, path string) ([]string, error) {
	if err := homegroups.CheckPath(path); err != nil {
		return nil, err
	}
	id, err := c.groupID(ctx, path)
	if err != nil {
		return nil, err
	}
	q := "?briefRepresentation=true&first=0&max=" + strconv.Itoa(homegroups.MaxGroupMembers+1)
	code, body, err := c.get(ctx, adminRead{path: "/groups/" + url.PathEscape(id) + "/members" + q, what: "realm group members"})
	if err != nil {
		return nil, err
	}
	if code != http.StatusOK {
		return nil, fmt.Errorf("realm group members: status %d", code)
	}
	return memberIDs(body)
}

// memberIDs reads the members query's answer.
func memberIDs(body []byte) ([]string, error) {
	var users []struct {
		ID string `json:"id"`
	}
	if err := json.Unmarshal(body, &users); err != nil {
		return nil, fmt.Errorf("realm group members: unreadable answer")
	}
	if len(users) > homegroups.MaxGroupMembers {
		return nil, homegroups.ErrTooMany
	}
	out := make([]string, 0, len(users))
	for _, u := range users {
		if u.ID == "" {
			return nil, fmt.Errorf("realm group members: a member without an id")
		}
		out = append(out, u.ID)
	}
	return out, nil
}

// groupID is the id of the group at path, each segment percent-encoded (a space as %20, never
// "+"), checked against the path the realm answers with.
func (c *Client) groupID(ctx context.Context, path string) (string, error) {
	segs := strings.Split(path[1:], "/")
	for i, s := range segs {
		segs[i] = url.PathEscape(s)
	}
	code, body, err := c.get(ctx, adminRead{path: "/group-by-path/" + strings.Join(segs, "/"), what: "realm group"})
	switch {
	case err != nil:
		return "", err
	case code == http.StatusNotFound:
		return "", homegroups.ErrNoGroup
	case code != http.StatusOK:
		return "", fmt.Errorf("realm group: status %d", code)
	}
	var g struct {
		ID   string `json:"id"`
		Path string `json:"path"`
	}
	if err := json.Unmarshal(body, &g); err != nil || g.ID == "" {
		return "", fmt.Errorf("realm group: unreadable answer")
	}
	if g.Path != path {
		return "", fmt.Errorf("%w: the realm answered for another path", homegroups.ErrNoGroup)
	}
	return g.ID, nil
}
