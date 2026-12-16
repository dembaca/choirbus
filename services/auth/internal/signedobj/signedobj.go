// Package signedobj is the login service's reading of ADR-024's signed objects: the strict JSON of
// ADR-022 point 3 (no duplicate key, no float, integers up to 2^53 - 1, one spelling: the canonical
// bytes), the two kinds a person registers a key with (`key-added`, and the login service's own
// `first-key`), the envelope that carries them and a passkey's assertion over their bytes. It is the
// Go twin of mcp/src/choirbus/signedobj.py and pinning.py, held to it by the shared vectors
// (tests/vectors/signed-approval.json, signedobj_test.go): every vector gets the same verdict and rule
// word; at the edges the vectors do not cover this reader is stricter (RT-6.55 step 4). Nothing here reads a clock or a store.
package signedobj

import (
	"encoding/base64"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Limits of ADR-022 and ADR-024 (the Python module's constants of the same name).
const (
	V              = 1
	IntMax         = 1<<53 - 1 // JavaScript's safe integers: the TypeScript twin reads no more
	SkewSec        = 60        // the clock of the signer against this one (ADR-022 point 5)
	MaxObjectBytes = 8 * 1024
	KeyAddedLife   = 7 * 24 * 3600 // a `key-added`, the longest life of its `exp` after its `iat`
	FirstKeyLife   = 10 * 60       // a `first-key`: a fresh gesture, as an `owner-key`'s code
	maxDepth       = 32
)

// Error is a refusal: Rule is a short word the vectors name, Text says what was wrong. It never
// carries the object's contents beyond that.
type Error struct{ Rule, Text string }

func (e *Error) Error() string {
	if e.Text == "" {
		return e.Rule
	}
	return e.Rule + ": " + e.Text
}

func refuse(rule, format string, a ...any) *Error {
	return &Error{Rule: rule, Text: fmt.Sprintf(format, a...)}
}

// RuleOf is the rule word of an error of this package, "" for any other.
func RuleOf(err error) string {
	if e, ok := err.(*Error); ok {
		return e.Rule
	}
	return ""
}

// --- base64url -----------------------------------------------------------------------------

var b64uText = regexp.MustCompile(`^[A-Za-z0-9_-]*$`)

// B64u is base64url without padding.
func B64u(data []byte) string { return base64.RawURLEncoding.EncodeToString(data) }

// Unb64u is the bytes of a base64url text without padding, strictly: no padding, no other
// character (Go's decoder skips line breaks, so the alphabet is checked first), no length a whole
// number of bytes cannot have and no trailing bits that are not zero, so one text per byte string.
func Unb64u(text string) ([]byte, error) {
	if !b64uText.MatchString(text) {
		return nil, refuse("base64url", "not base64url without padding")
	}
	data, err := base64.RawURLEncoding.Strict().DecodeString(text)
	if err != nil {
		return nil, refuse("base64url", "%v", err)
	}
	return data, nil
}

// --- the JSON value, strictly ---------------------------------------------------------------

// A value is nil, bool, string, int64, []any or map[string]any: what a signed object may hold.

type parser struct {
	b       []byte
	i       int
	lenient bool // numbers of any kind (a clientDataJSON): floats and large integers pass as float64
}

// Loads is the value of the JSON bytes, strictly: UTF-8 without a byte order mark, no duplicate
// key, no float or exponent, no NaN or Infinity, no integer above 2^53 - 1, no text after the
// value, no unpaired surrogate. It does not check the bytes are canonical: Parse does.
func Loads(raw []byte, limit int) (any, error) { return load(raw, limit, false) }

func load(raw []byte, limit int, lenient bool) (any, error) {
	if len(raw) > limit {
		return nil, refuse("size", "more than %d bytes", limit)
	}
	if !utf8.Valid(raw) {
		return nil, refuse("json", "not UTF-8")
	}
	p := &parser{b: raw, lenient: lenient}
	p.space()
	v, err := p.value(0)
	if err != nil {
		return nil, err
	}
	p.space()
	if p.i != len(p.b) {
		return nil, refuse("json", "text after the value")
	}
	return v, nil
}

func (p *parser) space() {
	for p.i < len(p.b) && strings.IndexByte(" \t\n\r", p.b[p.i]) >= 0 {
		p.i++
	}
}

func (p *parser) value(depth int) (any, error) {
	if depth > maxDepth {
		return nil, refuse("json", "nested too deep")
	}
	if p.i >= len(p.b) {
		return nil, refuse("json", "the value is missing")
	}
	switch c := p.b[p.i]; {
	case c == '{':
		return p.object(depth)
	case c == '[':
		return p.array(depth)
	case c == '"':
		return p.str()
	case c == '-' || (c >= '0' && c <= '9'):
		return p.number()
	}
	for lit, v := range map[string]any{"true": true, "false": false, "null": nil} {
		if p.word(lit) {
			return v, nil
		}
	}
	if p.word("NaN") || p.word("Infinity") || p.word("-Infinity") {
		return nil, refuse("number", "NaN and Infinity are no JSON")
	}
	return nil, refuse("json", "not JSON")
}

func (p *parser) word(w string) bool {
	if strings.HasPrefix(string(p.b[p.i:min(len(p.b), p.i+len(w))]), w) {
		p.i += len(w)
		return true
	}
	return false
}

func (p *parser) object(depth int) (any, error) {
	p.i++ // {
	out := map[string]any{}
	p.space()
	if p.i < len(p.b) && p.b[p.i] == '}' {
		p.i++
		return out, nil
	}
	for {
		p.space()
		if p.i >= len(p.b) || p.b[p.i] != '"' {
			return nil, refuse("json", "a key is needed")
		}
		k, err := p.str()
		if err != nil {
			return nil, err
		}
		p.space()
		if p.i >= len(p.b) || p.b[p.i] != ':' {
			return nil, refuse("json", "a colon is needed")
		}
		p.i++
		p.space()
		v, err := p.value(depth + 1)
		if err != nil {
			return nil, err
		}
		if _, dup := out[k.(string)]; dup {
			return nil, refuse("duplicate-key", "%s", k)
		}
		out[k.(string)] = v
		p.space()
		if p.i < len(p.b) && p.b[p.i] == ',' {
			p.i++
			continue
		}
		if p.i < len(p.b) && p.b[p.i] == '}' {
			p.i++
			return out, nil
		}
		return nil, refuse("json", "a comma or the end of the object is needed")
	}
}

func (p *parser) array(depth int) (any, error) {
	p.i++ // [
	out := []any{}
	p.space()
	if p.i < len(p.b) && p.b[p.i] == ']' {
		p.i++
		return out, nil
	}
	for {
		p.space()
		v, err := p.value(depth + 1)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
		p.space()
		if p.i < len(p.b) && p.b[p.i] == ',' {
			p.i++
			continue
		}
		if p.i < len(p.b) && p.b[p.i] == ']' {
			p.i++
			return out, nil
		}
		return nil, refuse("json", "a comma or the end of the array is needed")
	}
}

var jsonNumber = regexp.MustCompile(`^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?`)

func (p *parser) number() (any, error) {
	loc := jsonNumber.FindIndex(p.b[p.i:])
	if loc == nil {
		if p.word("-Infinity") {
			return nil, refuse("number", "NaN and Infinity are no JSON")
		}
		return nil, refuse("json", "not a number")
	}
	text := string(p.b[p.i : p.i+loc[1]])
	p.i += loc[1]
	if strings.ContainsAny(text, ".eE") {
		if p.lenient {
			f, _ := strconv.ParseFloat(text, 64)
			return f, nil
		}
		return nil, refuse("number", "%s: integers only", text)
	}
	n, err := strconv.ParseInt(text, 10, 64)
	if err != nil || n > IntMax || n < -IntMax {
		if p.lenient {
			return float64(0), nil
		}
		return nil, refuse("number", "an integer above 2^53 - 1")
	}
	return n, nil
}

func (p *parser) str() (any, error) {
	p.i++ // "
	var sb strings.Builder
	for p.i < len(p.b) {
		c := p.b[p.i]
		switch {
		case c == '"':
			p.i++
			return sb.String(), nil
		case c < 0x20:
			return nil, refuse("json", "a control character in a text")
		case c == '\\':
			if err := p.escape(&sb); err != nil {
				return nil, err
			}
		default:
			r, n := utf8.DecodeRune(p.b[p.i:])
			sb.WriteRune(r)
			p.i += n
		}
	}
	return nil, refuse("json", "a text is not closed")
}

// simpleEscapes are the one-character escapes of JSON.
var simpleEscapes = map[byte]byte{'"': '"', '\\': '\\', '/': '/', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t'}

func (p *parser) escape(sb *strings.Builder) error {
	p.i++ // the backslash
	if p.i >= len(p.b) {
		return refuse("json", "a text is not closed")
	}
	c := p.b[p.i]
	p.i++
	if r, ok := simpleEscapes[c]; ok {
		sb.WriteByte(r)
		return nil
	}
	if c != 'u' {
		return refuse("json", "an escape JSON does not have")
	}
	r, err := p.hex4()
	if err != nil {
		return err
	}
	if r >= 0xD800 && r <= 0xDBFF && p.i+1 < len(p.b) && p.b[p.i] == '\\' && p.b[p.i+1] == 'u' {
		save := p.i
		p.i += 2
		if low, err := p.hex4(); err == nil && low >= 0xDC00 && low <= 0xDFFF {
			sb.WriteRune(0x10000 + (r-0xD800)<<10 + (low - 0xDC00))
			return nil
		}
		p.i = save
	}
	if r >= 0xD800 && r <= 0xDFFF {
		// Python keeps an unpaired surrogate and the kind's text check refuses it ("schema")
		return refuse("schema", "an unpaired surrogate character")
	}
	sb.WriteRune(r)
	return nil
}

func (p *parser) hex4() (rune, error) {
	if p.i+4 > len(p.b) {
		return 0, refuse("json", "a \\u escape is cut")
	}
	n, err := strconv.ParseUint(string(p.b[p.i:p.i+4]), 16, 32)
	if err != nil || strings.ContainsAny(string(p.b[p.i:p.i+4]), "+-_") {
		return 0, refuse("json", "a \\u escape needs four hex digits")
	}
	p.i += 4
	return rune(n), nil
}
