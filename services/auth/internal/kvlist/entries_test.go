package kvlist

import (
	"context"
	"errors"
	"slices"
	"testing"

	"github.com/nats-io/nats.go/jetstream"
)

// valued is an entry with a value.
type valued struct {
	entry
	v string
}

func (e valued) Value() []byte { return []byte(e.v) }

// #1547: Entries reads keys and values from one watcher up to its marker; a key delivered twice
// keeps its later value, and the entries come sorted by key.
func TestEntriesKeepEachKeysLastValue(t *testing.T) {
	w := &fakeWatcher{ch: make(chan jetstream.KeyValueEntry, 4)}
	for _, e := range []valued{{entry{key: "b"}, "1"}, {entry{key: "a"}, "2"}, {entry{key: "b"}, "3"}} {
		w.ch <- e
	}
	w.ch <- nil
	kv := &fakeKV{w: w}
	es, err := Entries(context.Background(), kv, "x.>")
	if err != nil || len(es) != 2 {
		t.Fatalf("entries %v, err %v", es, err)
	}
	got := []string{es[0].Key() + "=" + string(es[0].Value()), es[1].Key() + "=" + string(es[1].Value())}
	if !slices.Equal(got, []string{"a=2", "b=3"}) {
		t.Fatalf("got %v", got)
	}
	wantStopped(t, w, kv, "x.>")
}

// #579 for Entries: a watcher that closes before its marker is a short listing, no entries.
func TestEntriesOfAClosedWatcherAreAShortListing(t *testing.T) {
	w := watcherWith("a")
	close(w.ch)
	es, err := Entries(context.Background(), &fakeKV{w: w})
	if !errors.Is(err, ErrShortListing) || es != nil {
		t.Fatalf("entries %v, err %v", es, err)
	}
	wantStopped(t, w, nil)
	w = watcherWith()
	w.ch <- nil
	if _, err := Entries(context.Background(), &fakeKV{w: w}); !errors.Is(err, jetstream.ErrNoKeysFound) {
		t.Fatalf("empty: %v", err)
	}
}

// wantStopped fails unless the watcher was stopped and, with kv, watched filters.
func wantStopped(t *testing.T, w *fakeWatcher, kv *fakeKV, filters ...string) {
	t.Helper()
	if !w.stopped {
		t.Fatal("the watcher was not stopped")
	}
	if kv != nil && !slices.Equal(kv.filters, filters) {
		t.Fatalf("filters %v", kv.filters)
	}
}
