package requests

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"testing"
	"time"
)

// RT-6.13 step 7: the host states its wait in the envelope (wait_ms);
// the bridge takes it with the time it received the request. An envelope field
// it does not know is ignored, so an older bridge reads a newer host's request
// as before, and a request without wait_ms has no bound.
func TestRT613TheEnvelopesWaitIsReadAndAnUnknownFieldIgnored(t *testing.T) {
	srv, nc := start(t)
	ch := watch(t, nc)
	got := make(chan Request, 2)
	startHandler(t, srv, nc, &Handler{Log: quiet, Prefix: "req",
		Handlers: map[string]Piece{"permission": func(_ context.Context, _ string, req Request) ([]Reply, error) {
			got <- req
			return []Reply{{Result: json.RawMessage(`{"v":1,"post":"p"}`)}}, nil
		}}})
	for _, c := range []struct {
		extra string
		wait  int64
	}{{`,"wait_ms":35000,"sent_by":"a later host"`, 35000}, {``, 0}} {
		before := time.Now()
		publish(t, nc, "req.permission.alice",
			fmt.Sprintf(`{"v":1,"request":%q,"kind":"permission","payload":{"op":"prompt"}%s}`, goodID, c.extra))
		var a answer
		if err := json.Unmarshal(want(t, ch, time.Second).Data, &a); err != nil || a.Error != "" {
			t.Fatalf("%q: answer %+v, %v", c.extra, a, err)
		}
		req := <-got
		if req.WaitMs != c.wait || req.Received.Before(before) || req.Received.After(time.Now()) {
			t.Errorf("%q: the piece got wait %d, received %v (sent after %v)", c.extra, req.WaitMs, req.Received, before)
		}
	}
}

// RT-6.13 step 7: Late is ErrLate (code "late") once the host's wait
// passed, never for a request without one, and a wait above MaxWait counts as
// MaxWait, also one so large its duration would overflow.
func TestRT613ARequestIsLateOnlyPastItsCappedWait(t *testing.T) {
	at := time.Unix(1_700_000_000, 0)
	for _, c := range []struct {
		wait  int64
		after time.Duration
		late  bool
	}{
		{35_000, 34 * time.Second, false},
		{35_000, 36 * time.Second, true},
		{0, time.Hour, false},
		{-1, time.Hour, false},
		{600_000, MaxWait - time.Second, false},
		{600_000, MaxWait + time.Second, true},
		{1 << 62, MaxWait + time.Second, true},
	} {
		err := Request{WaitMs: c.wait, Received: at}.Late(at.Add(c.after))
		if (err != nil) != c.late {
			t.Errorf("wait %d ms, %v later: %v", c.wait, c.after, err)
		}
		var coded Coder
		if c.late && (!errors.Is(err, ErrLate) || !errors.As(err, &coded) || coded.Code() != "late" ||
			failed(Request{}, err).Code != "late") {
			t.Errorf("wait %d ms: %v is not the code late", c.wait, err)
		}
	}
	if err := (Request{WaitMs: 5000}).Late(at); err != nil { // never received: not built by accept
		t.Errorf("a request without a receive time: %v", err)
	}
}
