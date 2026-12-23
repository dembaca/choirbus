// Package askhint carries the ask hint record (#1265, RT-6.11 step 11) to Mattermost: a host that
// pins keys drops a trusted human's unsigned 👍/👎 on an ask (RT-6.52) and says so on
// presence.askhint.<home>.<agent>; the bridge answers once, in the ask's thread, with the link to
// that ask on the console's Asks page. A note for people: nothing here approves an ask, answers it
// or changes what a host counts as answered.
package askhint

import (
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
)

const (
	// Max is the most hints one record holds, Valid how long it stands (seconds after iat),
	// RecordMax its size: the MCP server's askhint.py states the same bounds.
	Max       = 20
	Valid     = 1800
	RecordMax = 4096
)

var (
	askRE         = regexp.MustCompile(`^(?:[a-z0-9]{26}|n1:[a-z0-9_-]{1,64}:[0-9]{1,18})$`)
	emojiOrNoneRE = regexp.MustCompile(`^(?:[a-z0-9_+-]{1,64})?$`) // "" for a reply
	tokenRE       = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,63}$`)
)

// Hint is one unsigned answer the host dropped: the ask's post id, the emoji's name ("" for a
// reply) and when the person answered, in Unix seconds.
type Hint struct {
	Ask   string
	Emoji string
	At    int64
}

// Record is a decoded hint record.
type Record struct {
	Hints    []Hint
	Iat, Exp int64
}

// Subject splits presence.askhint.<home>.<agent> into the home and the agent; ok is false for any
// other subject.
func Subject(prefix, subject string) (home, agent string, ok bool) {
	t := strings.Split(subject, ".")
	shaped := len(t) == 4 && t[0] == prefix && t[1] == "askhint"
	if !shaped {
		return "", "", false
	}
	named := tokenRE.MatchString(t[2]) && tokenRE.MatchString(t[3])
	return t[2], t[3], named
}

// check is nil when ok, else an error naming what was off.
func check(ok bool, what string) error {
	if ok {
		return nil
	}
	return errors.New("askhint: " + what)
}

// top is the record's outer keys.
type top struct {
	V     int64             `json:"v"`
	Iat   int64             `json:"iat"`
	Exp   int64             `json:"exp"`
	Hints []json.RawMessage `json:"hints"`
}

// Decode is as strict as the host's own decoder (askhint.decode): a record with an unknown,
// missing or repeated key, a malformed ask id or emoji, more than Max hints or a validity over
// Valid is refused whole.
func Decode(data []byte) (Record, error) {
	t, err := decodeTop(data)
	if err != nil {
		return Record{}, err
	}
	hints, err := decodeHints(t.Hints)
	if err != nil {
		return Record{}, err
	}
	return Record{Hints: hints, Iat: t.Iat, Exp: t.Exp}, nil
}

// exactKeys is nil when data is a json object whose keys are exactly names, spelled so: the
// struct decoding below matches a key in any case, the host's decoder does not.
func exactKeys(data []byte, names ...string) error {
	var keys map[string]json.RawMessage
	if err := json.Unmarshal(data, &keys); err != nil {
		return fmt.Errorf("askhint: not json: %w", err)
	}
	found := 0
	for _, n := range names {
		if _, ok := keys[n]; ok {
			found++
		}
	}
	return check(len(keys) == len(names) && found == len(names), "keys")
}

// readExact decodes an object into dst when its keys are exactly names and no other.
func readExact(raw []byte, dst any, names ...string) error {
	if err := exactKeys(raw, names...); err != nil {
		return err
	}
	if err := strictUnmarshal(raw, dst); err != nil {
		return fmt.Errorf("askhint: keys: %w", err)
	}
	return nil
}

// fourKeys is nil when the record is small, json and holds exactly its four keys.
func fourKeys(data []byte) error {
	if err := check(len(data) <= RecordMax, "record too big"); err != nil {
		return err
	}
	return exactKeys(data, "v", "iat", "exp", "hints")
}

func decodeTop(data []byte) (top, error) {
	var t top
	if err := fourKeys(data); err != nil {
		return t, err
	}
	if err := strictUnmarshal(data, &t); err != nil {
		return t, fmt.Errorf("askhint: keys: %w", err)
	}
	return t, check(t.V == 1 && t.Iat >= 0 && t.Exp > t.Iat && t.Exp <= t.Iat+Valid && len(t.Hints) <= Max,
		"version, validity or length")
}

type rawHint struct {
	Ask   *string `json:"ask"`
	Emoji *string `json:"emoji"`
	At    *int64  `json:"at"`
}

// decodeHints reads the list: each hint exactly its three keys, an ask id not named before,
// an emoji or none.
func decodeHints(raw []json.RawMessage) ([]Hint, error) {
	var out []Hint
	seen := map[string]bool{}
	for _, r := range raw {
		h, err := decodeHint(r, seen)
		if err != nil {
			return nil, err
		}
		seen[h.Ask] = true
		out = append(out, h)
	}
	return out, nil
}

func decodeHint(raw json.RawMessage, seen map[string]bool) (Hint, error) {
	var h rawHint
	if err := readExact(raw, &h, "ask", "emoji", "at"); err != nil {
		return Hint{}, err
	}
	complete := h.Ask != nil && h.Emoji != nil && h.At != nil
	if err := check(complete, "hint keys"); err != nil {
		return Hint{}, err
	}
	if err := check(askRE.MatchString(*h.Ask) && !seen[*h.Ask], "hint ask"); err != nil {
		return Hint{}, err
	}
	err := check(emojiOrNoneRE.MatchString(*h.Emoji) && *h.At >= 0, "hint emoji or time")
	return Hint{Ask: *h.Ask, Emoji: *h.Emoji, At: *h.At}, err
}

// strictUnmarshal refuses a key the destination does not name.
func strictUnmarshal(raw []byte, dst any) error {
	dec := json.NewDecoder(strings.NewReader(string(raw)))
	dec.DisallowUnknownFields()
	return dec.Decode(dst)
}
