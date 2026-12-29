package inbound

import (
	"strconv"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/nats-io/nats.go"
)

// The NATS headers the bridge sets on what it carries of people (RT-6.42 step 1,
// RT-6.13 step 7, RT-6.67 step 7), never in the body: every host decodes a
// person's body strictly and would drop one with a new field, and a host reads
// only the body, so an older one ignores them. Each value is milliseconds on
// Mattermost's clock, in decimal. Only the bridge may publish on the subjects
// that carry them (section 8.3), and a host reads them only there.
const (
	// HeaderEdited is a person's post the catch-up read after it was edited:
	// its edit_at. Such a post carries its text as it is now, and a yes in it
	// approves nothing.
	HeaderEdited = "Cb-Edited"
	// HeaderWritten is a person's post in a DM to an agent (`<bus>.hu.dm.*.*`):
	// its create_at.
	HeaderWritten = "Cb-Written"
	// HeaderPromptWritten is the bridge's answer to a permission prompt's
	// request: the create_at of the prompt's post, when the bridge read it.
	HeaderPromptWritten = "Cb-Prompt-Written"
)

// DMHeader is the headers of a person's post carried from a DM to an agent
// (`<bus>.hu.dm.<agent>.<anchor>`): Cb-Written, and Cb-Edited when it was
// edited before the bridge read it.
func DMHeader(p mm.Post) nats.Header {
	return Header(map[string]int64{HeaderWritten: p.CreateAt, HeaderEdited: p.EditAt})
}

// MaxHeader is the room a body leaves for these headers: the BUS stream's
// message size counts the headers and the body together (MaxBody).
const MaxHeader = 256

// Header is the headers of a carried message: each name with its time, a time
// of 0 or less left out; nil when none is left.
func Header(times map[string]int64) nats.Header {
	var h nats.Header
	for name, ms := range times {
		if ms <= 0 {
			continue
		}
		if h == nil {
			h = nats.Header{}
		}
		h[name] = []string{strconv.FormatInt(ms, 10)}
	}
	return h
}
