package signedobj

import (
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// --- canonical bytes ------------------------------------------------------------------------

// Canonical is the canonical bytes of a value Loads made (ADR-022 point 3): sorted keys, no
// spaces, UTF-8 not escaped, integers only. A value of another kind is a programming error.
func Canonical(v any) []byte {
	var sb strings.Builder
	writeValue(&sb, v)
	return []byte(sb.String())
}

func writeValue(sb *strings.Builder, v any) {
	switch x := v.(type) {
	case nil:
		sb.WriteString("null")
	case bool:
		sb.WriteString(strconv.FormatBool(x))
	case int64:
		sb.WriteString(strconv.FormatInt(x, 10))
	case string:
		writeString(sb, x)
	case []any:
		sb.WriteByte('[')
		for i, e := range x {
			if i > 0 {
				sb.WriteByte(',')
			}
			writeValue(sb, e)
		}
		sb.WriteByte(']')
	case map[string]any:
		keys := make([]string, 0, len(x))
		for k := range x {
			keys = append(keys, k)
		}
		sort.Strings(keys) // UTF-8 byte order is code point order
		sb.WriteByte('{')
		for i, k := range keys {
			if i > 0 {
				sb.WriteByte(',')
			}
			writeString(sb, k)
			sb.WriteByte(':')
			writeValue(sb, x[k])
		}
		sb.WriteByte('}')
	default:
		panic("signedobj: a value no signed object holds")
	}
}

// writeString is Python's json.dumps(ensure_ascii=False) of a text.
func writeString(sb *strings.Builder, s string) {
	sb.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			sb.WriteString(`\"`)
		case r == '\\':
			sb.WriteString(`\\`)
		case r == '\n':
			sb.WriteString(`\n`)
		case r == '\r':
			sb.WriteString(`\r`)
		case r == '\t':
			sb.WriteString(`\t`)
		case r == '\b':
			sb.WriteString(`\b`)
		case r == '\f':
			sb.WriteString(`\f`)
		case r < 0x20:
			sb.WriteString(`\u00`)
			sb.WriteByte("0123456789abcdef"[r>>4])
			sb.WriteByte("0123456789abcdef"[r&15])
		default:
			sb.WriteRune(r)
		}
	}
	sb.WriteByte('"')
}

// --- the checks of a kind's fields ------------------------------------------------------------

type check func(v any) error

func bad(format string, a ...any) error { return refuse("schema", format, a...) }

func intIn(lo, hi int64) check {
	return func(v any) error {
		if n, ok := v.(int64); !ok || n < lo || n > hi {
			return bad("an integer from %d to %d is needed", lo, hi)
		}
		return nil
	}
}

// What no text of an object may hold: controls, format characters (the bidi controls, the
// zero-width ones), the line and paragraph separators and unpaired surrogates (a decoded one
// shows as U+FFFD or is refused by the reader); see signedobj.py's _REFUSED_CATEGORIES.
func cleanText(s string) bool {
	for _, r := range s {
		if unicode.In(r, unicode.Cc, unicode.Cf, unicode.Zl, unicode.Zp) || (r >= 0xD800 && r <= 0xDFFF) {
			return false
		}
	}
	return true
}

func text(maxlen, minlen int) check {
	return func(v any) error {
		s, ok := v.(string)
		if n := utf8.RuneCountInString(s); !ok || n < minlen || n > maxlen {
			return bad("a text of %d to %d characters is needed", minlen, maxlen)
		}
		if !cleanText(s) {
			return bad("a control, format, line-separator or unpaired surrogate character")
		}
		return nil
	}
}

func bytesOf(n, maxlen, minlen int) check {
	return func(v any) error {
		s, ok := v.(string)
		if !ok {
			return refuse("base64url", "not base64url without padding")
		}
		data, err := Unb64u(s)
		if err != nil {
			return err
		}
		if (n >= 0 && len(data) != n) || len(data) < minlen || len(data) > maxlen {
			return bad("a byte string of the wrong length")
		}
		return nil
	}
}

func oneOf(values ...string) check {
	return func(v any) error {
		if s, ok := v.(string); !ok || !slices.Contains(values, s) {
			return bad("one of %s is needed", strings.Join(values, ", "))
		}
		return nil
	}
}

func object(schema map[string]check) check {
	return func(v any) error {
		m, ok := v.(map[string]any)
		if !ok {
			return bad("an object is needed")
		}
		return fit(m, schema)
	}
}

func fit(m map[string]any, schema map[string]check) error {
	for _, k := range sortedKeys(m) {
		if _, ok := schema[k]; !ok {
			return bad("a key the kind does not have: %s", k)
		}
	}
	for _, k := range sortedKeys(schema) {
		if _, ok := m[k]; !ok {
			return bad("a key is missing: %s", k)
		}
	}
	for _, k := range sortedKeys(schema) {
		if err := schema[k](m[k]); err != nil {
			return err
		}
	}
	return nil
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// --- the kinds -------------------------------------------------------------------------------

// Algs are the key algorithms ADR-024 knows.
var Algs = []string{"ES256", "EdDSA", "RS256"}

// KeySchema is a key as a pin holds it: the credential's id, its public key as SPKI, the
// algorithm and the device's label.
var keySchema = object(map[string]check{"cred": bytesOf(-1, 1024, 1), "pub": bytesOf(-1, 1024, 1),
	"alg": oneOf(Algs...), "label": text(64, 1)})

var times = map[string]check{"iat": intIn(0, IntMax), "exp": intIn(0, IntMax), "nonce": bytesOf(16, 16, 1)}

func withTimes(m map[string]check) map[string]check {
	for k, c := range times {
		m[k] = c
	}
	return m
}

// The kinds this package reads. `key-added` is ADR-024 point 5's (the shared vectors); `first-key`
// is the login service's own (RT-6.55 step 4): the person's first key's proof of possession, bound
// to their anchor and to the relying party id and origin the key is made under.
var schemas = map[string]map[string]check{
	"key-added": withTimes(map[string]check{"signer": text(128, 1), "signer_key": bytesOf(-1, 1024, 1), "key": keySchema}),
	"first-key": withTimes(map[string]check{"anchor": text(128, 1), "key": keySchema, "rp": text(253, 1), "origin": text(256, 1)}),
}

var lives = map[string]int64{"key-added": KeyAddedLife, "first-key": FirstKeyLife}

// CheckObject is the kind of an object that has the shape of one this package reads: `v` 1, a
// known `kind` and exactly its keys with their types, and a life that ends after it begins and
// within the kind's longest. It fails closed on anything else.
func CheckObject(v any) (string, error) {
	obj, ok := v.(map[string]any)
	if !ok {
		return "", bad("an object is needed")
	}
	if n, ok := obj["v"].(int64); !ok || n != V {
		return "", refuse("version", "an unknown v")
	}
	kind, _ := obj["kind"].(string)
	schema, known := schemas[kind]
	if !known {
		return "", refuse("kind", "an unknown kind")
	}
	rest := map[string]any{}
	for k, x := range obj {
		if k != "v" && k != "kind" {
			rest[k] = x
		}
	}
	if err := fit(rest, schema); err != nil {
		return "", err
	}
	iat, exp := obj["iat"].(int64), obj["exp"].(int64)
	if exp <= iat || exp-iat > lives[kind] {
		return "", refuse("life", "exp must be after iat and within the kind's longest life")
	}
	return kind, nil
}

// Object is a parsed signed object: its kind, its fields and the canonical bytes a signature covers.
type Object struct {
	Kind   string
	Fields map[string]any
	Raw    []byte
}

// Str is a text field of the object.
func (o Object) Str(k string) string { s, _ := o.Fields[k].(string); return s }

// Int is a number field of the object.
func (o Object) Int(k string) int64 { n, _ := o.Fields[k].(int64); return n }

// Key is the object's `key` as the record holds it.
func (o Object) Key() (cred, pub, alg, label string) {
	k, _ := o.Fields["key"].(map[string]any)
	cred, _ = k["cred"].(string)
	pub, _ = k["pub"].(string)
	alg, _ = k["alg"].(string)
	label, _ = k["label"].(string)
	return
}

// Parse is the object of the bytes a signature covers, or an *Error. The bytes must be the
// object's canonical bytes: a reader that accepted another spelling of the same value would let a
// signature cover bytes it did not check.
func Parse(raw []byte) (Object, error) {
	v, err := Loads(raw, MaxObjectBytes)
	if err != nil {
		return Object{}, err
	}
	kind, err := CheckObject(v)
	if err != nil {
		return Object{}, err
	}
	if string(Canonical(v)) != string(raw) {
		return Object{}, refuse("not-canonical", "the bytes are not the canonical ones")
	}
	return Object{Kind: kind, Fields: v.(map[string]any), Raw: raw}, nil
}
