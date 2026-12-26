package metrics

import (
	"bytes"
	"net/http"
	"strconv"
)

// Path is the page's only path.
const Path = "/metrics"

// Handler serves r's page at Path, without a token (ADR-044 point 3: the page
// holds counts only; a NetworkPolicy decides who reaches the listener). GET
// and HEAD answer 200 (HEAD without a body), any other method 405, any other
// path 404.
func Handler(r *Registry) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		if req.URL.Path != Path {
			http.NotFound(w, req)
			return
		}
		if req.Method != http.MethodGet && req.Method != http.MethodHead {
			w.Header().Set("Allow", "GET, HEAD")
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var buf bytes.Buffer
		_ = Write(&buf, r.Gather()) // a buffer never fails
		h := w.Header()
		h.Set("Content-Type", ContentType)
		h.Set("Cache-Control", "no-store")
		h.Set("Content-Length", strconv.Itoa(buf.Len()))
		w.WriteHeader(http.StatusOK)
		if req.Method == http.MethodGet {
			_, _ = w.Write(buf.Bytes())
		}
	})
}
