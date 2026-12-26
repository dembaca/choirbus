// Package metrics writes the Prometheus text format, version 0.0.4, for the few
// series a service shows (ADR-044): no client library, no registry. The caller
// holds the values and hands them over at each scrape.
package metrics

import (
	"fmt"
	"io"
	"strconv"
	"strings"
)

// Label is one name and value of a sample.
type Label struct{ Name, Value string }

// Sample is one line of a family. Suffix is added to the family's name: a
// histogram's _bucket, _sum and _count. A bucket's le is its last label, the
// last bucket's value is the literal "+Inf".
type Sample struct {
	Suffix string
	Labels []Label
	Value  float64
}

// Family is one metric: its name, help, type and samples, written in the order
// given.
type Family struct {
	Name, Help, Type string
	Samples          []Sample
}

var (
	helpEscape  = strings.NewReplacer(`\`, `\\`, "\n", `\n`)
	valueEscape = strings.NewReplacer(`\`, `\\`, "\n", `\n`, `"`, `\"`)
)

// Write writes the families to w and returns the first write error.
func Write(w io.Writer, fams []Family) error {
	var b strings.Builder
	for _, f := range fams {
		fmt.Fprintf(&b, "# HELP %s %s\n# TYPE %s %s\n", f.Name, helpEscape.Replace(f.Help), f.Name, f.Type)
		for _, s := range f.Samples {
			writeSample(&b, f.Name, s)
		}
	}
	_, err := io.WriteString(w, b.String())
	return err
}

func writeSample(b *strings.Builder, name string, s Sample) {
	b.WriteString(name + s.Suffix)
	if len(s.Labels) > 0 {
		sep := "{"
		for _, l := range s.Labels {
			b.WriteString(sep + l.Name + `="` + valueEscape.Replace(l.Value) + `"`)
			sep = ","
		}
		b.WriteString("}")
	}
	b.WriteString(" " + strconv.FormatFloat(s.Value, 'g', -1, 64) + "\n")
}
