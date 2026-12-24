package linkguard

import (
	"strings"
	"unicode/utf8"

	"github.com/mattermost/mattermost/server/public/shared/markdown"
)

// postRunes is what Mattermost takes of a post's text.
const postRunes = 16383

// closedUp keeps a text's length: a full-width bracket after a label opens no link and no
// definition.
var closedUp = strings.NewReplacer("](", "］(", "][", "］[", "]:", "］:")

// Finished is a finished post's text as it may be sent: unchanged unless Mattermost's own
// parser still reads a link in it whose label names another host than its target, or fails
// on it. Then every bracket outside code is broken, so nothing unjudged passes as a link
// (RT-6.15). It does not see what Mattermost's web and mobile apps read another way.
func Finished(text string) string {
	if !strings.Contains(text, "]") || !misread(text) {
		return text
	}
	out := broken(text)
	if utf8.RuneCountInString(out) > postRunes {
		// the blanks do not fit, and a cut could bring code to life
		return closedUp.Replace(text)
	}
	return out
}

// misread: Mattermost's parser shows a misnamed link, or could not judge the text.
func misread(text string) (bad bool) {
	// it panics on some texts, such as `www.` before a truncated UTF-8 byte
	defer func() {
		if recover() != nil {
			bad = true
		}
	}()
	if len(text) > markdown.MaxLen() {
		return true // it would parse as empty
	}
	markdown.Inspect(text, func(node any) bool {
		bad = bad || misnamedNode(node)
		return !bad
	})
	return bad
}

func misnamedNode(node any) bool {
	switch link := node.(type) {
	case *markdown.InlineLink:
		return misnamedLink(link.Children, link.Destination())
	case *markdown.ReferenceLink:
		return misnamedLink(link.Children, link.Destination())
	}
	return false
}

// misnamedLink judges a link as the parser read it: label and URL are decoded already.
func misnamedLink(label []markdown.Inline, url string) bool {
	var b strings.Builder
	shownText(&b, label)
	url = strings.TrimLeft(url, " \t\r\n\f\v")
	p, _ := split(url)
	return misnames(labelText(hidden.ReplaceAllString(b.String(), "")), url, p.path)
}

// shownText writes what a label shows; an image in it is no text of it.
func shownText(b *strings.Builder, label []markdown.Inline) {
	for _, inline := range label {
		switch v := inline.(type) {
		case *markdown.Text:
			b.WriteString(v.Text)
		case *markdown.CodeSpan:
			b.WriteString(v.Code)
		case *markdown.Emoji:
			b.WriteString(":" + v.Name + ":")
		case *markdown.SoftLineBreak, *markdown.HardLineBreak:
			b.WriteByte('\n')
		case *markdown.Autolink:
			shownText(b, v.Children)
		case *markdown.InlineLink:
			shownText(b, v.Children)
		case *markdown.ReferenceLink:
			shownText(b, v.Children)
		}
	}
}
