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
	askRE   = regexp.MustCompile(`^(?:[a-z0-9]{26}|n1:[a-z0-9_-]{1,64}:[0-9]{1,18})$`)
	emojiRE = regexp.MustCompile(`^[a-z0-9_+-]{1,64}$`)
	tokenRE = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,63}$`)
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
	if len(t) != 4 || t[0] != prefix || t[1] != "askhint" || !tokenRE.MatchString(t[2]) || !tokenRE.MatchString(t[3]) {
		return "", "", false
	}
	return t[2], t[3], true
}

type rawHint struct {
	Ask   *string `json:"ask"`
	Emoji *string `json:"emoji"`
	At    *int64  `json:"at"`
}

// Decode is as strict as the host's own decoder (askhint.decode): a record with an unknown,
// missing or repeated key, a malformed ask id or emoji, more than Max hints or a validity over
// Valid is refused whole.
func Decode(data []byte) (Record, error) {
	if len(data) > RecordMax {
		return Record{}, errors.New("askhint: record too big")
	}
	var top map[string]json.RawMessage
	if err := json.Unmarshal(data, &top); err != nil {
		return Record{}, fmt.Errorf("askhint: not json: %w", err)
	}
	if len(top) != 4 {
		return Record{}, errors.New("askhint: keys")
	}
	var v, iat, exp int64
	var raw []json.RawMessage
	for key, dst := range map[string]any{"v": &v, "iat": &iat, "exp": &exp, "hints": &raw} {
		if err := strictUnmarshal(top[key], dst); err != nil {
			return Record{}, fmt.Errorf("askhint: %s: %w", key, err)
		}
	}
	if v != 1 || iat < 0 || exp <= iat || exp > iat+Valid || len(raw) > Max {
		return Record{}, errors.New("askhint: version, validity or length")
	}
	hints, err := decodeHints(raw)
	if err != nil {
		return Record{}, err
	}
	return Record{Hints: hints, Iat: iat, Exp: exp}, nil
}

// decodeHints reads the list: each hint exactly its three keys, an ask id not named before,
// an emoji or none.
func decodeHints(raw []json.RawMessage) ([]Hint, error) {
	var out []Hint
	seen := map[string]bool{}
	for _, r := range raw {
		var h rawHint
		if err := strictUnmarshal(r, &h); err != nil || h.Ask == nil || h.Emoji == nil || h.At == nil {
			return nil, errors.New("askhint: hint keys")
		}
		if !askRE.MatchString(*h.Ask) || seen[*h.Ask] || (*h.Emoji != "" && !emojiRE.MatchString(*h.Emoji)) || *h.At < 0 {
			return nil, errors.New("askhint: hint")
		}
		seen[*h.Ask] = true
		out = append(out, Hint{Ask: *h.Ask, Emoji: *h.Emoji, At: *h.At})
	}
	return out, nil
}

// strictUnmarshal refuses a key the destination does not name.
func strictUnmarshal(raw json.RawMessage, dst any) error {
	if raw == nil {
		return errors.New("missing")
	}
	dec := json.NewDecoder(strings.NewReader(string(raw)))
	dec.DisallowUnknownFields()
	return dec.Decode(dst)
}
