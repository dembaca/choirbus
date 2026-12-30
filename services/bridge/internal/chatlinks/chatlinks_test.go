package chatlinks

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// fakeCopies answers from a map: the sequences of one home and their Mattermost ids.
type fakeCopies map[uint64]string

func (f fakeCopies) Copy(_ context.Context, _ string, seq uint64) (string, bool, error) {
	id, ok := f[seq]
	return id, ok, nil
}

// fakePeople answers the owner and members of each home as anchors; nil answers none,
// down answers no home at all.
type fakePeople map[string][]string

func (f fakePeople) People(_ context.Context, home string) (homes.PeopleAnswer, error) {
	if f == nil {
		return homes.PeopleAnswer{}, errors.New("no login service")
	}
	return homes.PeopleAnswer{Anchors: f[home]}, nil
}

type downPeople struct{}

func (downPeople) People(context.Context, string) (homes.PeopleAnswer, error) {
	return homes.PeopleAnswer{}, errors.New("the login service did not answer")
}

func ask(ids string) requests.Request {
	return requests.Request{V: 1, Kind: "chatlinks", Who: "ann~k", Payload: json.RawMessage(ids)}
}

// TestThePieceAnswersTheLinksOfTheIdsItIsHanded: every id of a home the asking person is
// a member of, with a copy, becomes the site's absolute link — the site address, the team
// and the copy's id, in that order — and an id without a copy is left out, no error: the
// console shows that post without a link.
func TestThePieceAnswersTheLinksOfTheIdsItIsHanded(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{3: "mmabc", 7: "mmdef"},
		People: fakePeople{"dev": {"ann.k", "bob.k"}}}
	replies, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["n1:dev:3","n1:dev:9","n1:dev:7"]}`))
	if err != nil || len(replies) != 1 {
		t.Fatalf("the piece answered %d replies, err %v", len(replies), err)
	}
	var got struct {
		V     int `json:"v"`
		Links []struct {
			Id   string `json:"id"`
			Link string `json:"link"`
		} `json:"links"`
	}
	if err := json.Unmarshal(replies[0].Result, &got); err != nil {
		t.Fatal(err)
	}
	if got.V != 1 || len(got.Links) != 2 ||
		got.Links[0].Id != "n1:dev:3" || got.Links[0].Link != "https://chat.example/ops/pl/mmabc" ||
		got.Links[1].Id != "n1:dev:7" || got.Links[1].Link != "https://chat.example/ops/pl/mmdef" {
		t.Fatalf("the links: %+v", got.Links)
	}
	if strings.Contains(string(replies[0].Result), "n1:dev:9") {
		t.Fatalf("an id without a copy shows: %s", replies[0].Result)
	}
}

// TestThePieceAnswersOnlyAMembersLinks: a post of a home the asking person is no member
// of gets no link, and neither does one whose people the login service would not say —
// no error either, and a member's own home's links still come: one ask, two homes.
func TestThePieceAnswersOnlyAMembersLinks(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{3: "mmabc", 5: "mmeve"},
		People: fakePeople{"dev": {"ann.k"}}}
	replies, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["n1:dev:3","n1:eve:5"]}`))
	if err != nil || len(replies) != 1 {
		t.Fatalf("a stranger's ask answered %d replies, err %v", len(replies), err)
	}
	if strings.Contains(string(replies[0].Result), "n1:eve:5") ||
		!strings.Contains(string(replies[0].Result), "n1:dev:3") {
		t.Fatalf("the links: %s", replies[0].Result)
	}
	down := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{3: "mmabc"}, People: downPeople{}}
	if replies, err := down.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`)); err != nil {
		t.Fatalf("an unreadable people list is an error: %v", err)
	} else if strings.Contains(string(replies[0].Result), "n1:dev:3") {
		t.Fatalf("an unreadable people list gave links: %s", replies[0].Result)
	}
}

// TestThePieceRefusesWhatItDoesNotTake: a payload that is not the one form, too many ids,
// an id that is not a bus post's, an ask without a person and a bridge without the
// people list are errors the scaffold answers, not links.
func TestThePieceRefusesWhatItDoesNotTake(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{3: "mmabc"},
		People: fakePeople{"dev": {"ann.k"}}}
	many := make([]string, MaxIds+1)
	for i := range many {
		many[i] = "n1:dev:3"
	}
	for _, bad := range []string{
		`{"v":0,"ids":["n1:dev:3"]}`,
		`{"v":1}`,
		`{"v":1,"ids":[]}`,
		`{"v":1,"ids":["n1:dev:3"],"more":true}`,
		`{"v":1,"ids":["` + strings.Join(many, `","`) + `"]}`,
		`{"v":1,"ids":["mm3"]}`,
		`{"v":1,"ids":["n1:Bad Home:3"]}`,
		`{"v":1,"ids":["n1:dev:0"]}`,
	} {
		if replies, err := h.Piece(context.Background(), "ulogin", ask(bad)); err == nil {
			t.Fatalf("a bad payload answered: %v", replies)
		}
	}
	// an ask that names no asking person, and a bridge that reads no home's people
	noOne := ask(`{"v":1,"ids":["n1:dev:3"]}`)
	noOne.Who = ""
	if replies, err := h.Piece(context.Background(), "ulogin", noOne); err == nil {
		t.Fatalf("an ask without a person answered: %v", replies)
	}
	noList := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{3: "mmabc"}}
	if replies, err := noList.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`)); err == nil {
		t.Fatalf("a bridge without the people list answered: %v", replies)
	}
}
