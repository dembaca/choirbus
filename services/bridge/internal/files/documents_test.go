package files

import (
	"bytes"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// RT-6.23 step 5: a get with "document": true serves a PDF's or an Office file's
// bytes, whole and at most 8 MB, behind the same checks as every get.

const pdfMime = "application/pdf"

// getDoc is the get op's payload that asks for a document's bytes.
func getDoc(id, ch string) string {
	return `{"op":"get","id":"` + id + `","channel":"` + ch + `","document":true}`
}

// pdf is a file of n bytes whose magic says PDF.
func pdf(n int) []byte { return append([]byte("%PDF-"), bytes.Repeat([]byte("x"), n-5)...) }

// bytesRead says whether Mattermost was asked for a file's bytes, not only its info.
func (f *fakeMM) bytesRead() bool {
	for _, call := range f.seen() {
		if strings.HasPrefix(call, "GET /api/v4/files/") && !strings.Contains(call, "/info ") {
			return true
		}
	}
	return false
}

func TestADocumentIsServedOnlyWhenAsked(t *testing.T) {
	for _, tc := range []struct {
		name, ext, mime string
		served          bool
	}{
		{"a PDF by its extension", "PDF", "", true},
		{"a PDF by its type", "", pdfMime + "; x=1", true},
		{"a Word file", "docx", "", true},
		{"an Excel file by its type", "bin", ooxmlMime + "spreadsheetml.sheet", true},
		{"a PowerPoint file", "pptx", ooxmlMime + "presentationml.presentation", true},
		{"a macro-enabled Word file", "docm", "application/vnd.ms-word.document.macroenabled.12", false},
		{"an old Word file", "doc", "application/msword", false},
		{"an archive", "zip", "application/zip", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.mm.file(t, fileID, "a."+tc.ext, tc.ext, tc.mime, 99, false, pdf(99))
			replies, err := r.ask(t, get(fileID, channel))
			if meta := one(t, replies, err); meta["kind"] != "other" {
				t.Fatalf("without the field: %v", meta)
			}
			r.serves(t, replies, nil)
			replies, err = r.ask(t, getDoc(fileID, channel))
			if err != nil {
				t.Fatal(err)
			}
			var want []byte
			if tc.served {
				want = pdf(99)
			}
			r.serves(t, replies, want)
		})
	}
}

// serves fails unless the answer holds just these bytes, its metadata names their
// length and hash, and Mattermost was asked for bytes only when there are some.
func (r *rig) serves(t *testing.T, replies []requests.Reply, want []byte) {
	t.Helper()
	if got := theData(t, replies); !bytes.Equal(got, want) {
		t.Fatalf("served %d bytes, want %d", len(got), len(want))
	}
	if read := len(want) > 0; r.mm.bytesRead() != read {
		t.Fatalf("the bytes were read: %v, want %v", !read, read)
	}
	meta := asJSON(t, replies[0].Result)
	if meta["length"] != float64(len(want)) {
		t.Fatalf("the length: %v", meta)
	}
	if meta["sha256"] != sum(want) {
		t.Fatalf("the hash: %v", meta)
	}
}

// A picture of a document is never served for it.
func TestADocumentsPreviewIsNotServedForIt(t *testing.T) {
	r := newRig(t)
	r.mm.file(t, fileID, "a.pdf", "pdf", pdfMime, 99, true, pdf(99))
	r.mm.previews[fileID] = []byte("a jpeg")
	replies, err := r.ask(t, getDoc(fileID, channel))
	if err != nil {
		t.Fatal(err)
	}
	if got := theData(t, replies); !bytes.Equal(got, pdf(99)) {
		t.Fatalf("got %q", got)
	}
}

func TestADocumentIsServedUpTo8MB(t *testing.T) {
	for _, tc := range []struct {
		name         string
		said         int64 // the size Mattermost names
		size         int   // the bytes it has
		served, read bool
	}{
		{"8 MB just fit", DocumentMax, DocumentMax, true, true},
		{"larger is not even read", DocumentMax + 1, DocumentMax + 1, false, false},
		{"larger than Mattermost said", 99, DocumentMax + 1, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.mm.file(t, fileID, "a.pdf", "pdf", pdfMime, tc.said, false, pdf(tc.size))
			replies, err := r.ask(t, getDoc(fileID, channel))
			if err != nil {
				t.Fatal(err)
			}
			if got := len(theData(t, replies)); (got == tc.size) != tc.served || (got == 0) == tc.served {
				t.Fatalf("%d bytes served", got)
			}
			if r.mm.bytesRead() != tc.read {
				t.Fatalf("the bytes were read: %v", r.mm.bytesRead())
			}
			if meta := asJSON(t, replies[0].Result); meta["size"] != float64(tc.said) {
				t.Fatalf("the metadata: %v", meta)
			}
		})
	}
}

// Whatever Mattermost sends, no more than the limit and a byte is read.
func TestADocumentsReadIsBounded(t *testing.T) {
	var sent atomic.Int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		chunk := make([]byte, 64<<10)
		for sent.Load() < 4*DocumentMax {
			n, err := w.Write(chunk)
			sent.Add(int64(n))
			if err != nil {
				return
			}
		}
	}))
	defer srv.Close()
	got, err := documentBytes(t.Context(), mm.New(srv.URL, botTok), mm.FileInfo{ID: fileID, Size: 99})
	if err != nil || got != nil {
		t.Fatalf("%d bytes, err %v", len(got), err)
	}
	srv.Close() // waits for the handler
	if sent.Load() > 2*DocumentMax {
		t.Fatalf("%d MB were taken", sent.Load()>>20)
	}
}

// The field opens no way around a check: each refuses the get in the same words
// as without it, and no byte of the file is read.
func TestTheDocumentFieldPassesEveryCheck(t *testing.T) {
	for _, tc := range []struct {
		name, want string
		change     func(r *rig)
	}{
		{"no membership of the channel", errNotChannel.Error(), func(r *rig) { r.h.Presence = none{} }},
		{"a membership that is no longer fresh", errNotChannel.Error(), func(r *rig) {
			// the stream's time runs on without a renewal
			r.snap.ObservedMember("elsewhere", "another-agent", r.now.Add(presence.MemberKeep+time.Hour), 2)
		}},
		{"no bot of the agent's own", "the agent's bot: denied", func(r *rig) { r.bots.err = errors.New("denied") }},
		{"no bots at all", "needs the agent's own", func(r *rig) { r.h.Bots = nil }},
		{"account records not read yet", "not read yet", func(r *rig) { r.ppl.waiting = true; r.h.People = r.ppl }},
		{"a file attached to no post", "attached to no post", func(r *rig) { delete(r.mm.infos[fileID], "post_id") }},
		{"a post the agent's bot cannot read", "the file's post", func(r *rig) { delete(r.mm.posts, postID) }},
		{"a post of another channel", errNotChannel.Error(), func(r *rig) {
			r.mm.posts[postID]["channel_id"] = "another0000000000000000001"
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.mm.file(t, fileID, "a.pdf", "pdf", pdfMime, 99, false, pdf(99))
			tc.change(r)
			_, plain := r.ask(t, get(fileID, channel))
			_, err := r.ask(t, getDoc(fileID, channel))
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("err %v, want %q", err, tc.want)
			}
			if plain == nil || plain.Error() != err.Error() {
				t.Fatalf("without the field: %v, with it: %v", plain, err)
			}
			if r.mm.bytesRead() {
				t.Fatal("the file's bytes were read")
			}
		})
	}
}

// none is a presence without any membership.
type none struct{}

func (none) MemberFresh(string, string) bool { return false }

// Only a document's get has the longer deadline.
func TestOnlyADocumentsGetHasTheLongerDeadline(t *testing.T) {
	r := newRig(t)
	r.h.RequestTimeout = 50 * time.Millisecond
	r.mm.delay["/api/v4/files/"] = 100 * time.Millisecond
	r.mm.file(t, fileID, "a.pdf", "pdf", pdfMime, 99, false, pdf(99))
	if _, err := r.ask(t, get(fileID, channel)); err == nil {
		t.Fatal("a plain get outlived its deadline")
	}
	if _, err := r.ask(t, getDoc(fileID, channel)); err != nil {
		t.Fatalf("a document's get: %v", err)
	}
	if got := r.h.getDeadline(false); got != r.h.RequestTimeout {
		t.Fatalf("a plain get's deadline is %s", got)
	}
}

// The lane takes exactly the gets that ask for a document; a padded one is refused
// on the pool, so no document is ever read there.
func TestTheLaneTakesTheDocumentsGets(t *testing.T) {
	padded := strings.TrimSuffix(getDoc(fileID, channel), "}") + strings.Repeat(" ", documentAsk) + "}"
	for _, tc := range []struct {
		name, kind, payload string
		want                bool
	}{
		{"a document's get", "file", getDoc(fileID, channel), true},
		{"a plain get", "file", get(fileID, channel), false},
		{"the field set to false", "file", strings.Replace(getDoc(fileID, channel), "true", "false", 1), false},
		{"another kind", "history", getDoc(fileID, channel), false},
		{"an upload", "file", putAll("chart.png", channel, png(9)), false},
		{"a padded get", "file", padded, false},
	} {
		if got := Lane().Takes(requests.Request{Kind: tc.kind, Payload: []byte(tc.payload)}); got != tc.want {
			t.Errorf("%s: %v, want %v", tc.name, got, tc.want)
		}
	}
	r := newRig(t)
	r.mm.file(t, fileID, "a.pdf", "pdf", pdfMime, 99, false, pdf(99))
	for payload, want := range map[string]string{
		padded: "larger than it may be",
		`{"op":"copy","channel":"home","seq":4,"document":true}`: "with the get op only",
	} {
		if _, err := r.ask(t, payload); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: err %v, want %q", payload[:30], err, want)
		}
	}
	if len(r.mm.seen()) != 0 {
		t.Fatalf("Mattermost was read: %v", r.mm.seen())
	}
}

// Images and text files are no documents, whatever they are named.
func TestAPictureOrATextIsNoDocument(t *testing.T) {
	r := newRig(t)
	for _, info := range []mm.FileInfo{
		{Extension: "png", MimeType: "image/png"}, {Extension: "txt", MimeType: "text/plain"},
	} {
		if isDocument(info) {
			t.Errorf("%s is called a document", info.Extension)
		}
	}
	r.mm.file(t, fileID, "a.txt", "txt", "text/plain", textBytes+9, false, bytes.Repeat([]byte("a"), textBytes+9))
	replies, err := r.ask(t, getDoc(fileID, channel))
	if err != nil {
		t.Fatal(err)
	}
	if got := len(theData(t, replies)); got != textBytes {
		t.Fatalf("%d bytes of a text file served", got)
	}
}
