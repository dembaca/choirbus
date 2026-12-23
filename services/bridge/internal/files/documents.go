package files

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// A PDF or an Office file (OOXML) for the agent (RT-6.23 step 5): the session
// reads the text, or hands a harness that takes it the PDF itself; the bridge
// only passes the bytes on and parses nothing. A get serves them only when it
// says "document": true, so an older host gets the answer it knows.
const (
	// DocumentMax is the most a document is served as, always whole: the MCP
	// side's files.DOCUMENT_MAX.
	DocumentMax = 8 << 20
	// DocumentDeadline bounds a document's get, its wait for a slot of the lane
	// included: 8 MB from Mattermost take longer than the checks do. The MCP side
	// waits longer (natsfiles.DOCUMENT_SEC), so the bridge gives up first.
	DocumentDeadline = 15 * time.Second
	// documentSlots is how many documents are on their way at once, over all
	// agents: each holds its bytes and their base64, up to about 30 MB.
	documentSlots = 2
	// documentWait is how long a get waits for a slot before it is told busy.
	documentWait = 5 * time.Second
	// documentAsk bounds the payload of a get that asks for a document: the lane
	// tells such a get on the scaffold's receive loop and decodes no more there.
	documentAsk = 1 << 10
)

// Lane is the way of the gets that ask for a document (requests.Lane).
func Lane() *requests.Lane {
	return &requests.Lane{Takes: asksDocument, Slots: documentSlots,
		Wait: documentWait, Deadline: DocumentDeadline}
}

// asksDocument says whether the request is a get for a document's bytes. One
// that is not decodes to an error or to another op, and the piece says so; one
// larger than documentAsk is refused there too (payload.checkGet), so no document
// is ever read on the workers' pool.
func asksDocument(req requests.Request) bool {
	if req.Kind != "file" || len(req.Payload) > documentAsk {
		return false
	}
	var p payload
	return json.Unmarshal(req.Payload, &p) == nil && p.Document
}

// isDocument says whether Mattermost's info calls the file a PDF or an Office
// file, by its extension or its declared type. The host judges the content.
func isDocument(info mm.FileInfo) bool {
	return documentExt[strings.ToLower(info.Extension)] || documentMime[mimeOf(info.MimeType)]
}

// documentBytes reads the whole original; one over the limit is not read at all.
func documentBytes(ctx context.Context, bot *mm.Client, info mm.FileInfo) ([]byte, error) {
	if info.Size > DocumentMax {
		return nil, nil
	}
	info.HasPreviewImage = false // the original, never a picture of it
	return wholeOrNone(ctx, bot, info, DocumentMax)
}

const ooxmlMime = "application/vnd.openxmlformats-officedocument."

// The host's files.DOCUMENT_EXT and files.DOCUMENT_MIME. The macro-enabled
// types, the binary .xlsb and the old .doc, .xls and .ppt are not among them:
// the host does not read them.
var (
	documentExt = map[string]bool{"pdf": true, "docx": true, "dotx": true, "xlsx": true,
		"xltx": true, "pptx": true, "potx": true, "ppsx": true}
	documentMime = map[string]bool{"application/pdf": true,
		ooxmlMime + "wordprocessingml.document":   true,
		ooxmlMime + "wordprocessingml.template":   true,
		ooxmlMime + "spreadsheetml.sheet":         true,
		ooxmlMime + "spreadsheetml.template":      true,
		ooxmlMime + "presentationml.presentation": true,
		ooxmlMime + "presentationml.template":     true,
		ooxmlMime + "presentationml.slideshow":    true}
)
