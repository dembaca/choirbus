package chatlinks

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// fakeCopies answers from a map: the sequences of one home and their Mattermost ids.
type fakeCopies map[uint64]string

func (f fakeCopies) Copy(_ context.Context, _ string, seq uint64) (string, bool, error) {
	id, ok := f[seq]
	return id, ok, nil
}

func ask(ids string) requests.Request {
	return requests.Request{V: 1, Kind: "chatlinks", Payload: json.RawMessage(ids)}
}

// TestThePieceAnswersTheLinksOfTheIdsItIsHanded: every id with a copy becomes the site's
// absolute link — the site address, the team and the copy's id, in that order — and an id
// without a copy is left out, no error: the console shows that post without a link.
func TestThePieceAnswersTheLinksOfTheIdsItIsHanded(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{3: "mmabc", 7: "mmdef"}}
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

// TestThePieceRefusesWhatItDoesNotTake: a payload that is not the one form, too many ids
// and an id that is not a bus post's are errors the scaffold answers, not links.
func TestThePieceRefusesWhatItDoesNotTake(t *testing.T) {
	h := &Handler{Site: "https://chat.example", Team: "ops", Copies: fakeCopies{3: "mmabc"}}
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
}
