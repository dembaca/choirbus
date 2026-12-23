// Package realm is the bus's read right on Keycloak's users (ADR-023 point 5):
// admin.Persons over the admin REST API, with a service account's token from
// the client credentials grant.
package realm

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// ErrConfig marks a setting that refuses the start.
var ErrConfig = errors.New("realm config")

const (
	requestTimeout = 5 * time.Second
	tokenMargin    = 30 * time.Second
	maxBody        = 1 << 20
)

// Config configures the client.
type Config struct {
	Issuer   string // https://host/realms/<realm>
	ClientID string
	Secret   string
	// HTTP overrides the HTTP client (tests); nil: no redirect, 5 s.
	HTTP *http.Client
	Now  func() time.Time
}

// Client implements admin.Persons.
type Client struct {
	tokenURL  string
	adminBase string
	id        string
	secret    string
	http      *http.Client
	now       func() time.Time

	mu      sync.Mutex // guards tok, expires and fetch, never held across a request
	tok     string
	expires time.Time
	fetch   *tokenFetch // the token request under way, nil for none
}

// tokenFetch is one token request that every caller in the meantime waits for, each only up to
// its own deadline: a hanging Keycloak holds no caller past it (RT-6.61 step 7).
type tokenFetch struct {
	done chan struct{}
	tok  string
	err  error
}

// AdminBase derives https://host/admin/realms/<realm> from an issuer
// https://host/realms/<realm> (a prefix before /realms/ is kept).
func AdminBase(issuer string) (string, error) {
	u, err := url.Parse(strings.TrimRight(issuer, "/"))
	if err != nil || u.Host == "" {
		return "", fmt.Errorf("%w: issuer %q is not a URL", ErrConfig, issuer)
	}
	i := strings.LastIndex(u.Path, "/realms/")
	name := ""
	if i >= 0 {
		name = u.Path[i+len("/realms/"):]
	}
	if name == "" || strings.Contains(name, "/") {
		return "", fmt.Errorf("%w: issuer %q has no /realms/<name> path", ErrConfig, issuer)
	}
	u.Path = u.Path[:i] + "/admin/realms/" + name
	u.RawPath, u.RawQuery, u.Fragment = "", "", ""
	return u.String(), nil
}

// New checks the settings. A plain http issuer is accepted only on a
// loopback host, so that the secret never travels in the clear.
func New(c Config) (*Client, error) {
	if c.ClientID == "" || c.Secret == "" {
		return nil, fmt.Errorf("%w: client id and secret are both needed", ErrConfig)
	}
	base, err := AdminBase(c.Issuer)
	if err != nil {
		return nil, err
	}
	u, _ := url.Parse(c.Issuer)
	if u.Scheme != "https" {
		ip := net.ParseIP(u.Hostname())
		if u.Scheme != "http" || ip == nil || !ip.IsLoopback() {
			return nil, fmt.Errorf("%w: issuer must be https", ErrConfig)
		}
	}
	h := c.HTTP
	if h == nil {
		h = &http.Client{
			Timeout: requestTimeout,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return errors.New("redirect refused")
			},
		}
	}
	now := c.Now
	if now == nil {
		now = time.Now
	}
	return &Client{
		tokenURL:  strings.TrimRight(c.Issuer, "/") + "/protocol/openid-connect/token",
		adminBase: base, id: c.ClientID, secret: c.Secret, http: h, now: now,
	}, nil
}

// accessToken returns the cached token, or waits for the one token request under way (started
// when none is) up to the caller's own deadline. The request itself runs detached from any one
// caller, bounded by requestTimeout, so a caller that gives up cancels no one else's wait.
func (c *Client) accessToken(ctx context.Context) (string, error) {
	f, tok := c.tokenOrFetch(ctx)
	if f == nil {
		return tok, nil
	}
	select {
	case <-f.done:
		return f.tok, f.err
	case <-ctx.Done():
		return "", fmt.Errorf("realm token: %w", ctx.Err())
	}
}

// tokenOrFetch is the cached token while it lives, else the token request under way, started
// here when there is none.
func (c *Client) tokenOrFetch(ctx context.Context) (*tokenFetch, string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.tok != "" && c.now().Before(c.expires) {
		return nil, c.tok
	}
	if c.fetch == nil {
		c.fetch = &tokenFetch{done: make(chan struct{})}
		go c.runFetch(context.WithoutCancel(ctx), c.fetch)
	}
	return c.fetch, ""
}

// runFetch makes the token request for f, keeps a token it got and wakes f's waiters.
func (c *Client) runFetch(ctx context.Context, f *tokenFetch) {
	ctx, cancel := context.WithTimeout(ctx, requestTimeout)
	defer cancel()
	tok, life, err := c.requestToken(ctx)
	c.mu.Lock()
	if err == nil {
		c.tok, c.expires = tok, c.now().Add(max(life-tokenMargin, 0))
	}
	c.fetch = nil
	c.mu.Unlock()
	f.tok, f.err = tok, err
	close(f.done)
}

// requestToken asks the token endpoint for a token by the client credentials grant, and its life.
func (c *Client) requestToken(ctx context.Context) (string, time.Duration, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.tokenURL,
		strings.NewReader(url.Values{"grant_type": {"client_credentials"}}.Encode()))
	if err != nil {
		return "", 0, errors.New("realm token: bad request")
	}
	req.SetBasicAuth(url.QueryEscape(c.id), url.QueryEscape(c.secret))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Accept", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return "", 0, fmt.Errorf("realm token: %w", scrub(err))
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", 0, fmt.Errorf("realm token: status %d", resp.StatusCode)
	}
	var out struct {
		AccessToken string `json:"access_token"`
		ExpiresIn   int    `json:"expires_in"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, maxBody)).Decode(&out); err != nil || out.AccessToken == "" {
		return "", 0, errors.New("realm token: unreadable answer")
	}
	return out.AccessToken, time.Duration(out.ExpiresIn) * time.Second, nil
}

// scrub keeps a transport error's text, which never holds a header.
func scrub(err error) error {
	var ue *url.Error
	if errors.As(err, &ue) {
		return ue.Err
	}
	return err
}

// status asks GET <admin base>/users/<sub> and returns the status code.
func (c *Client) status(ctx context.Context, sub string) (int, error) {
	code, _, err := c.get(ctx, adminRead{path: "/users/" + url.PathEscape(sub), what: "realm user"})
	return code, err
}

// adminRead is one GET of the admin API: the path below the admin base, and what names the read
// in an error.
type adminRead struct {
	path string
	what string
}

// get asks GET <admin base><path> with the service account's token and returns the status code and
// the body (at most maxBody). An error never holds a header.
func (c *Client) get(ctx context.Context, r adminRead) (int, []byte, error) {
	path, what := r.path, r.what
	tok, err := c.accessToken(ctx)
	if err != nil {
		return 0, nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, requestTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.adminBase+path, nil)
	if err != nil {
		return 0, nil, errors.New(what + ": bad request")
	}
	req.Header.Set("Authorization", "Bearer "+tok)
	req.Header.Set("Accept", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return 0, nil, fmt.Errorf("%s: %w", what, scrub(err))
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxBody))
	if err != nil {
		return 0, nil, fmt.Errorf("%s: %w", what, scrub(err))
	}
	return resp.StatusCode, body, nil
}

// Exists reports whether the realm has the user: 200 yes (a disabled user
// too), 404 no, anything else an error.
func (c *Client) Exists(ctx context.Context, sub string) (bool, error) {
	if !directory.ValidKey(sub) {
		return false, fmt.Errorf("realm user: not a valid sub")
	}
	code, err := c.status(ctx, sub)
	if err != nil {
		return false, err
	}
	switch code {
	case http.StatusOK:
		return true, nil
	case http.StatusNotFound:
		return false, nil
	}
	return false, fmt.Errorf("realm user: status %d", code)
}

// Self proves the read right: the service account's own user must be
// readable.
func (c *Client) Self(ctx context.Context) error {
	tok, err := c.accessToken(ctx)
	if err != nil {
		return err
	}
	// The token came straight from the token endpoint over TLS, so its sub is
	// read without verifying it: it only names the user to read back.
	var claims jwt.RegisteredClaims
	if _, _, err := jwt.NewParser().ParseUnverified(tok, &claims); err != nil || claims.Subject == "" {
		return errors.New("realm self: the token has no sub")
	}
	exists, err := c.Exists(ctx, claims.Subject)
	if err != nil {
		return err
	}
	if !exists {
		return errors.New("realm self: the service account's user is not found")
	}
	return nil
}
