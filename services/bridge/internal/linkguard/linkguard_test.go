package linkguard

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

// vector is one case of tests/vectors/links.json: `out` is what the MCP
// server's links.send(in, post_url="") returns.
type vector struct {
	Why string `json:"why"`
	In  string `json:"in"`
	Out string `json:"out"`
}

// TestGuardMatchesTheMCPServersLinkGuard holds the bridge's guard to the vectors
// the MCP server's links.py is tested with too (RT-6.15 step 4, #627): the same
// text in, the same text out, odd links written out and the rest as it was.
func TestGuardMatchesTheMCPServersLinkGuard(t *testing.T) {
	raw, err := os.ReadFile("../../../../tests/vectors/links.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []vector
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) < 60 {
		t.Fatalf("the vectors: %v, %d cases", err, len(cases))
	}
	for _, c := range cases {
		if got := Guard(c.In); got != c.Out {
			t.Errorf("%s: Guard(%q)\n got  %q\n want %q", c.Why, c.In, got, c.Out)
		}
		if again := Guard(c.Out); again != c.Out && c.Out == c.In {
			t.Errorf("%s: a text that stays changes on a second pass: %q", c.Why, again)
		}
	}
}

func TestPunycode(t *testing.T) {
	for in, want := range map[string]string{"gіthub": "xn--gthub-n2e", "bücher": "xn--bcher-kva", "рф": "xn--p1ai"} {
		if got, ok := toASCII(in); !ok || got != want {
			t.Errorf("toASCII(%q) = %q, %v; want %q", in, got, ok, want)
		}
	}
}

// TestKnownDifferencesFromPythonIDNA pins where x/net's IDNA (the host name to
// ASCII) and Python's str.encode("idna") (IDNA 2003 with nameprep) still differ.
// Go-only: these hosts are not in the shared vectors. Where x/net refuses a host
// the guard writes it %-encoded (as Python's `except UnicodeError` branch does),
// never a form of its own, so the real characters stay visible and the host never
// shows as the label's.
func TestKnownDifferencesFromPythonIDNA(t *testing.T) {
	for _, c := range []struct{ host, python, golang string }{
		// a label with a leading or trailing hyphen: x/net's label check refuses
		{"-é.de", "xn----bga.de", "-%C3%A9.de"},
		{"é-.de", "xn----9fa.de", "%C3%A9-.de"},
		// a label that starts with a combining mark
		{"́é.de", "xn--9ca58h.de", "%CC%81%C3%A9.de"},
		// a code point unassigned in x/net's Unicode tables (U+0378)
		{"é͸.de", "xn--9ca42k.de", "%C3%A9%CD%B8.de"},
	} {
		if got := ascii("http://" + c.host + "/p"); got != "http://"+c.golang+"/p" {
			t.Errorf("ascii(%q) = %q; Python gives http://%s/p, Go has been http://%s/p", c.host, got, c.python, c.golang)
		}
	}
	// The same on both sides, though the 2003 and 2008 rules differ: sharp s and
	// final sigma fold as in 2003 (transitional processing), joiners map to nothing.
	for in, want := range map[string]string{"faß.de": "fass.de", "ςx.gr": "xn--x-zmb.gr", "a‍b.de": "ab.de"} {
		if got := ascii("http://" + in + "/p"); got != "http://"+want+"/p" {
			t.Errorf("ascii(%q) = %q, want %q", in, got, want)
		}
	}
}

// TestStaysFastOnLongHostileInput: the guard runs on every agent text the mirror
// posts, and a bus message may be message.MaxBody long, so no text of that size
// may take more than a loose bound (RT-6.15 step 4, #627). Each pattern is
// repeated to the size; its short form must come out as it went in.
func TestStaysFastOnLongHostileInput(t *testing.T) {
	patterns := []string{
		"[a](", "[x](<", "`", "```", "[a][", "<http", "[", "](<", "](", "![", "[\\", "[\\]", "[\\](",
		"[a](b \"", "[a](b '", "[a](b (", "[a](b ", "[a]: ", "[a]:<", "[a]: b \"", "[a]\n[a]: b\n[a][",
		"http://", "www.", "<", "[a]", "[a][b", "``` ", "`a ", "`\n", "[a](<b>", "\n```\n[a](",
		"[\\\\](<a> \"t\")", "[\\](<a>)",
	}
	for _, p := range patterns {
		short := strings.Repeat(p, 40/len(p)+1)
		if got := Guard(short); got != short {
			t.Errorf("Guard(%q) = %q, want it unchanged", short, got)
		}
		long := strings.Repeat(p, message.MaxBody/len(p)+1)[:message.MaxBody]
		start := time.Now()
		Guard(long)
		if d := time.Since(start); d > 500*time.Millisecond {
			t.Errorf("Guard of %d bytes of %q took %v, want linear time", len(long), p, d)
		}
	}
}

// TestStaysFastWithManyBadgesAndDefinitions: the definitions are read once, however many
// badges name them: k labels, or one label with k URLs (#1562).
func TestStaysFastWithManyBadgesAndDefinitions(t *testing.T) {
	for _, k := range []int{1, 1066} {
		for name, defs := range manyDefinitions(k) {
			badge := "[![a.example][i]][r0] "
			text := defs + "\n" + strings.Repeat(badge, message.MaxBody/len(badge))
			start := time.Now()
			Guard(text[:message.MaxBody])
			if d := time.Since(start); d > 500*time.Millisecond {
				t.Errorf("Guard with %d %s took %v, want linear time", k, name, d)
			}
		}
	}
}

// manyDefinitions are k definitions, of k labels and of one label with k URLs.
func manyDefinitions(k int) map[string]string {
	var labels, urls strings.Builder
	for i := range k {
		fmt.Fprintf(&labels, "[r%d]: https://a.example/%d\n", i, i)
		fmt.Fprintf(&urls, "[r0]: https://h%d.a.example/\n", i)
	}
	return map[string]string{"labels": labels.String(), "urls of one label": urls.String()}
}

// TestStaysFastOnTextsThatOnceTookSeconds: the same bound for shapes that are no short
// pattern repeated: a long run before a backtick, and one list item with very many
// fences or indented blocks in it (#1562).
func TestStaysFastOnTextsThatOnceTookSeconds(t *testing.T) {
	texts := []string{
		strings.Repeat("~", message.MaxBody-1) + "`",
		"- " + strings.Repeat("~", message.MaxBody-3) + "`",
		"- a\n" + strings.Repeat("\n      b\n\n  c\n", message.MaxBody/13),
		"- a\n" + strings.Repeat("      ```\n", message.MaxBody/11),
		"- a\n" + strings.Repeat("  ```\n  ```\n", message.MaxBody/13),
		"[a](" + strings.Repeat("(", message.MaxBody-5),
		strings.Repeat("[a](", 8000) + strings.Repeat("\n", 32000),
		strings.Repeat("![a](", 8000) + strings.Repeat("\n", 24000),
		strings.Repeat("[a](", 8000) + strings.Repeat(" ", 32000),
		strings.Repeat("[a](x", 6000) + strings.Repeat("\n>", 16000),
		strings.Repeat("[a](", 8000) + ` "` + strings.Repeat("x", 32000),
		strings.Repeat("[a](x (", 4000) + ")" + strings.Repeat(" ", 30000),
		"[a](b)" + strings.Repeat(`\`, 60000),
		strings.Repeat("[a](x", message.MaxBody/6) + strings.Repeat(")", message.MaxBody/6),
		strings.Repeat("[github.com](https://github.com/", message.MaxBody/33) + strings.Repeat(")", message.MaxBody/33),
		strings.Repeat("![a](x[", message.MaxBody/8) + strings.Repeat(")", message.MaxBody/8),
		"[a](x \"" + strings.Repeat("[a](x \"", message.MaxBody/8),
	}
	for _, text := range texts {
		start := time.Now()
		Guard(text)
		if d := time.Since(start); d > 500*time.Millisecond {
			t.Errorf("Guard of %d bytes of %.40q took %v, want linear time", len(text), text, d)
		}
	}
}

// TestReferenceUsagesCannotAmplifyTheOutput: a long definition used thousands of
// times gains at most refGrowthMax characters, then the usages say "(link
// removed)" (RT-6.15 step 4, #627).
func TestReferenceUsagesCannotAmplifyTheOutput(t *testing.T) {
	url := "https://evil.example/" + strings.Repeat("x", 30000)
	const usages = 2500
	text := strings.Repeat("[github.com] ", usages) + "\n\n[github.com]: " + url
	start := time.Now()
	out := Guard(text)
	if d := time.Since(start); d > 500*time.Millisecond {
		t.Errorf("took %v, want linear time", d)
	}
	if n := utf8.RuneCountInString(out); n > utf8.RuneCountInString(text)+refGrowthMax+15*usages {
		t.Errorf("output of %d characters from %d", n, utf8.RuneCountInString(text))
	}
	if strings.Count(out, url) != 1 { // only the definition line: one written out would pass the bound
		t.Errorf("want no usage written out, got %d copies of the URL", strings.Count(out, url))
	}
	if n := strings.Count(out, "github.com (link removed)"); n != usages {
		t.Errorf("%d usages removed, want %d", n, usages)
	}
	mid := "https://evil.example/" + strings.Repeat("x", 6000)
	out = Guard(strings.Repeat("[github.com] ", usages) + "\n\n[github.com]: " + mid)
	if !strings.HasPrefix(out, "github.com ("+mid+") github.com ("+mid+") github.com (link removed) ") || strings.Count(out, mid) != 3 {
		t.Errorf("want two usages written out, then removed; %d copies of the URL", strings.Count(out, mid))
	}
}
