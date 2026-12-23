package permission

// What a request says about how its prompt may be answered (RT-6.13, ADR-022's amendment of
// 2026-12-23, point 5; the shared vectors of tests/vectors/permission-prompt.json, C1). A host of
// 0.132.0 or later may add `tool`, `salt` and `allow`, and `call` and `description`, to a prompt,
// and `outcome` to a note; it does so only while the bridge's signal names piece 14. A request
// without them is taken as before.
//
// The reader is strict where encoding/json is not: a key in another case, a key twice, a byte
// that is no UTF-8 and a number that is no integer refuse the request, and an unpaired surrogate
// in the call or the description (which encoding/json reads as U+FFFD) costs the button.

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

// The bounds of point 5: the request, and call and description together, in bytes.
const (
	maxRequest   = 64 << 10
	MaxOfferText = 4096
	saltBytes    = 16
)

// The allow values: an unsigned yes counts (plain), only a signature does (signed), only the
// terminal (terminal).
const (
	allowPlain    = "plain"
	allowSigned   = "signed"
	allowTerminal = "terminal"
)

var (
	toolRE      = regexp.MustCompile(`^[A-Za-z0-9_.:-]{1,128}$`)
	intRE       = regexp.MustCompile(`^-?(0|[1-9][0-9]*)$`)
	allowValues = []string{allowPlain, allowSigned, allowTerminal}
	outcomes    = []string{"allowed", "denied", "lapsed", "terminal", "refused"}
	// every key a request may have, in this spelling only
	requestKeys = []string{"op", "channel", "id", "to", "name", "text", "close",
		"tool", "salt", "allow", "call", "description", "outcome"}
	offerKeys = []string{"tool", "salt", "allow", "call", "description"}
)

var errPayload = errors.New(`a permission request's payload is {"op":"prompt","channel","id","to","name","text"}` +
	` or {"op":"note","channel","id","text","close"}`)

// offer is what the bridge goes on with for a prompt with the new keys: allow as taken (terminal
// after a fault in the text), the tool's name ("" when outside its form), the salt, and call and
// description as the host sent them (nil when dropped or not sent). dropped is why a prompt that
// asked for more is taken as terminal, "" for no reason.
type offer struct {
	allow, tool, salt string
	call, description *string
	dropped           string
}

// text is call and description in this order, and the call's length in bytes.
func (o *offer) text() (data []byte, callSize int) {
	if o.call == nil {
		return nil, 0
	}
	return append([]byte(*o.call), *o.description...), len(*o.call)
}

type rawFields map[string]json.RawMessage

func (f rawFields) has(k string) bool { _, ok := f[k]; return ok }

// str is a key's text, and whether it is one (a JSON null is none).
func (f rawFields) str(k string) (string, bool) {
	var s *string
	if json.Unmarshal(f[k], &s) != nil || s == nil {
		return "", false
	}
	return *s, true
}

// readFields splits one JSON object into its keys' raw values: UTF-8, nothing after the object,
// no key twice, every number an integer of at most 2^53 - 1.
func readFields(raw []byte) (rawFields, error) {
	if !wellFormed(raw) {
		return nil, errPayload
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	if first, err := dec.Token(); err != nil || first != json.Delim('{') {
		return nil, errPayload
	}
	out := rawFields{}
	for dec.More() {
		if !out.take(dec) {
			return nil, errPayload
		}
	}
	return out, nil // json.Valid has said that nothing but the object is there
}

func wellFormed(raw []byte) bool {
	return len(raw) <= maxRequest && utf8.Valid(raw) && json.Valid(raw)
}

// take reads the next key and its value, false for a key already there or a value that does not pass.
func (f rawFields) take(dec *json.Decoder) bool {
	k, err := dec.Token()
	key, _ := k.(string)
	if err != nil || f.has(key) {
		return false
	}
	var v json.RawMessage
	if dec.Decode(&v) != nil {
		return false
	}
	f[key] = v
	return wholeNumber(v) && distinctKeys(v)
}

// distinctKeys says whether no object in a valid JSON value has a key twice, at any depth.
func distinctKeys(v json.RawMessage) bool {
	if v[0] != '{' && v[0] != '[' {
		return true
	}
	dec := json.NewDecoder(bytes.NewReader(v))
	_, _ = dec.Token()
	seen := map[string]bool{}
	for dec.More() {
		if v[0] == '{' {
			k, _ := dec.Token()
			key, _ := k.(string)
			if seen[key] {
				return false
			}
			seen[key] = true
		}
		var sub json.RawMessage
		if dec.Decode(&sub) != nil || !distinctKeys(sub) {
			return false
		}
	}
	return true
}

// wholeNumber is false for a number literal that is no integer of at most 2^53 - 1 in size.
func wholeNumber(v json.RawMessage) bool {
	if strings.IndexByte("-0123456789", v[0]) < 0 {
		return true
	}
	n, err := strconv.ParseInt(string(v), 10, 64)
	return intRE.Match(v) && err == nil && max(n, -n) < 1<<53
}

// request is a permission request as read: the keys of today, for a prompt with the new keys its
// offer, for a note its outcome ("" for none), and whether the key close is there at all.
type request struct {
	payload
	offer    *offer
	outcome  string
	hasClose bool
}

// readRequest reads a permission request's payload.
func readRequest(raw []byte) (request, error) {
	var r request
	f, err := readFields(raw)
	if err != nil {
		return r, err
	}
	if !f.known() || json.Unmarshal(raw, &r.payload) != nil {
		return r, errPayload
	}
	r.hasClose = f.has("close")
	if r.hasClose && r.Close == nil { // a JSON null, which encoding/json reads as no key
		return r, errors.New("close is true or false")
	}
	if r.Op == "note" {
		r.outcome, err = readNoteKeys(f, r.Close)
		return r, err
	}
	r.offer, err = readPromptKeys(f)
	return r, err
}

// known says whether every key is one a request may have, in this spelling.
func (f rawFields) known() bool {
	for k := range f {
		if !slices.Contains(requestKeys, k) {
			return false
		}
	}
	return true
}

func (f rawFields) hasAll(keys ...string) bool {
	return !slices.ContainsFunc(keys, func(k string) bool { return !f.has(k) })
}

func (f rawFields) isNew() bool { return slices.ContainsFunc(offerKeys, f.has) }

// readNoteKeys is a note's outcome, which no prompt key comes with.
func readNoteKeys(f rawFields, closes *bool) (string, error) {
	if f.isNew() {
		return "", errors.New("a note has no tool, salt, allow, call or description")
	}
	return noteOutcome(f, closes)
}

// readPromptKeys is a prompt's offer, nil for a request without the new keys.
func readPromptKeys(f rawFields) (*offer, error) {
	if f.has("outcome") {
		return nil, errors.New("a prompt has no outcome")
	}
	if !f.isNew() {
		return nil, nil
	}
	return readOffer(f)
}

// noteOutcome is a note's outcome, "" for none: refused with the prompt left open, every other
// with close true.
func noteOutcome(f rawFields, closes *bool) (string, error) {
	if !f.has("outcome") {
		return "", nil
	}
	o, ok := f.str("outcome")
	if !ok || !slices.Contains(outcomes, o) {
		return "", errors.New("outcome is none of allowed, denied, lapsed, terminal and refused")
	}
	if (closes != nil && *closes) == (o == "refused") {
		return "", errors.New("refused comes with the prompt left open, every other outcome with close")
	}
	return o, nil
}

// readOffer checks tool, salt and allow, which come together, and takes the text unless a fault in
// it makes the prompt terminal.
func readOffer(f rawFields) (*offer, error) {
	salt, allow, err := readOfferHead(f)
	if err != nil {
		return nil, err
	}
	o := &offer{allow: allow, salt: salt, dropped: offerFault(f, allow)}
	if o.dropped == "" && f.has("call") {
		call, _ := f.str("call")
		description, _ := f.str("description")
		o.call, o.description = &call, &description
	}
	o.takeTool(f)
	return o, nil
}

// readOfferHead is the salt and the allow of a prompt with the new keys.
func readOfferHead(f rawFields) (salt, allow string, err error) {
	if !f.hasAll("tool", "salt", "allow") {
		return "", "", errors.New("tool, salt and allow come together")
	}
	salt, _ = f.str("salt")
	allow, _ = f.str("allow")
	if !validSalt(salt) {
		return "", "", errors.New("salt is not 16 bytes in base64url")
	}
	if !slices.Contains(allowValues, allow) {
		return "", "", errors.New("allow is none of plain, signed and terminal")
	}
	return salt, allow, nil
}

// takeTool takes the tool's name in its form; one outside it makes the prompt terminal.
func (o *offer) takeTool(f rawFields) {
	if tool, _ := f.str("tool"); toolRE.MatchString(tool) {
		o.tool = tool
	} else if o.dropped == "" {
		o.dropped = "tool"
	}
	if o.dropped != "" {
		o.allow = allowTerminal
	}
}

func validSalt(s string) bool {
	if strings.ContainsAny(s, "\r\n") {
		return false
	}
	raw, err := base64.RawURLEncoding.Strict().DecodeString(s)
	return err == nil && len(raw) == saltBytes
}

// offerFault is why a prompt's text costs its button: only one of call and description (pair), not
// two texts (type), half of a surrogate pair (encoding), more than MaxOfferText bytes (text-size),
// an empty call or a signed {} (empty-call), signed without a text (offer); "" for none.
func offerFault(f rawFields, allow string) string {
	switch hasCall := f.has("call"); {
	case hasCall != f.has("description"):
		return "pair"
	case hasCall:
		return callOfferFault(f, allow)
	case allow == allowSigned:
		return "offer"
	}
	return ""
}

func callOfferFault(f rawFields, allow string) string {
	call, ok1 := f.str("call")
	description, ok2 := f.str("description")
	switch {
	case !ok1, !ok2:
		return "type"
	case halfPair(f["call"]), halfPair(f["description"]):
		return "encoding"
	case len(call)+len(description) > MaxOfferText:
		return "text-size"
	case call == "", allow == allowSigned && call == "{}":
		return "empty-call"
	}
	return ""
}

// The \u escapes of a JSON string: a pair is one character, half of one is none.
var (
	escRE    = regexp.MustCompile(`\\\\`)
	pairsRE  = regexp.MustCompile(`(?i)\\ud[89ab][0-9a-f]{2}\\ud[c-f][0-9a-f]{2}`)
	halvesRE = regexp.MustCompile(`(?i)\\ud[89a-f][0-9a-f]{2}`)
)

// halfPair says whether a JSON string holds half of a pair, which encoding/json reads as U+FFFD.
func halfPair(raw json.RawMessage) bool {
	rest := escRE.ReplaceAll(raw, []byte("x")) // `\\ud800` is a backslash and four letters
	return halvesRE.Match(pairsRE.ReplaceAll(rest, []byte("x")))
}
