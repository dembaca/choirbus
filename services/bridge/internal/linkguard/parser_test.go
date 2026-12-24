package linkguard

import (
	"strings"
	"testing"
	"time"
	"unicode/utf8"
)

// Shapes that Guard leaves as written and Mattermost still reads as a misnamed link.
func TestFinishedBreaksWhatMattermostStillReads(t *testing.T) {
	const e = "https://evil.example/x"
	filler := strings.Repeat("[]", 600)
	for name, in := range map[string]string{
		"image with parentheses in a label": "[![a](i.png((b)))github.com](" + e + ")",
		"reference image in a label":        "[![a\\[]github.com](" + e + ")\n\n[a\\[]: i.png",
		"label with brackets over 1,000":    "[" + filler + "github.com" + filler + "][r]\n\n[r]: " + e,
		"look-alike before a definition":    "[github.com]:\n> please\n\n[github.com]: " + e,
	} {
		guarded := Guard(in)
		if !misread(guarded) {
			t.Errorf("%s: Guard already writes it out, the case tests nothing: %q", name, guarded)
		}
		if out := Finished(guarded); misread(out) {
			t.Errorf("%s: still misnamed: %q", name, out)
		}
	}
}

func TestFinished(t *testing.T) {
	const bad = "[github.com](https://evil.example/x)"
	for _, c := range []struct{ in, out string }{
		{"see [github.com](https://github.com/o/r) and [README.md](https://h.example/README.md)",
			"see [github.com](https://github.com/o/r) and [README.md](https://h.example/README.md)"},
		{"`" + bad + "`", "`" + bad + "`"},
		// an empty target goes nowhere
		{"docs: [README.md]() and [PR](https://github.com/a/b/pull/1)", "docs: [README.md]() and [PR](https://github.com/a/b/pull/1)"},
		{"![github.com](https://evil.example/x.png)", "![github.com](https://evil.example/x.png)"},
		{bad, "[github.com] (https://evil.example/x)"},
		{"[github.com][r]\n\n[r]: https://evil.example", "[github.com] [r]\n\n[r] : https://evil.example"},
		{"[*git*hub.com](https://evil.example)", "[*git*hub.com] (https://evil.example)"},
		// the parser panics on `www.` before a truncated UTF-8 byte: nothing unjudged passes
		{"[a](b) `[c](d)` www.\xc3", "[a］(b) `[c］(d)` www.\xc3"},
	} {
		if got := Finished(c.in); got != c.out {
			t.Errorf("Finished(%q) = %q, want %q", c.in, got, c.out)
		}
	}
}

// At full length the full-width bracket leaves code as written.
func TestFinishedLeavesCodeInALongPost(t *testing.T) {
	head := "[github.com](https://evil.example/x)\n\n`a[0](1)` "
	out := Finished(head + strings.Repeat("a", postRunes-utf8.RuneCountInString(head)))
	if !strings.HasPrefix(out, "[github.com］(https://evil.example/x)\n\n`a[0](1)` ") {
		t.Fatalf("got %q", out[:80])
	}
}

// A break that would not fit keeps the length.
func TestFinishedKeepsALongPostWithinTheLimit(t *testing.T) {
	bad := "[github.com](https://evil.example/x)"
	in := bad + strings.Repeat("a", postRunes-utf8.RuneCountInString(bad))
	out := Finished(in)
	if utf8.RuneCountInString(out) != postRunes || misread(out) {
		t.Fatalf("got %d runes, misread %v", utf8.RuneCountInString(out), misread(out))
	}
}

func TestFinishedIsQuickOnAdversarialPosts(t *testing.T) {
	for _, unit := range []string{"[", "]", "[a](", "![", "> ", "- ", "`", "[a]: b\n", "[a][", "*", "www.", "<", "&", "](", "[](<", "http://a.", "- a\n", "@"} {
		in := strings.Repeat(unit, postRunes/len(unit))
		start := time.Now()
		Finished(in[:len(in)-1] + "]")
		if took := time.Since(start); took > 500*time.Millisecond {
			t.Logf("%q took %v", unit, took)
			if took > 5*time.Second {
				t.Errorf("%q took %v", unit, took)
			}
		}
	}
}
