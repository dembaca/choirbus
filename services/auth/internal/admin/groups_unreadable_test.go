package admin

// RT-6.61 (the reviewer's fourth point): a home's group record that cannot be read is shown as
// unreadable with its revision, and a change with that revision as If-Match replaces it.

import (
	"net/http"
	"testing"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// pushRaw puts value at key in the store's bucket, as a value of another kind would land there.
func pushRaw(t *testing.T, s *directory.Store, key, value string) {
	t.Helper()
	js, _ := storeJS.Load(s)
	kv, err := js.(jetstream.JetStream).KeyValue(ctx(t), directory.DefaultBucket)
	noErr(t, err)
	_, err = kv.Put(ctx(t), key, []byte(value))
	noErr(t, err)
}

func TestAnUnreadableGroupRecordIsReplacedOverItsRevision(t *testing.T) {
	e := groupsEnv(t, nil)
	pushRaw(t, e.store, "homegroups.teamhome", `{"name":"teamhome","groups":[],"sub":"x"}`)
	v, tag := e.groups(t, groupsCall{path: adminGroups, tok: e.admin, code: http.StatusOK})
	expect(t, v.Unreadable && tag != "" && len(v.Groups) == 0, "the view of an unreadable record: %q %+v", tag, v)
	add := `{"add":["/teams/alpha"]}`
	e.groups(t, groupsCall{path: adminGroups, tok: e.admin, body: add, code: http.StatusPreconditionRequired})
	e.groups(t, groupsCall{path: adminGroups, tok: e.admin, body: add, ifMatch: `"1"`, code: http.StatusConflict})
	v, _ = e.groups(t, groupsCall{path: adminGroups, tok: e.admin, body: add, ifMatch: tag, code: http.StatusOK})
	expect(t, !v.Unreadable && onlyRow(t, v, "replaced").Path == "/teams/alpha", "the replacement: %+v", v)
	g, _, found, err := e.store.HomeGroups(ctx(t), "teamhome")
	noErr(t, err)
	expect(t, found && len(g.Groups) == 1, "the record after: %+v", g)
}
