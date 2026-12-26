// Package metrics writes the login service's metrics page in Prometheus's
// text format (version 0.0.4) and serves it on a listener of its own
// (ADR-044 points 3 and 4; docs/arc42/08-crosscutting-concepts.md, section
// 8.4).
//
// It is a small writer of its own, not the Prometheus client library: the
// series are few and their labels fixed. The bridge's module has the same
// shape (one writer per Go module, ADR-044 point 4). No label value may name a
// person, an agent or a home: every value comes from a fixed list the caller
// owns.
package metrics

import (
	"io"
	"strconv"
	"strings"
	"sync"
)

// ContentType is the page's media type.
const ContentType = "text/plain; version=0.0.4; charset=utf-8"

// Family is one metric: its name, help text, type (counter, gauge,
// histogram) and samples, written in the given order.
type Family struct {
	Name, Help, Type string
	Samples          []Sample
}

// Sample is one line: the family's name with Suffix (empty, or `_bucket`,
// `_sum`, `_count` for a histogram), its labels in the given order and its
// value. A histogram bucket carries `le` as its last label.
type Sample struct {
	Suffix string
	Labels []Label
	Value  float64
}

// Label is one name and value; the value is escaped when written.
type Label struct {
	Name, Value string
}

// Write writes fams to w: per family `# HELP`, `# TYPE`, then its samples.
// It returns the first write error.
func Write(w io.Writer, fams []Family) error {
	ew := &errWriter{w: w}
	for _, f := range fams {
		ew.str("# HELP " + f.Name + " " + helpEscaper.Replace(f.Help) + "\n")
		ew.str("# TYPE " + f.Name + " " + f.Type + "\n")
		for _, s := range f.Samples {
			ew.str(f.Name + s.Suffix + labels(s.Labels) + " " + strconv.FormatFloat(s.Value, 'g', -1, 64) + "\n")
		}
	}
	return ew.err
}

// labels is `{a="1",b="2"}`, or nothing without labels.
func labels(ls []Label) string {
	if len(ls) == 0 {
		return ""
	}
	var b strings.Builder
	b.WriteByte('{')
	for i, l := range ls {
		if i > 0 {
			b.WriteByte(',')
		}
		b.WriteString(l.Name + `="` + valueEscaper.Replace(l.Value) + `"`)
	}
	b.WriteByte('}')
	return b.String()
}

// The text format's escapes: a label value escapes backslash, double quote
// and newline; a help text backslash and newline.
var (
	valueEscaper = strings.NewReplacer(`\`, `\\`, `"`, `\"`, "\n", `\n`)
	helpEscaper  = strings.NewReplacer(`\`, `\\`, "\n", `\n`)
)

// errWriter keeps the first error and writes nothing after it.
type errWriter struct {
	w   io.Writer
	err error
}

func (e *errWriter) str(s string) {
	if e.err == nil {
		_, e.err = io.WriteString(e.w, s)
	}
}

// Registry collects the families of the page from the parts that know them;
// each scrape asks every source anew, in the order they were added. A nil
// Registry takes nothing and gathers nothing, so a caller without the page
// needs no branch.
type Registry struct {
	mu      sync.Mutex
	sources []func() []Family
}

// Add adds a source of families.
func (r *Registry) Add(source func() []Family) {
	if r == nil || source == nil {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.sources = append(r.sources, source)
}

// Gather is every source's families, in the order the sources were added.
func (r *Registry) Gather() []Family {
	if r == nil {
		return nil
	}
	r.mu.Lock()
	sources := append([]func() []Family(nil), r.sources...)
	r.mu.Unlock()
	var out []Family
	for _, s := range sources {
		out = append(out, s()...)
	}
	return out
}

// Gauge is a family of one sample without labels.
func Gauge(name, help string, v float64) Family {
	return Family{Name: name, Help: help, Type: "gauge", Samples: []Sample{{Value: v}}}
}
