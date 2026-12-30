package chatlinks

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"regexp"
	"strconv"
	"strings"

	"github.com/dembaca/choirbus/services/bridge/internal/postlinks"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// The console's chat links (#796, #1624): the console reads a home's posts through the login
// service and shows them; the link into Mattermost's thread is the bridge's alone to give,
// for only it knows which Mattermost post is the copy of which bus message. The console asks
// on `req.chatlinks.<login>` — the asker is the person's login, and the scaffold answers on
// `deliver.person.<login>.req.<request id>` — and the bridge answers per post with the site's
// absolute address, https only. A post the bridge never copied (no chat mirror, a message
// before the bridge ran, a reaction) gets no link: the console shows the post without one.

// MaxIds is how many posts one request may name (a page shows fewer).
const MaxIds = 16

// idRE is a bus post's id (`n1:<home>:<seq>`), as the rest of the bus writes it; a
// Mattermost id is none and is refused before anything is asked of the store.
var idRE = regexp.MustCompile(`^n1:([a-z0-9][a-z0-9_-]{0,63}):([1-9][0-9]{0,17})$`)

// payload is what the console sends: the ids of the posts it shows.
type payload struct {
	V   int      `json:"v"`
	Ids []string `json:"ids"`
}

// link is one answer row: the post's id and the chat's absolute link to it.
type link struct {
	Id   string `json:"id"`
	Link string `json:"link"`
}

// Handler answers the chat link request. Site is the Mattermost site's own address — the
// one people open, not the API's — already validated (netloc.ConsoleOrigin: https, or http
// to a loopback host); Team the team of the channels; Copies the bridge's id map.
type Handler struct {
	Log    *slog.Logger
	Site   string
	Team   string
	Copies postlinks.Copies
}

// Piece is the requests handler's entry: it answers the links of the ids it is handed,
// every one found in one part, and an error answer for a request that is not valid. A
// post without a copy is simply left out: the console shows no link for it, no error.
func (h *Handler) Piece(ctx context.Context, _ string, req requests.Request) ([]requests.Reply, error) {
	var p payload
	dec := json.NewDecoder(strings.NewReader(string(req.Payload)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&p); err != nil || p.V != 1 || len(p.Ids) == 0 || len(p.Ids) > MaxIds {
		return nil, errors.New("the payload is not {\"v\":1,\"ids\":[post ids]}, at most " + strconv.Itoa(MaxIds) + " ids")
	}
	links := []link{}
	for _, id := range p.Ids {
		home, seq, err := parsePostId(id)
		if err != nil {
			return nil, err
		}
		mm, ok, err := h.Copies.Copy(ctx, home, seq)
		if err != nil {
			return nil, fmt.Errorf("the copy of %s: %w", id, err)
		}
		if !ok {
			continue
		}
		links = append(links, link{Id: id, Link: h.Site + "/" + h.Team + "/pl/" + url.PathEscape(mm)})
	}
	body, err := json.Marshal(map[string]any{"v": 1, "links": links})
	if err != nil {
		return nil, err
	}
	return []requests.Reply{{Result: body}}, nil
}

// parsePostId splits a bus post's id into its home and its sequence.
func parsePostId(id string) (string, uint64, error) {
	m := idRE.FindStringSubmatch(id)
	if m == nil {
		return "", 0, errors.New("an id is not a bus post's (n1:<home>:<seq>)")
	}
	seq, err := strconv.ParseUint(m[2], 10, 64)
	if err != nil {
		return "", 0, errors.New("an id's sequence is not a number")
	}
	return m[1], seq, nil
}
