package mm

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"testing"
	"time"
)

// RT-6.67 step 12: a notice goes with set_online=false, so the bot's own post does
// not set its status back to online; Create keeps the plain path.
func TestRT667CreateQuietPassesSetOnlineFalse(t *testing.T) {
	var got []string
	c := fake(t, func(w http.ResponseWriter, r *http.Request) {
		got = append(got, r.URL.RequestURI())
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["root_id"] != nil && body["root_id"] != "root" {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		json.NewEncoder(w).Encode(map[string]any{"id": "p1"})
	})
	if id, err := c.CreateQuiet(context.Background(), "ch", "notice", "root", map[string]any{"cb_dm_notice": true}); err != nil || id != "p1" {
		t.Fatalf("%q %v", id, err)
	}
	if _, err := c.Create(context.Background(), "ch", "post", "", nil); err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 || got[0] != "/api/v4/posts?set_online=false" || got[1] != "/api/v4/posts" {
		t.Fatalf("paths %v", got)
	}
}

// RT-6.67 step 1: the bot's channels, DMs included, with their last post's time.
func TestRT667MyChannels(t *testing.T) {
	c := fake(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v4/users/me/channels" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.Write([]byte(`[{"id":"d1","type":"D","name":"a__b","last_post_at":5},{"id":"o1","type":"O","name":"home","last_post_at":7}]`))
	})
	chans, err := c.MyChannels(context.Background())
	if err != nil || len(chans) != 2 || chans[0] != (Channel{ID: "d1", Type: "D", Name: "a__b", LastPostAt: 5}) {
		t.Fatalf("%+v %v", chans, err)
	}
}

// RT-6.67 step 1: a 429 names its wait: Retry-After, else X-RateLimit-Reset.
func TestRT667A429NamesItsWait(t *testing.T) {
	for _, tc := range []struct {
		header, value string
		want          time.Duration
	}{{"Retry-After", "7", 7 * time.Second}, {"X-RateLimit-Reset", "3", 3 * time.Second}, {"", "", 0}} {
		c := fake(t, func(w http.ResponseWriter, r *http.Request) {
			if tc.header != "" {
				w.Header().Set(tc.header, tc.value)
			}
			w.WriteHeader(http.StatusTooManyRequests)
		})
		_, err := c.MyChannels(context.Background())
		var st *StatusError
		if !errors.As(err, &st) || st.Status != 429 || st.RetryAfter != tc.want {
			t.Fatalf("%s: %v", tc.header, err)
		}
	}
}
