package metrics

import (
	"errors"
	"io"
	"math"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// ADR-044 point 4: tests pin the exact text of the page.
func TestWritePinsTheExactText(t *testing.T) {
	fams := []Family{
		{Name: "x_total", Help: "a counter\nwith a \\ in it", Type: "counter", Samples: []Sample{
			{Labels: []Label{{"result", "issued"}, {"reason", "none"}}, Value: 3},
			{Labels: []Label{{"result", "refused"}, {"reason", `a"b\c` + "\nd"}}, Value: 0},
		}},
		Gauge("x_up", "up", 1),
		{Name: "x_seconds", Help: "a histogram", Type: "histogram", Samples: []Sample{
			{Suffix: "_bucket", Labels: []Label{{"le", "0.5"}}, Value: 1},
			{Suffix: "_bucket", Labels: []Label{{"le", "+Inf"}}, Value: 2},
			{Suffix: "_sum", Value: 1.25},
			{Suffix: "_count", Value: 2},
		}},
		Gauge("x_big", "big and small", 1e21),
		Gauge("x_small", "small", 0.000001),
		Gauge("x_inf", "inf", math.Inf(1)),
	}
	var b strings.Builder
	if err := Write(&b, fams); err != nil {
		t.Fatal(err)
	}
	want := `# HELP x_total a counter\nwith a \\ in it
# TYPE x_total counter
x_total{result="issued",reason="none"} 3
x_total{result="refused",reason="a\"b\\c\nd"} 0
# HELP x_up up
# TYPE x_up gauge
x_up 1
# HELP x_seconds a histogram
# TYPE x_seconds histogram
x_seconds_bucket{le="0.5"} 1
x_seconds_bucket{le="+Inf"} 2
x_seconds_sum 1.25
x_seconds_count 2
# HELP x_big big and small
# TYPE x_big gauge
x_big 1e+21
# HELP x_small small
# TYPE x_small gauge
x_small 1e-06
# HELP x_inf inf
# TYPE x_inf gauge
x_inf +Inf
`
	if got := b.String(); got != want {
		t.Fatalf("page:\n%s\nwant:\n%s", got, want)
	}
}

type failAfter struct{ n int }

var errBroken = errors.New("broken")

func (f *failAfter) Write(p []byte) (int, error) {
	if f.n == 0 {
		return 0, errBroken
	}
	f.n--
	return len(p), nil
}

func TestWriteReturnsTheFirstErrorAndStops(t *testing.T) {
	w := &failAfter{n: 1}
	if err := Write(w, []Family{Gauge("a", "a", 1), Gauge("b", "b", 2)}); !errors.Is(err, errBroken) {
		t.Fatalf("err %v", err)
	}
	if w.n != 0 {
		t.Fatalf("wrote on after the error")
	}
}

func TestANilRegistryGathersNothing(t *testing.T) {
	var r *Registry
	r.Add(func() []Family { return []Family{Gauge("a", "a", 1)} })
	if got := r.Gather(); got != nil {
		t.Fatalf("gathered %v", got)
	}
}

func TestTheRegistryAsksEverySourceInOrderAtEachGather(t *testing.T) {
	var r Registry
	n := 0
	r.Add(func() []Family { n++; return []Family{Gauge("a", "a", float64(n))} })
	r.Add(func() []Family { return []Family{Gauge("b", "b", 2)} })
	r.Add(nil)
	r.Gather()
	got := r.Gather()
	if len(got) != 2 || got[0].Name != "a" || got[0].Samples[0].Value != 2 || got[1].Name != "b" {
		t.Fatalf("gathered %+v", got)
	}
}

func TestTheHandlerServesOnlyTheMetricsPath(t *testing.T) {
	var r Registry
	r.Add(func() []Family { return []Family{Gauge("a", "a", 1)} })
	srv := httptest.NewServer(Handler(&r))
	defer srv.Close()
	do := func(method, path string) (*http.Response, string) {
		t.Helper()
		req, _ := http.NewRequest(method, srv.URL+path, nil)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = resp.Body.Close() }()
		b, _ := io.ReadAll(resp.Body)
		return resp, string(b)
	}
	resp, body := do(http.MethodGet, "/metrics")
	if resp.StatusCode != 200 || body != "# HELP a a\n# TYPE a gauge\na 1\n" {
		t.Fatalf("GET: %d %q", resp.StatusCode, body)
	}
	if ct := resp.Header.Get("Content-Type"); ct != "text/plain; version=0.0.4; charset=utf-8" {
		t.Fatalf("content type %q", ct)
	}
	resp, body = do(http.MethodHead, "/metrics")
	if resp.StatusCode != 200 || body != "" || resp.Header.Get("Content-Type") != ContentType {
		t.Fatalf("HEAD: %d %q", resp.StatusCode, body)
	}
	for _, m := range []string{http.MethodPost, http.MethodPut, http.MethodDelete, http.MethodOptions} {
		if resp, _ := do(m, "/metrics"); resp.StatusCode != 405 || resp.Header.Get("Allow") != "GET, HEAD" {
			t.Fatalf("%s: %d", m, resp.StatusCode)
		}
	}
	for _, p := range []string{"/", "/metrics/", "/healthz", "/metricsx"} {
		if resp, _ := do(http.MethodGet, p); resp.StatusCode != 404 {
			t.Fatalf("GET %s: %d", p, resp.StatusCode)
		}
	}
}
