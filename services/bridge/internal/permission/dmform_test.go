package permission

// RT-6.13 step 2 (#1804): what the bridge does to a DM's text, the link guard and the defused mentions,
// leaves the host's form byte for byte: a `Bash` command as inline code or as a block, whatever it holds.
// tests/vectors/permission-dm.json is the form, shared with the host and the console.

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
)

func TestTheHostsDMFormStaysByteForByte(t *testing.T) {
	raw, err := os.ReadFile("../../../../tests/vectors/permission-dm.json")
	if err != nil {
		t.Fatal(err)
	}
	var v struct {
		Cases []struct {
			Why, Text string
			Cut       int
		}
	}
	if err := json.Unmarshal(raw, &v); err != nil || len(v.Cases) == 0 {
		t.Fatalf("no vectors: %v", err)
	}
	for _, c := range v.Cases {
		if c.Cut != 0 {
			continue // the record's cut of a text the bridge already had
		}
		if got, err := text(c.Text, MaxPromptText); err != nil || got != c.Text {
			t.Errorf("%s: %v\n got %q\nwant %q", c.Why, err, got, c.Text)
		}
	}
}

func TestACommandStaysAsWrittenInBothForms(t *testing.T) {
	const command = "echo @channel @all @here [safe](http://evil.example/x) <http://a.example|b> <!-- | > & &#64;here"
	for name, code := range map[string]string{
		"inline":             "`" + command + "`",
		"a longer delimiter": "`` " + command + " `x` ``",
		"a block":            "```\n" + command + "\nx\n```",
	} {
		for _, after := range []string{"", "\n\nWhat follows # may still run.", "\n\nOther arguments:\n```\n{\"timeout\": 1}\n```",
			"\n\nAgent intent:\n```\n" + command + "\n```\nReply `yes abcde` or `no abcde`."} {
			dm := "🔐 **Permission for `Bash`?** · id `abcde`\n\nCommand:\n\n" + code + after
			if got, err := text(dm, MaxPromptText); err != nil || got != dm || strings.Contains(got, "\u200b") {
				t.Errorf("%s %q: %v\n got %q\nwant %q", name, after, err, got, dm)
			}
		}
	}
}
