package store

import (
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/nats-io/nats.go/jetstream"
)

var errTable = errors.New("the table is away")

// reactionKV is the bucket Reaction works on: a value and a revision, plus a
// call log. What it asks, in which order, and with which revision is the
// contract a move must keep. A bump is another writer winning that many
// writes: the write answers a wrong sequence and the key moves on, so the
// caller's next read sees the newer revision.
type reactionKV struct {
	jetstream.KeyValue // the rest of the interface is not the caller's to use
	calls              []string
	keys               []string
	value              []byte
	rev                uint64
	bump               int
	failGet            error
	failCreate         error
	failUpdate         error
	failDelete         error
}

func (k *reactionKV) record(call, key string) {
	k.calls = append(k.calls, call)
	k.keys = append(k.keys, key)
}

func (k *reactionKV) Get(ctx context.Context, key string) (jetstream.KeyValueEntry, error) {
	k.record("get", key)
	if k.failGet != nil {
		return nil, k.failGet
	}
	if k.rev == 0 {
		return nil, jetstream.ErrKeyNotFound
	}
	return reactionEntry{value: k.value, rev: k.rev}, nil
}

func (k *reactionKV) Create(ctx context.Context, key string, value []byte, opts ...jetstream.KVCreateOpt) (uint64, error) {
	k.record("create", key)
	if k.failCreate != nil {
		return 0, k.failCreate
	}
	if k.bump > 0 {
		k.bump--
		k.value, k.rev = []byte("{}"), 1
		return 0, wrongSequence()
	}
	k.value, k.rev = value, k.rev+1
	return k.rev, nil
}

func (k *reactionKV) Update(ctx context.Context, key string, value []byte, rev uint64) (uint64, error) {
	k.record(fmt.Sprintf("update@%d", rev), key)
	if k.failUpdate != nil {
		return 0, k.failUpdate
	}
	if k.bump > 0 {
		k.bump--
		k.rev++
		return 0, wrongSequence()
	}
	if rev != k.rev {
		return 0, wrongSequence()
	}
	k.value, k.rev = value, rev+1
	return k.rev, nil
}

func (k *reactionKV) Delete(ctx context.Context, key string, opts ...jetstream.KVDeleteOpt) error {
	k.record("delete", key)
	if k.failDelete != nil {
		return k.failDelete
	}
	k.value, k.rev = nil, 0
	return nil
}

// reactionEntry is the value and revision a read answers with.
type reactionEntry struct {
	jetstream.KeyValueEntry
	value []byte
	rev   uint64
}

func (e reactionEntry) Value() []byte    { return e.value }
func (e reactionEntry) Revision() uint64 { return e.rev }

// wrongSequence is what the server answers a write at a revision the key has
// moved past.
func wrongSequence() error {
	return &jetstream.APIError{ErrorCode: jetstream.JSErrCodeStreamWrongLastSequence}
}

// Reaction's calls, their order and the races they answer: a key that is not
// there is created, one that is is updated at the revision read, and one whose
// last sender leaves is deleted; a write that lost a race is read again, five
// read-write rounds in all, and a sixth loss gives up with a conflict. A delete
// of a key already gone counts as done, another failure is returned unread,
// and a value that is not a table is refused, naming the key.
func TestReactionPinsItsCallsAndItsRaces(t *testing.T) {
	key := "r.home.1." + hex.EncodeToString([]byte("thumbsup"))
	cases := []struct {
		name                   string
		rev                    uint64
		value                  string
		sender                 string
		add                    bool
		bump                   int
		failGet, failCreate    error
		failUpdate, failDelete error
		wantCalls              string
		wantN                  int
		wantErr                error
		wantText               string
	}{
		{"a new reaction is created", 0, "", "b", true, 0, nil, nil, nil, nil,
			"get,create", 1, nil, ""},
		{"a second sender updates at the revision read", 3, `{"a":true}`, "b", true, 0, nil, nil, nil, nil,
			"get,update@3", 2, nil, ""},
		{"the last sender's departure deletes the key", 3, `{"a":true}`, "a", false, 0, nil, nil, nil, nil,
			"get,delete", 0, nil, ""},
		{"a departure from no key touches nothing", 0, "", "b", false, 0, nil, nil, nil, nil,
			"get", 0, nil, ""},
		{"a write that lost a race is read again", 3, `{"a":true}`, "b", true, 1, nil, nil, nil, nil,
			"get,update@3,get,update@4", 2, nil, ""},
		{"a create that lost a race is read again", 0, "", "b", true, 1, nil, nil, nil, nil,
			"get,create,get,update@1", 1, nil, ""},
		{"five lost races give up", 0, "", "b", true, 5, nil, nil, nil, nil,
			"get,create,get,update@1,get,update@2,get,update@3,get,update@4", 0, jetstream.ErrKeyExists, ""},
		{"a read failure is returned", 3, `{"a":true}`, "b", true, 0, errTable, nil, nil, nil,
			"get", 0, errTable, ""},
		{"a delete of a key already gone is done", 3, `{"a":true}`, "a", false, 0, nil, nil, nil, jetstream.ErrKeyNotFound,
			"get,delete", 0, nil, ""},
		{"another delete failure is returned", 3, `{"a":true}`, "a", false, 0, nil, nil, nil, errTable,
			"get,delete", 0, errTable, ""},
		{"an update failure is returned", 3, `{"a":true}`, "b", true, 0, nil, nil, errTable, nil,
			"get,update@3", 0, errTable, ""},
		{"a value that is not a table is refused", 3, "{", "b", true, 0, nil, nil, nil, nil,
			"get", 0, nil, key},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			table := &reactionKV{
				value:      []byte(tc.value),
				rev:        tc.rev,
				bump:       tc.bump,
				failGet:    tc.failGet,
				failCreate: tc.failCreate,
				failUpdate: tc.failUpdate,
				failDelete: tc.failDelete,
			}
			kv := &KV{kv: table}
			n, err := kv.Reaction(context.Background(), "home", "1", "thumbsup", tc.sender, tc.add)
			if tc.wantText != "" {
				if err == nil || !strings.Contains(err.Error(), tc.wantText) {
					t.Fatalf("err %v, want one naming %q", err, tc.wantText)
				}
			} else if !errors.Is(err, tc.wantErr) || (err != nil) != (tc.wantErr != nil) {
				t.Fatalf("err %v, want %v", err, tc.wantErr)
			}
			if got := strings.Join(table.calls, ","); got != tc.wantCalls {
				t.Fatalf("calls %q, want %q", got, tc.wantCalls)
			}
			if n != tc.wantN {
				t.Fatalf("count %d, want %d", n, tc.wantN)
			}
			for _, got := range table.keys {
				if got != key {
					t.Fatalf("key %q, want %q", got, key)
				}
			}
		})
	}
}
