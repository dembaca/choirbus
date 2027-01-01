package consumers

import (
	"context"
	"errors"
	"log/slog"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// refusingLab is a server on which "all" may do everything and the login service's user may not
// publish to the deny subjects, so no answer comes for those: a manager with streams for each,
// the service's with its log.
func refusingLab(t *testing.T, deny ...string) (all, m *Manager, logs *lockedBuf) {
	t.Helper()
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true,
		Users: []*server.User{{Username: "all", Password: "pwd"}, {Username: "refused", Password: "pwd",
			Permissions: &server.Permissions{Publish: &server.SubjectPermission{Deny: deny}}}}})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	connect := func(user string) *nats.Conn {
		nc, err := nats.Connect(srv.ClientURL(), nats.UserInfo(user, "pwd"), nats.ErrorHandler(func(*nats.Conn, *nats.Subscription, error) {}))
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(nc.Close)
		return nc
	}
	logs = &lockedBuf{}
	m, err = New(connect("refused"), Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.NewTextHandler(logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	return sweepLab(t, connect("all")), m, logs
}

// logHolds checks that one line of the log holds all of parts.
func logHolds(t *testing.T, logs *lockedBuf, parts ...string) {
	t.Helper()
	for line := range strings.SplitSeq(logs.String(), "\n") {
		if !slices.ContainsFunc(parts, func(p string) bool { return !strings.Contains(line, p) }) {
			return
		}
	}
	t.Errorf("no line of the log holds %q; the log:\n%s", parts, logs.String())
}

// RT-6.50 step 8: a login sees only homes that are open when its credential is issued. A
// consumer of the login that cannot be trimmed of a home no longer open at the second read is
// deleted under the person's lock, and the login is refused; the others keep their other homes.
// Here the service's user may not write consumers on ASKCARDS, so no answer comes and the login's
// time runs out in the update: the delete has time of its own.
func TestTrimLoginDeletesAConsumerItCannotUpdateAndFails(t *testing.T) {
	all, m, logs := refusingLab(t, "$JS.API.CONSUMER.CREATE.ASKCARDS.>")
	ensureRecords(t, all, ann1, "dev", "devops")
	ctx, cancel := context.WithTimeout(t.Context(), time.Second) // the login's deadline
	defer cancel()
	if err := m.TrimLogin(ctx, ann1.person, ann1.token, []string{"dev"}); err == nil {
		t.Fatal("a trim that could not update a consumer did not fail")
	}
	if !gone(t, m, AskCardsStream, ann1.cards().name) {
		t.Error("the askcards consumer still delivers the home no longer open")
	}
	wantHomes(t, m, ann1.goals(), "devops")
	logHolds(t, logs, `event="home not removed from the filters, consumer deleted"`, "under_lock=true",
		"consumer="+ann1.cards().name)
	wantNoLocks(t, m)
}

// RT-6.50 step 8: an agent's consumer of a home no longer open at the second read that cannot be
// deleted is DropHome's error, so the login is refused; a consumer of another home stays. Here the service's user may not delete consumers on BUS.
func TestDropHomeFailsWhenAConsumerCannotBeDeleted(t *testing.T) {
	all, m, _ := refusingLab(t, "$JS.API.CONSUMER.DELETE.BUS.>")
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	if err := all.EnsureGoals(ctx); err != nil {
		t.Fatal(err)
	}
	if err := all.Reconcile(ctx, "agent-a", "alice", "alice", []string{"dev", "devops"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	login, cancelLogin := context.WithTimeout(t.Context(), time.Second) // the login's deadline
	defer cancelLogin()
	if err := m.DropHome(login, "agent-a", "dev"); err == nil {
		t.Fatal("a DropHome that could not delete a consumer did not fail")
	}
	if gone(t, m, BusStream, "agent-a_ch_devops") {
		t.Error("the consumer of the open home was deleted")
	}
	wantNoLocks(t, m)
}

// RT-6.50 step 8: TrimLogin holds the lock of the person's logins throughout. A consumer of the
// login that cannot be read under it is deleted under it, and the login is refused; one it reads
// as someone else's is left, and the login is refused all the same. Here the service's user may
// not read consumers on ASKCARDS, so no answer comes and the login's time runs out in the read.
func TestTrimLoginDeletesUnderTheLockAConsumerItCannotRead(t *testing.T) {
	all, m, logs := refusingLab(t, "$JS.API.CONSUMER.INFO.ASKCARDS.>")
	ensureRecords(t, all, ann1, "dev", "devops")
	ctx, cancel := context.WithTimeout(t.Context(), time.Second) // the login's deadline
	defer cancel()
	if err := m.TrimLogin(ctx, ann1.person, ann1.token, []string{"dev"}); err == nil {
		t.Fatal("a trim that could not read a consumer did not fail")
	}
	if !gone(t, all, AskCardsStream, ann1.cards().name) {
		t.Error("the askcards consumer it could not read still delivers the home no longer open")
	}
	wantHomes(t, all, ann1.goals(), "devops")
	logHolds(t, logs, `event="home not removed from the filters, consumer deleted"`, "under_lock=true",
		"consumer="+ann1.cards().name)
	wantNoLocks(t, m)
}

func TestTrimLoginLeavesAConsumerItReadsAsAnothersAndFails(t *testing.T) {
	all, m, _ := refusingLab(t)
	// a consumer under the name of ann's login's goals consumer that is bob's
	id := Identity{Anchor: bob.person + ".k", Sub: "sub-" + bob.person}
	if _, err := all.js.AddConsumer(GoalsStream, &nats.ConsumerConfig{Durable: ann1.goals().name,
		DeliverSubject: PersonDeliver(ann1.token, "goals"), AckPolicy: nats.AckNonePolicy,
		FilterSubjects: []string{"goals.dev.v1", "goals.devops.v1"},
		Metadata:       id.into(map[string]string{metaPerson: bob.person, metaPersonLogin: ann1.token})}); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	if err := m.TrimLogin(ctx, ann1.person, ann1.token, []string{"dev"}); !errors.Is(err, errNotTheirs) {
		t.Fatalf("the trim: %v, want it refused for a consumer that is someone else's", err)
	}
	if gone(t, all, GoalsStream, ann1.goals().name) {
		t.Error("the consumer read as someone else's was deleted")
	}
	wantNoLocks(t, m)
}

// RT-6.50 step 8: many homes of one login no longer open at once (a group's) delete each of its
// consumers at most once, and all of its deletes share one deadline under the person's lock. Here
// the service's user may not read consumers, so the login's time runs out in the first read and
// every consumer is deleted; where it may not delete them either, no delete answers.
func TestTrimLoginDeletesEachConsumerOnceWithinOneDeadline(t *testing.T) {
	homes := []string{"dev", "devops", "qa", "ops", "web", "api"}
	t.Run("each consumer once", func(t *testing.T) {
		all, m, logs := refusingLab(t, "$JS.API.CONSUMER.INFO.>")
		ensureRecords(t, all, ann1, homes...)
		ctx, cancel := context.WithTimeout(t.Context(), time.Second) // the login's deadline
		defer cancel()
		if err := m.TrimLogin(ctx, ann1.person, ann1.token, homes); err == nil {
			t.Fatal("a trim that could not read its consumers did not fail")
		}
		pres, _ := PersonConsumerNames(ann1.person, ann1.token)
		for _, name := range []string{pres, ann1.goals().name, ann1.cards().name} {
			if n := strings.Count(logs.String(), `event="home not removed from the filters, consumer deleted"`+
				` person=`+ann1.person+` consumer=`+name+` `); n != 1 {
				t.Errorf("%s deleted %d times, want once; the log:\n%s", name, n, logs.String())
			}
		}
		wantBothGone(t, all, ann1)
		wantNoLocks(t, m)
	})
	t.Run("one deadline", func(t *testing.T) {
		all, m, _ := refusingLab(t, "$JS.API.CONSUMER.INFO.>", "$JS.API.CONSUMER.DELETE.>")
		ensureRecords(t, all, ann1, homes...)
		login := time.Second
		ctx, cancel := context.WithTimeout(t.Context(), login)
		defer cancel()
		start := time.Now()
		if err := m.TrimLogin(ctx, ann1.person, ann1.token, homes); err == nil {
			t.Fatal("a trim that could neither read nor delete its consumers did not fail")
		}
		if took, most := time.Since(start), login+trimTimeout/4+500*time.Millisecond; took > most {
			t.Errorf("the trim held the lock %v, want at most %v", took, most)
		}
		wantNoLocks(t, m)
	})
}

// RT-6.50 step 8: the deletes' budget counts only the time inside the deletes. Here the goals
// consumer's read fails at once (its stream is gone) and its delete is tried; then the askcards
// consumer's read takes the login's whole time (the service's user may not read on ASKCARDS), and
// its delete still has the budget's time.
func TestTrimLoginDeletesAfterAReadTookTheLoginsTime(t *testing.T) {
	all, m, logs := refusingLab(t, "$JS.API.CONSUMER.INFO.ASKCARDS.>")
	ensureRecords(t, all, ann1, "dev", "devops")
	if err := all.js.DeleteStream(GoalsStream); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), trimTimeout) // the login's deadline, longer than the budget
	defer cancel()
	if err := m.TrimLogin(ctx, ann1.person, ann1.token, []string{"dev"}); err == nil {
		t.Fatal("a trim that could not read its consumers did not fail")
	}
	if !gone(t, all, AskCardsStream, ann1.cards().name) {
		t.Errorf("the askcards consumer still delivers the home no longer open; the log:\n%s", logs.String())
	}
	wantNoLocks(t, m)
}

// RT-6.50 step 8: a consumer that reads nothing but the home no longer open is deleted within the
// deletes' budget too, never the login's deadline. Here the service's user may not delete
// consumers, so no delete answers.
func TestTrimLoginDeletesAConsumerOfTheHomeAloneWithinTheBudget(t *testing.T) {
	all, m, _ := refusingLab(t, "$JS.API.CONSUMER.DELETE.>")
	ensureRecords(t, all, ann1, "dev")
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second) // the login's deadline
	defer cancel()
	start := time.Now()
	if err := m.TrimLogin(ctx, ann1.person, ann1.token, []string{"dev"}); err == nil {
		t.Fatal("a trim that could not delete its consumers did not fail")
	}
	if took, most := time.Since(start), trimTimeout/4+500*time.Millisecond; took > most {
		t.Errorf("the trim held the lock %v, want at most %v", took, most)
	}
	wantNoLocks(t, m)
}
