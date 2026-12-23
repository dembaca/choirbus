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

// memberPage is how many members one read of the members query asks for.
const memberPage = 500

// GroupMembers are the `sub`s of a home group's enabled direct members, the group named by its
// full path. homegroups.ErrNoGroup when the realm has no group there, homegroups.ErrTooMany past
// homegroups.MaxGroupMembers; any other answer is an error, never a shorter list.
func (c *Client) GroupMembers(ctx context.Context, path string) ([]string, error) {
	return c.membersUpTo(ctx, path, homegroups.MaxGroupMembers)
}

// MemberGroupMembers are those of the bus's member group, read alike up to
// homegroups.MaxMemberGroup.
func (c *Client) MemberGroupMembers(ctx context.Context, path string) ([]string, error) {
	return c.membersUpTo(ctx, path, homegroups.MaxMemberGroup)
}

// membersUpTo reads the group's members page by page, homegroups.ErrTooMany once more than bound
// are read (a disabled user counts toward it, but is not answered).
func (c *Client) membersUpTo(ctx context.Context, path string, bound int) ([]string, error) {
	if err := homegroups.CheckPath(path); err != nil {
		return nil, err
	}
	id, err := c.groupID(ctx, path)
	if err != nil {
		return nil, err
	}
	var out []string
	for first := 0; first <= bound; first += memberPage {
		p, err := c.membersPage(ctx, id, first)
		if err != nil {
			return nil, err
		}
		out = append(out, p.ids...)
		if first+p.read > bound {
			return nil, homegroups.ErrTooMany
		}
		if p.read < memberPage {
			return out, nil
		}
	}
	return nil, homegroups.ErrTooMany
}

// page is one answer of the members query: the enabled members' ids and how many it held.
type page struct {
	ids  []string
	read int
}

// membersPage reads the members of group id from first on.
func (c *Client) membersPage(ctx context.Context, id string, first int) (page, error) {
	q := "?briefRepresentation=true&first=" + strconv.Itoa(first) + "&max=" + strconv.Itoa(memberPage)
	code, body, err := c.get(ctx, adminRead{path: "/groups/" + url.PathEscape(id) + "/members" + q, what: "realm group members"})
	if err != nil {
		return page{}, err
	}
	if code != http.StatusOK {
		return page{}, fmt.Errorf("realm group members: status %d", code)
	}
	return memberIDs(body)
}

// memberIDs reads the members query's answer; a user disabled in the realm is left out.
func memberIDs(body []byte) (page, error) {
	var users []struct {
		ID      string `json:"id"`
		Enabled *bool  `json:"enabled"`
	}
	if err := json.Unmarshal(body, &users); err != nil {
		return page{}, fmt.Errorf("realm group members: unreadable answer")
	}
	p := page{read: len(users)}
	for _, u := range users {
		if u.ID == "" {
			return page{}, fmt.Errorf("realm group members: a member without an id")
		}
		if u.Enabled == nil || *u.Enabled {
			p.ids = append(p.ids, u.ID)
		}
	}
	return p, nil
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
