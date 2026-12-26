package mirror

import (
	"bytes"
	"log/slog"
	"testing"
)

// RT-6.13, ADR-022's amendment of 2026-12-23, point 7: a permission verdict on <bus>.ans is the host's
// to check. The bridge skips it, an allow and a deny with its prompt_ref alike, without a warning, a
// note, a copy or anything published: it never carries a verdict as an approval, and it adds no time
// of its own to a deny's prompt_ref, which only the console and the host read.
func TestRT613AVerdictIsSkippedSilentlyAndCarriedNowhere(t *testing.T) {
	bodies := []string{
		`{"v":1,"kind":"verdict","agent":"agent-a","request":"abcde","behavior":"allow","proof":"AAAA"}`,
		`{"v":1,"kind":"verdict","agent":"agent-a","request":"abcde","behavior":"allow"}`,
		`{"v":1,"kind":"verdict","agent":"agent-a","request":"abcde","behavior":"deny",` +
			`"prompt_ref":"1e29d970061e37f1ee00e760e14b5a2516a0e127ab70cbb5bbb9a70b2b7d45d4"}`,
	}
	for i, b := range bodies {
		skippedSilently(t, uint64(20+i), b)
	}
	// an answer that only names the kind in another spelling is no verdict, and is dropped as before
	if _, reason := DecodeAnswer([]byte(`{"v":1,"Kind":"verdict"}`)); reason == ReasonVerdict || reason == "" {
		t.Fatalf("another spelling: %q", reason)
	}
}

// skippedSilently gives one body to a console answer's reader and checks that it left nothing but its
// position: no post, reaction, answer or log line.
func skippedSilently(t *testing.T, seq uint64, b string) {
	t.Helper()
	if _, reason := DecodeAnswer([]byte(b)); reason != ReasonVerdict {
		t.Fatalf("%s: %q", b, reason)
	}
	m, sink, st, answers := answerMirror(t)
	var log bytes.Buffer
	m.Log = slog.New(slog.NewTextHandler(&log, nil))
	consoleAnswer(t, m, "alice~k", seq, []byte(b))
	left := len(sink.posts) + len(sink.reacted) + len(answers.m) + log.Len()
	if left != 0 {
		t.Fatalf("%s: posts %+v, answers %+v, log %q", b, sink.posts, answers.m, log.String())
	}
	if st.pos != seq {
		t.Fatalf("%s: the position is not saved", b)
	}
}
