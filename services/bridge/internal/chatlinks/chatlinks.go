package chatlinks

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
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

// WholeTimeout bounds one chat link request as a whole: the login service's one
// answer and the copies' lookups share it, so a request holds one of the request
// workers for no longer, however many ids it names. Four seconds, not the
// console's five: the bridge's answer is there before the console's own request
// runs out.
const WholeTimeout = 4 * time.Second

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
// People is the login service's list of a home's owner and members as anchors, groups
// included (homes.NATSLogin implements it): the bridge checks the asking person against
// it, for the anchor names the home only as the person's credential fixed it. Homes
// says whether the bridge carries a home (homes.Set implements it).
type People interface {
	People(ctx context.Context, home string) (homes.PeopleAnswer, error)
}

// Homes says whether the bridge carries a home: only a home that is active and bound
// to the chat is carried (homes.Set.Has) — a halted or retired home, or one whose
// records the bridge has not read yet, is closed, and its posts get no link, whoever
// asks. The console's own check is not back: this one is the bridge's alone, for only
// it knows what it carries. Without it the bridge carries no home: the direction stays
// closed, the link is none.
type Homes interface {
	Has(name string) bool
}

type Handler struct {
	Log    *slog.Logger
	Site   string
	Team   string
	Copies postlinks.Copies
	People People
	Homes  Homes
}

// Piece is the requests handler's entry: it answers the links of the ids it is handed,
// every one found in one part, and an error answer for a request that is not valid. A
// post without a copy — never copied, or a copy the store would not say — is simply
// left out, logged, no error: the console shows that post without a link, and one
// missed copy does not cost the page its other links.
// A post of a home the asking person is no member of — or whose people the login service
// would not say — is left out alike: no link, no error, never another home's posts.
// The ids name one home — a page's posts stand in one — so the login service is asked
// once, and the whole request, its answer and the copies' lookups, is bounded
// (WholeTimeout): no request holds one of the workers long.
func (h *Handler) Piece(ctx context.Context, _ string, req requests.Request) ([]requests.Reply, error) {
	if h.People == nil {
		return nil, errors.New("the bridge reads no home's people, so no link can be checked")
	}
	anchor := strings.ReplaceAll(req.Who, "~", ".") // the subject's form of it
	if anchor == "" {
		return nil, errors.New("the request names no asking person")
	}
	ids, home, err := take(req.Payload)
	if err != nil {
		return nil, err
	}
	// a home the bridge does not carry is closed — halted, retired, or one whose
	// records it has not read yet — and its posts get no link: the piece asks
	// nobody, not the login service and not the store, and answers empty. Without
	// a set no home is carried: fail closed, the link is none
	links := []link{}
	if h.Homes != nil && h.Homes.Has(home) {
		ctx, cancel := context.WithTimeout(ctx, WholeTimeout)
		defer cancel()
		if links, err = h.linksOf(ctx, home, anchor, ids); err != nil {
			return nil, err
		}
	}
	body, err := json.Marshal(map[string]any{"v": 1, "links": links})
	if err != nil {
		return nil, err
	}
	return []requests.Reply{{Result: body}}, nil
}

// take is the payload's ids and their one home: the ids name one home — a page's
// posts stand in one — so a request that names two homes is refused before anything
// is asked of the login service, and the login service is asked once.
func take(raw json.RawMessage) ([]string, string, error) {
	var p payload
	dec := json.NewDecoder(strings.NewReader(string(raw)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&p); err != nil || p.V != 1 || len(p.Ids) == 0 || len(p.Ids) > MaxIds {
		return nil, "", errors.New("the payload is not {\"v\":1,\"ids\":[post ids]}, at most " + strconv.Itoa(MaxIds) + " ids")
	}
	home := ""
	for _, id := range p.Ids {
		of, _, err := parsePostId(id)
		if err != nil {
			return nil, "", err
		}
		switch {
		case home == "":
			home = of
		case home != of:
			return nil, "", errors.New("the ids name more than one home: one home a request")
		}
	}
	return p.Ids, home, nil
}

// linksOf answers the links of the ids: the asking person checked against the home's
// people, and every id with a copy as the site's absolute link. A post of a home the
// asking person is no member of — or whose people the login service would not say —
// is left out alike: no link, no error, never another home's posts.
func (h *Handler) linksOf(ctx context.Context, home, anchor string, ids []string) ([]link, error) {
	people, err := h.People.People(ctx, home)
	member := err == nil && slices.Contains(people.Anchors, anchor)
	if err != nil {
		h.log().Warn("chatlinks: the home's people were not read; its posts get no link",
			"home", home, "err", err.Error())
	}
	links := []link{}
	for _, id := range ids {
		if !member {
			continue
		}
		_, seq, err := parsePostId(id)
		if err != nil {
			return nil, err
		}
		mm, ok, err := h.Copies.Copy(ctx, home, seq)
		if err != nil {
			// one copy the store would not say is one post without a link, not the
			// page's: the miss is logged and the other links still come
			h.log().Warn("chatlinks: the copy of a post was not read; the post gets no link",
				"home", home, "id", id, "err", err.Error())
			continue
		}
		if !ok {
			continue
		}
		links = append(links, link{Id: id, Link: h.Site + "/" + h.Team + "/pl/" + url.PathEscape(mm)})
	}
	return links, nil
}

// log is the handler's, or the default.
func (h *Handler) log() *slog.Logger {
	if h.Log != nil {
		return h.Log
	}
	return slog.Default()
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
