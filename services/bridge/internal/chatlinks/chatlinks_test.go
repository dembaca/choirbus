package chatlinks

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// fakeCopies answers from a map: each home's sequences and their Mattermost ids.
type fakeCopies map[string]map[uint64]string

func (f fakeCopies) Copy(_ context.Context, home string, seq uint64) (string, bool, error) {
	id, ok := f[home][seq]
	return id, ok, nil
}

// fakePeople answers the owner and members of each home as anchors; nil answers none,
// down answers no home at all.
type fakePeople map[string][]string

// carried is a test's set of the homes its bridge carries: without a set none is
// carried, the direction stays closed.
type carried map[string]bool

func (c carried) Has(name string) bool { return c[name] }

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

// TestThePieceAnswersTheLinksOfTheIdsItIsHanded: every id of a home the asking person
// is a member of, with a copy, becomes the site's absolute link — the site address, the
// team and the copy's id, in that order — and an id without a copy is left out, no error:
// the console shows that post without a link.
func TestThePieceAnswersTheLinksOfTheIdsItIsHanded(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{"dev": {3: "mmabc", 7: "mmdef"}}, People: fakePeople{"dev": {"ann.k", "bob.k"}},
		Homes: carried{"dev": true}}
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

// TestThePieceTakesTheCopyOfTheIdOwnHome: the copy is had per home and per sequence, so
// an id of another home finds its own home's copy, never a namesake's.
func TestThePieceTakesTheCopyOfTheIdOwnHome(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{"dev": {3: "mmdev"}, "eve": {3: "mmeve"}}, People: fakePeople{"eve": {"ann.k"}},
		Homes: carried{"dev": true, "eve": true}}
	replies, err := h.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:eve:3"]}`))
	if err != nil || len(replies) != 1 {
		t.Fatalf("the piece answered %d replies, err %v", len(replies), err)
	}
	if !strings.Contains(string(replies[0].Result), "mmeve") || strings.Contains(string(replies[0].Result), "mmdev") {
		t.Fatalf("the copy came from the wrong home: %s", replies[0].Result)
	}
}

// TestThePieceAnswersOnlyAMembersLinks: a home whose people the login service names, but
// the asking person among them not, gets no link — the home has somebody is not the
// person's right — and neither does one whose people the login service would not say; no
// error either, and a member's own home's links still come.
func TestThePieceAnswersOnlyAMembersLinks(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{"dev": {3: "mmabc", 5: "mmdev"}, "other": {5: "mmoth"}},
		People: fakePeople{"dev": {"ann.k"}, "other": {"bob.k"}}, Homes: carried{"dev": true, "other": true}}
	replies, err := h.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`))
	if err != nil || len(replies) != 1 {
		t.Fatalf("a member's ask answered %d replies, err %v", len(replies), err)
	}
	// a home with people, none of them the asker
	replies, err = h.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:other:5"]}`))
	if err != nil || len(replies) != 1 {
		t.Fatalf("a stranger's ask answered %d replies, err %v", len(replies), err)
	}
	if strings.Contains(string(replies[0].Result), "n1:other:5") {
		t.Fatalf("a stranger's links: %s", replies[0].Result)
	}
	down := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{"dev": {3: "mmabc"}}, People: downPeople{}, Homes: carried{"dev": true}}
	if replies, err := down.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`)); err != nil {
		t.Fatalf("an unreadable people list is an error: %v", err)
	} else if strings.Contains(string(replies[0].Result), "n1:dev:3") {
		t.Fatalf("an unreadable people list gave links: %s", replies[0].Result)
	}
}

// TestThePieceTakesOneHomeARequest: a request that names the posts of two homes is an
// error the scaffold answers, not links of either home.
func TestThePieceTakesOneHomeARequest(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{"dev": {3: "mmabc"}, "eve": {5: "mmeve"}},
		People: fakePeople{"dev": {"ann.k"}, "eve": {"ann.k"}}, Homes: carried{"dev": true, "eve": true}}
	if replies, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["n1:dev:3","n1:eve:5"]}`)); err == nil {
		t.Fatalf("two homes in one ask answered: %v", replies)
	}
	// the same home twice is one home
	if _, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["n1:dev:3","n1:dev:3"]}`)); err != nil {
		t.Fatalf("one home twice: %v", err)
	}
}

// TestThePieceRefusesWhatItDoesNotTake: a payload that is not the one form, too many ids,
// an id that is not a bus post's, an ask without a person and a bridge without the
// people list are errors the scaffold answers, not links.
func TestThePieceRefusesWhatItDoesNotTake(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{"dev": {3: "mmabc"}},
		People: fakePeople{"dev": {"ann.k"}}, Homes: carried{"dev": true}}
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
	noList := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{"dev": {3: "mmabc"}},
		Homes: carried{"dev": true}}
	if replies, err := noList.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`)); err == nil {
		t.Fatalf("a bridge without the people list answered: %v", replies)
	}
}

// failingCopies answers from a map but fails for the sequences it names: a store that
// will not say one copy, as the real one does not for a moment.
type failingCopies struct {
	copies fakeCopies
	fail   map[uint64]bool
}

func (f failingCopies) Copy(_ context.Context, home string, seq uint64) (string, bool, error) {
	if f.fail[seq] {
		return "", false, errors.New("the store did not answer")
	}
	id, ok := f.copies[home][seq]
	return id, ok, nil
}

// TestOneMissedCopyIsOnePostWithoutALink: a copy the store would not say is one post's
// link lost, not the page's — the other links still come, logged, never answered as an
// error: the console shows the one post without a link, as one the bridge never copied.
func TestOneMissedCopyIsOnePostWithoutALink(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: failingCopies{copies: fakeCopies{"dev": {3: "mmabc", 7: "mmdef"}}, fail: map[uint64]bool{5: true}},
		People: fakePeople{"dev": {"ann.k"}}, Homes: carried{"dev": true}}
	replies, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["n1:dev:3","n1:dev:5","n1:dev:7"]}`))
	if err != nil {
		t.Fatalf("one missed copy is an error: %v", err)
	}
	if len(replies) != 1 {
		t.Fatalf("the piece answered %d replies", len(replies))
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
	if len(got.Links) != 2 || got.Links[0].Id != "n1:dev:3" || got.Links[1].Id != "n1:dev:7" {
		t.Fatalf("the links: %+v", got.Links)
	}
	if strings.Contains(string(replies[0].Result), "n1:dev:5") {
		t.Fatalf("the missed copy shows: %s", replies[0].Result)
	}
}

// TestTheWholeAnswerIsBoundedBeforeTheConsoleGivesUp: the whole request is bounded at
// four seconds — the console's own request ends at five, and the bridge's answer must
// be there before the console gives up on it.
func TestTheWholeAnswerIsBoundedBeforeTheConsoleGivesUp(t *testing.T) {
	if WholeTimeout != 4*time.Second {
		t.Fatalf("the whole request is bounded at %v, not four seconds", WholeTimeout)
	}
}

// closedRec is a home's record as the bridge reads it from the directory, in the
// state it names: bound to the chat, with the chat's own id.
func closedRec(name, state string) homes.Record {
	return homes.Record{V: 1, Channel: name, State: state,
		Bindings: map[string]string{homes.Product: name}, ChatIDs: map[string]string{homes.Product: "abcdefghij0123456789abcdef"}}
}

// asked is the people list and the copies at once, counting the asks: a closed
// home's request must leave both at none.
type asked struct {
	people, copies int
}

func (a *asked) People(context.Context, string) (homes.PeopleAnswer, error) {
	a.people++
	return homes.PeopleAnswer{Anchors: []string{"ann.k"}}, nil
}

func (a *asked) Copy(_ context.Context, home string, seq uint64) (string, bool, error) {
	a.copies++
	return "mmabc", true, nil
}

// TestThePieceAnswersNoLinkForAClosedHome: only a home the bridge carries — active and
// bound to the chat — has links: a halted home, a retired one and one whose records
// the bridge has not read yet get no link, and the piece asks nobody, not the login
// service and not the store; an active home's link still comes, checked by the same
// set, and a bridge without a set carries no home either: fail closed.
func TestThePieceAnswersNoLinkForAClosedHome(t *testing.T) {
	for name, set := range map[string]*homes.Set{
		"halted": func() *homes.Set {
			s := homes.Directory(nil)
			s.Begin()
			s.Observe(closedRec("dev", homes.Halted))
			s.Commit()
			return s
		}(),
		"retired": func() *homes.Set {
			s := homes.Directory(nil)
			s.Begin()
			s.Observe(closedRec("dev", homes.Retired))
			s.Commit()
			return s
		}(),
		"no records read yet": homes.Directory(nil),
	} {
		who := &asked{}
		h := &Handler{Site: "https://chat.example", Team: "ops", Copies: who, People: who, Homes: set}
		replies, err := h.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`))
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(replies) != 1 {
			t.Fatalf("%s: %d replies", name, len(replies))
		}
		if strings.Contains(string(replies[0].Result), "n1:dev:3") {
			t.Fatalf("%s: a closed home's links: %s", name, replies[0].Result)
		}
		if who.people != 0 || who.copies != 0 {
			t.Fatalf("%s: asked anyway: %d people, %d copies", name, who.people, who.copies)
		}
	}
	// without a set no home is carried: the link is none, nobody asked
	bare := &asked{}
	none := &Handler{Site: "https://chat.example", Team: "ops", Copies: bare, People: bare}
	replies, err := none.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`))
	if err != nil {
		t.Fatalf("no set: %v", err)
	}
	if len(replies) != 1 || strings.Contains(string(replies[0].Result), "n1:dev:3") {
		t.Fatalf("no set: links anyway: %d replies", len(replies))
	}
	if bare.people != 0 || bare.copies != 0 {
		t.Fatalf("no set: asked anyway: %d people, %d copies", bare.people, bare.copies)
	}
	// an active home, checked by the same set, still gets its link
	active := homes.Directory(nil)
	active.Begin()
	active.Observe(closedRec("dev", homes.Active))
	active.Commit()
	h := &Handler{Site: "https://chat.example", Team: "ops",
		Copies: fakeCopies{"dev": {3: "mmabc"}}, People: fakePeople{"dev": {"ann.k"}}, Homes: active}
	replies, err = h.Piece(context.Background(), "ulogin", ask(`{"v":1,"ids":["n1:dev:3"]}`))
	if err != nil || len(replies) != 1 {
		t.Fatalf("an active home answered %d replies, err %v", len(replies), err)
	}
	if !strings.Contains(string(replies[0].Result), "mmabc") {
		t.Fatalf("an active home's link: %s", replies[0].Result)
	}
}

// TestThePieceTakesAtMostSixteenIds: sixteen ids are answered, seventeen are refused —
// the limit is a page's worth, not a formality that bends.
func TestThePieceTakesAtMostSixteenIds(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{"dev": {3: "mmabc"}},
		People: fakePeople{"dev": {"ann.k"}}}
	sixteen := make([]string, 16)
	for i := range sixteen {
		sixteen[i] = "n1:dev:3"
	}
	if _, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["`+strings.Join(sixteen, `","`)+`"]}`)); err != nil {
		t.Fatalf("sixteen ids: %v", err)
	}
	if replies, err := h.Piece(context.Background(), "ulogin",
		ask(`{"v":1,"ids":["`+strings.Join(append(sixteen, "n1:dev:3"), `","`)+`"]}`)); err == nil {
		t.Fatalf("seventeen ids answered: %v", replies)
	}
}
