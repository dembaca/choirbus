package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"fmt"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/bridge/internal/config"
)

// namedTLSServer starts a NATS server on 127.0.0.1 with handshake_first whose
// self-signed certificate names only dnsName, not the address the bridge
// dials; it returns the tls:// URL, the certificate file and the seed file of
// the one nkey user it lets in.
func namedTLSServer(t *testing.T, dnsName string) (string, string, string) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: dnsName},
		NotBefore: time.Now().Add(-time.Minute), NotAfter: time.Now().Add(time.Hour),
		KeyUsage:    x509.KeyUsageDigitalSignature | x509.KeyUsageCertSign,
		ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		DNSNames:    []string{dnsName}, IsCA: true, BasicConstraintsValid: true,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	certFile := filepath.Join(dir, "cert.pem")
	if err := os.WriteFile(certFile, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0o600); err != nil {
		t.Fatal(err)
	}
	kp, _ := nkeys.CreateUser()
	seed, _ := kp.Seed()
	pub, _ := kp.PublicKey()
	seedFile := filepath.Join(dir, "bridge.nk")
	if err := os.WriteFile(seedFile, seed, 0o600); err != nil {
		t.Fatal(err)
	}
	srv, err := natsserver.NewServer(&natsserver.Options{
		Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true,
		TLSConfig: &tls.Config{Certificates: []tls.Certificate{{Certificate: [][]byte{der}, PrivateKey: key}},
			MinVersion: tls.VersionTLS12},
		TLSTimeout: 2, TLSHandshakeFirst: true,
		Nkeys: []*natsserver.NkeyUser{{Nkey: pub}},
	})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	return fmt.Sprintf("tls://127.0.0.1:%d", srv.Addr().(*net.TCPAddr).Port), certFile, seedFile
}

// CB_BRIDGE_NATS_TLS_NAME: the bridge dials the internal address of a server
// whose certificate names only its public name, and checks the certificate
// against that name, with the TLS handshake first. Without the name, or with
// one the certificate does not hold, the same dial fails the check; beside a
// URL that is not tls:// the name is refused.
func TestTheBridgeChecksTheCertificateAgainstTheTLSName(t *testing.T) {
	url, ca, seed := namedTLSServer(t, "nats.example")
	cfg := config.Config{NATSURL: url, SeedFile: seed, CAFile: ca, Inbox: "_INBOX_bridge",
		NATSTLSName: "nats.example"}
	nc, err := connect(cfg)
	if err != nil {
		t.Fatalf("with the TLS name: %v", err)
	}
	nc.Close()

	for _, name := range []string{"", "other.example"} {
		cfg.NATSTLSName = name
		if nc, err := connect(cfg); err == nil {
			nc.Close()
			t.Fatalf("TLS name %q: the certificate for nats.example passed for 127.0.0.1", name)
		}
	}

	cfg.NATSURL, cfg.NATSTLSName = "nats://127.0.0.1:4222", "nats.example"
	if _, err := connect(cfg); err == nil || !strings.Contains(err.Error(), "CB_BRIDGE_NATS_TLS_NAME") {
		t.Fatalf("beside nats://: %v", err)
	}
}
