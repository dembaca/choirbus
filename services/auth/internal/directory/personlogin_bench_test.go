package directory

// #1547: what a person's login reads of the directory, timed against a trust index of N records.
// An operator's login (callout authorizePerson) reads Visible, Readable, Answerable and TrustHomesOf;
// a member's (authorizeMember, refreshMember) Sphere and Answerable; each under one context, which
// carries one read of the trust index (loginCtx). Run with
//
//	GOMAXPROCS=2 go test -run '^$' -bench PersonLogin -benchtime 20x -count 8 ./internal/directory

import (
	"context"
	"strconv"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

// loginCtx is the context a login's reads share (#1547).
var loginCtx = WithTrustRead

func BenchmarkPersonLogin(b *testing.B) {
	for _, n := range []int{200, 1000, 3000} {
		s, now := benchStore(b, n)
		p := Persons{Store: s, Now: func() time.Time { return now }}
		b.Run("operator/N="+strconv.Itoa(n), func(b *testing.B) { benchLogin(b, p.operatorLogin) })
		b.Run("member/N="+strconv.Itoa(n), func(b *testing.B) { benchLogin(b, p.memberLogin) })
	}
}

// benchLogin times one login per iteration; a failed read fails the benchmark.
func benchLogin(b *testing.B, login func(context.Context, string) error) {
	b.ReportAllocs()
	for b.Loop() {
		c, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		err := login(loginCtx(c), "sub-ann")
		cancel()
		if err != nil {
			b.Fatal(err)
		}
	}
}

// operatorLogin is the directory reads of an operator's login.
func (p Persons) operatorLogin(c context.Context, sub string) error {
	if _, err := p.Visible(c, sub); err != nil {
		return err
	}
	if _, err := p.Readable(c, sub); err != nil {
		return err
	}
	if _, err := p.Answerable(c, sub); err != nil {
		return err
	}
	_, _, err := p.TrustHomesOf(c, Who{Sub: sub})
	return err
}

// memberLogin is the directory reads of a member's login.
func (p Persons) memberLogin(c context.Context, sub string) error {
	if _, err := p.Sphere(c, sub); err != nil {
		return err
	}
	_, err := p.Answerable(c, sub)
	return err
}

// benchStore is a store on an embedded nats-server (127.0.0.1) with ann (anchor ann.k) and n trust
// records: of every 20, 15 ended within the grace, 4 running, 1 a day past; 12 homes, ann a member
// of three and owner of one; every 20th agent hers, every 10th trusts her.
func benchStore(b *testing.B, n int) (*Store, time.Time) {
	b.Helper()
	c, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	s := benchOpen(b, c)
	now := time.Now()
	if _, err := s.Login(c, "sub-ann", "ann.k", "ann.k"); err != nil {
		b.Fatal(err)
	}
	for h := range 12 {
		if _, err := s.PutChannel(c, benchHome(h), 0); err != nil {
			b.Fatal(err)
		}
	}
	putBenchRecords(b, s, n, now)
	return s, now
}

// putBenchRecords writes benchStore's n trust records.
func putBenchRecords(b *testing.B, s *Store, n int, now time.Time) {
	b.Helper()
	c, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	for i := range n {
		if err := s.PutAgentTrust(c, benchRecord(i, now)); err != nil {
			b.Fatal(err)
		}
	}
}

// benchHome is benchStore's h-th home: ann owns the first and is a member of the next three.
func benchHome(h int) Channel {
	ch := Channel{Name: "home" + strconv.Itoa(h), Owner: "sub-x", Members: []string{"sub-x"}}
	switch {
	case h == 0:
		ch.Owner = "sub-ann"
	case h <= 3:
		ch.Members = append(ch.Members, "sub-ann")
	}
	return ch
}

// benchRecord is the i-th trust record of benchStore's mix.
func benchRecord(i int, now time.Time) AgentTrust {
	exp := now.Add(-time.Duration(1+i%23) * time.Hour) // ended within the grace
	switch i % 20 {
	case 0, 5, 10, 15:
		exp = now.Add(10 * time.Minute) // running
	case 19:
		exp = now.Add(-25 * time.Hour) // a day past
	}
	home := "home" + strconv.Itoa(i%12)
	r := AgentTrust{Agent: "agent-" + strconv.Itoa(i), Owner: "o" + strconv.Itoa(i%17), Channels: []string{home},
		Home: home, Exp: exp.Unix(), Iat: exp.Add(-15 * time.Minute).Unix(), Alias: "alias-" + strconv.Itoa(i)}
	if i%20 == 3 {
		r.Owner = "ann.k"
	}
	if i%10 == 7 {
		r.Trusted = []string{"ann.k"}
	}
	return r
}

// benchOpen starts a NATS server with JetStream on 127.0.0.1 and opens the store, as open does
// for a test.
func benchOpen(b *testing.B, c context.Context) *Store {
	b.Helper()
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: b.TempDir(), NoLog: true, NoSigs: true})
	if err != nil {
		b.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		b.Fatal("nats-server not ready")
	}
	b.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		b.Fatal(err)
	}
	b.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	if err != nil {
		b.Fatal(err)
	}
	s, err := Open(c, js, "", false)
	if err != nil {
		b.Fatal(err)
	}
	return s
}
