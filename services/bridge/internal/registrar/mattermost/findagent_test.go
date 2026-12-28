package mattermost

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
)

// RT-6.67 step 1: a bot's name counts as no account only when Mattermost itself
// answers so (a 404 with its error id); any other 404 is no answer.
func TestRT667NoAccountOfANameOnlyByMattermostsOwnAnswer(t *testing.T) {
	for body, wantErr := range map[string]bool{
		`{"id":"app.user.get_by_username.app_error","status_code":404}`: false,
		``:                     true,
		`{"id":"other.error"}`: true,
	} {
		ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(http.StatusNotFound)
			_, _ = io.WriteString(w, body)
		}))
		m, err := New(Config{URL: ts.URL, Token: adminToken}, quiet())
		if err != nil {
			t.Fatal(err)
		}
		a, err := m.FindAgent(context.Background(), "bb-agent-a")
		ts.Close()
		if a != nil || (err != nil) != wantErr {
			t.Fatalf("%q: %v %v", body, a, err)
		}
	}
}
