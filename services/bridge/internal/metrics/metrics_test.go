package metrics

import (
	"errors"
	"strings"
	"testing"
)

func TestWriteTheExactText(t *testing.T) {
	var b strings.Builder
	err := Write(&b, []Family{
		{Name: "a_total", Help: "A \\ counter\nof \"two\" lines.", Type: "counter", Samples: []Sample{
			{Labels: []Label{{"x", "a\\b\"c\nd"}, {"y", "2"}}, Value: 3},
		}},
		{Name: "h_seconds", Help: "A histogram.", Type: "histogram", Samples: []Sample{
			{Suffix: "_bucket", Labels: []Label{{"le", "0.5"}}, Value: 1},
			{Suffix: "_bucket", Labels: []Label{{"le", "+Inf"}}, Value: 2},
			{Suffix: "_sum", Value: 1.25},
			{Suffix: "_count", Value: 2},
		}},
	})
	if err != nil {
		t.Fatal(err)
	}
	want := `# HELP a_total A \\ counter\nof "two" lines.
# TYPE a_total counter
a_total{x="a\\b\"c\nd",y="2"} 3
# HELP h_seconds A histogram.
# TYPE h_seconds histogram
h_seconds_bucket{le="0.5"} 1
h_seconds_bucket{le="+Inf"} 2
h_seconds_sum 1.25
h_seconds_count 2
`
	if b.String() != want {
		t.Fatalf("got\n%s\nwant\n%s", b.String(), want)
	}
}

type broken struct{}

func (broken) Write([]byte) (int, error) { return 0, errors.New("broken pipe") }

func TestWriteReturnsTheWriteError(t *testing.T) {
	if err := Write(broken{}, []Family{{Name: "a", Help: "A.", Type: "gauge"}}); err == nil {
		t.Fatal("no error")
	}
}
