// Package message is the bus message format of the MCP server (RT-6.36): one
// JSON body per NATS message on `<prefix>.ch.<channel>.<sender>`.
//
// The format is a contract with natsbus.py (`decode`/`_check`): version 1, a
// kind of post, reaction or unreaction; a post carries its text (which may be
// empty) and optionally the stream sequence of its thread's root, a reaction
// the sequence it reacts to and one emoji. With plan B piece 7 (RT-6.42 step
// 13) a post may name a Mattermost post as its root (`mm_root`) and a
// reaction the Mattermost post it reacts to (`mm_ref`) instead of a sequence.
// With plan B piece 8 (RT-6.33, #411) a post may carry `files`: 1 to MaxFiles
// Mattermost file ids its sender's own bot uploaded, which the mirror attaches
// to the copy it posts with that same bot.
// Decoding is as strict as the Python side: no invalid UTF-8, no duplicate
// keys, props with the bus prefix only and scalar values. Anything else is
// refused, never guessed.
package message

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"time"
	"unicode/utf8"
)

// Kind is what a message does.
type Kind string

const (
	Post       Kind = "post"
	Reaction   Kind = "reaction"
	Unreaction Kind = "unreaction"
)

// MaxBody is the largest message the BUS stream carries (the Python side's
// MAX_BODY): a bigger one is refused here rather than mirrored.
const MaxBody = 65536

// MaxFiles is the most file ids one post carries (Mattermost's own limit of
// files per post).
const MaxFiles = 10

// Msg is one decoded message.
type Msg struct {
	Kind  Kind
	Text  string
	Root  *uint64 // post: the stream sequence of the thread's root
	Ref   *uint64 // reaction: the stream sequence of the post
	Emoji string  // reaction
	Props map[string]any
	// Plan B piece 7 (RT-6.42 step 13): a Mattermost post named by its id
	// instead of a sequence, never beside Root or Ref.
	MMRoot string // post: the Mattermost post it replies to
	MMRef  string // reaction: the Mattermost post it reacts to
	// Plan B piece 8 (RT-6.33): the Mattermost file ids a post carries, nil
	// for none.
	Files []string
	// At is the stream's timestamp of the message, set by the reader from the delivery, never
	// read from the body; zero where it is not known. The mirror keeps it beside the copy
	// (mirror.Post.At, ADR-046).
	At time.Time
}

// mmPost is a Mattermost post id: 26 characters of [a-z0-9].
func mmPost(s string) bool {
	if len(s) != 26 {
		return false
	}
	for _, r := range s {
		if !(r >= 'a' && r <= 'z' || r >= '0' && r <= '9') {
			return false
		}
	}
	return true
}

// wire is the body Decode reads, as an ALIAS of the anonymous struct, not a
// defined type: the json decode errors name the type, and an alias keeps those
// texts byte-identical to the anonymous struct's (a defined type would name
// itself instead).
type wire = struct {
	V      *int           `json:"v"`
	Kind   string         `json:"kind"`
	Text   string         `json:"text"`
	Root   *uint64        `json:"root"`
	Ref    *uint64        `json:"ref"`
	Emoji  string         `json:"emoji"`
	Props  map[string]any `json:"props"`
	MMRoot *string        `json:"mm_root"`
	MMRef  *string        `json:"mm_ref"`
	Files  []string       `json:"files"`
}

// Decode reads one message body; prefix is the bus props prefix (MM_PROPS_PREFIX).
func Decode(body []byte, prefix string) (Msg, error) {
	switch {
	case len(body) == 0:
		return Msg{}, errors.New("not a bus message: empty")
	case len(body) > MaxBody:
		return Msg{}, fmt.Errorf("not a bus message: %d bytes, more than %d", len(body), MaxBody)
	case !utf8.Valid(body):
		return Msg{}, errors.New("not a bus message: not valid UTF-8")
	case prefix == "":
		return Msg{}, errors.New("not a bus message: no props prefix")
	}
	if err := noDuplicateKeys(body); err != nil {
		return Msg{}, fmt.Errorf("not a bus message: %w", err)
	}
	var raw wire
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber()
	if err := dec.Decode(&raw); err != nil {
		return Msg{}, fmt.Errorf("not a bus message: %w", err)
	}
	if raw.V == nil || *raw.V != 1 {
		return Msg{}, errors.New("not format v1")
	}
	m := Msg{Text: raw.Text, Props: raw.Props}
	if err := mmIDs(raw, &m); err != nil {
		return Msg{}, err
	}
	if err := checkFiles(raw, &m); err != nil {
		return Msg{}, err
	}
	if err := checkProps(&m, prefix); err != nil {
		return Msg{}, err
	}
	if err := checkKind(raw, &m); err != nil {
		return Msg{}, err
	}
	return m, nil
}

// mmIDs checks the Mattermost ids a message may name and sets them: mm_root on
// a post without a sequence root, mm_ref on a reaction without a sequence ref.
func mmIDs(raw wire, m *Msg) error {
	if raw.MMRoot != nil && (Kind(raw.Kind) != Post || raw.Root != nil || !mmPost(*raw.MMRoot)) {
		return errors.New("mm_root is a Mattermost post id, on a post without root")
	}
	if raw.MMRef != nil && (Kind(raw.Kind) == Post || raw.Ref != nil || !mmPost(*raw.MMRef)) {
		return errors.New("mm_ref is a Mattermost post id, on a reaction without ref")
	}
	if raw.MMRoot != nil {
		m.MMRoot = *raw.MMRoot
	}
	if raw.MMRef != nil {
		m.MMRef = *raw.MMRef
	}
	return nil
}

// checkFiles refuses files on anything but a post, more than MaxFiles, an id
// that is not a Mattermost file id, or one named twice.
func checkFiles(raw wire, m *Msg) error {
	if len(raw.Files) > 0 {
		if Kind(raw.Kind) != Post {
			return errors.New("files go on a post only")
		}
		if len(raw.Files) > MaxFiles {
			return fmt.Errorf("a post carries at most %d files", MaxFiles)
		}
		seen := map[string]bool{}
		for _, id := range raw.Files {
			if !mmPost(id) {
				return errors.New("a file is a Mattermost file id")
			}
			if seen[id] {
				return errors.New("a file id is named twice")
			}
			seen[id] = true
		}
		m.Files = raw.Files
	}
	return nil
}

// checkProps defaults the props and refuses a key without the bus prefix or a
// value that is no string or simple value.
func checkProps(m *Msg, prefix string) error {
	if m.Props == nil {
		m.Props = map[string]any{}
	}
	for k, v := range m.Props {
		if !strings.HasPrefix(k, prefix) {
			return fmt.Errorf("prop %q does not start with the bus prefix %q", k, prefix)
		}
		switch v.(type) {
		case string, bool, json.Number:
		default:
			return fmt.Errorf("prop %q is no string or simple value", k)
		}
	}
	return nil
}

// checkKind dispatches on the kind: a post, a reaction or an unreaction, and
// refuses any other.
func checkKind(raw wire, m *Msg) error {
	switch Kind(raw.Kind) {
	case Post:
		return checkPost(raw, m)
	case Reaction, Unreaction:
		return checkReaction(raw, m)
	default:
		return fmt.Errorf("unknown kind %q", raw.Kind)
	}
}

// checkPost refuses a ref or emoji on a post and a root of 0.
func checkPost(raw wire, m *Msg) error {
	m.Kind = Post
	if raw.Ref != nil || raw.Emoji != "" {
		return errors.New("a post has no ref or emoji")
	}
	m.Root = raw.Root
	if raw.Root != nil && *raw.Root == 0 {
		return errors.New("a root is a stream sequence above 0")
	}
	return nil
}

// checkReaction refuses text or a root on a reaction, a missing ref and an
// emoji that is not one line of at most 64 characters.
func checkReaction(raw wire, m *Msg) error {
	m.Kind = Kind(raw.Kind)
	if raw.Text != "" || raw.Root != nil {
		return errors.New("a reaction has no text or root")
	}
	if (raw.Ref == nil || *raw.Ref == 0) && m.MMRef == "" {
		return errors.New("a reaction needs ref")
	}
	if raw.Emoji == "" || len(raw.Emoji) > 64 || strings.ContainsAny(raw.Emoji, "\r\n") {
		return errors.New("an emoji is one line of at most 64 characters")
	}
	m.Ref, m.Emoji = raw.Ref, raw.Emoji
	return nil
}

// noDuplicateKeys refuses a JSON body with the same key twice in one object,
// as the Python reader does: a second value could hide the first.
func noDuplicateKeys(body []byte) error {
	type frame struct {
		object, expectKey bool
		keys              map[string]bool
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber()
	stack := []*frame{}
	for {
		tok, err := dec.Token()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		top := func() *frame {
			if len(stack) == 0 {
				return nil
			}
			return stack[len(stack)-1]
		}
		switch v := tok.(type) {
		case json.Delim:
			switch v {
			case '{':
				stack = append(stack, &frame{object: true, expectKey: true, keys: map[string]bool{}})
			case '[':
				stack = append(stack, &frame{})
			case '}', ']':
				if len(stack) == 0 {
					return errors.New("unbalanced JSON")
				}
				stack = stack[:len(stack)-1]
				if f := top(); f != nil && f.object {
					f.expectKey = true
				}
			}
		case string:
			if f := top(); f != nil && f.object && f.expectKey {
				if f.keys[v] {
					return fmt.Errorf("duplicate key %q", v)
				}
				f.keys[v] = true
				f.expectKey = false
			} else if f != nil && f.object {
				f.expectKey = true
			}
		default:
			if f := top(); f != nil && f.object {
				f.expectKey = true
			}
		}
	}
}

// Sender is the last token of the subject, which is the agent's name; the
// message body never names its sender.
func Sender(subject string) string {
	for i := len(subject) - 1; i >= 0; i-- {
		if subject[i] == '.' {
			return subject[i+1:]
		}
	}
	return subject
}
