// Package mattermost is the bridge's Mattermost adapter for its admin work:
// bots, teams and channels over the REST API v4 with the admin token.
package mattermost

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/netloc"
	"github.com/dembaca/choirbus/services/bridge/internal/registrar/core"
)

// Config is the adapter's part of the registrar configuration.
type Config struct {
	URL              string // where the registrar reaches Mattermost: https; http only to a loopback host or with AllowHTTP
	AllowHTTP        bool   // http to any host, the admin token in clear text (the bridge's CB_BRIDGE_MM_ALLOW_HTTP); default false
	Token            string // admin personal access token
	Team             string // team bots join; channels are names in it
	HideBotDM        bool   // hide the admin↔bot welcome DM
	TokenDescription string // description of the bot access tokens it mints
}

// Adapter does the admin work on Mattermost.
type Adapter struct {
	Cfg    Config
	Client *http.Client
	Log    *slog.Logger
}

// New returns an adapter for cfg, or an error when cfg.URL would carry the
// admin token in clear text (checkURL). Its client follows no redirect.
func New(cfg Config, log *slog.Logger) (*Adapter, error) {
	if err := cfg.checkURL(); err != nil {
		return nil, err
	}
	return &Adapter{Cfg: cfg, Log: log,
		Client: &http.Client{Timeout: 20 * time.Second, CheckRedirect: netloc.NoRedirect}}, nil
}

// checkURL refuses a URL the admin token must not go to: anything but
// https, or http to a loopback host, unless AllowHTTP — the rule the
// bridge's own client and WebSocket reader follow (#131, #135). The error
// names the URL redacted, never the token.
func (c Config) checkURL() error {
	u, err := url.Parse(c.URL)
	if err != nil {
		return errors.New("mattermost: the URL does not parse")
	}
	switch u.Scheme {
	case "https":
		return nil
	case "http":
		if c.AllowHTTP || netloc.Loopback(u.Hostname()) {
			return nil
		}
		return fmt.Errorf("mattermost: %s: http to a host that is not loopback would send the admin "+
			"token in clear text; use https, or allow http (CB_BRIDGE_MM_ALLOW_HTTP=true)", u.Scheme+"://"+u.Host)
	default:
		return fmt.Errorf("mattermost: %s: neither http nor https", u.Scheme+"://"+u.Host)
	}
}

// client is the adapter's HTTP client with redirects off, whatever client
// the caller set: a redirect would get the token again (#135). A 30x then
// comes back as the response, which do reports as an error.
func (m *Adapter) client() *http.Client {
	c := http.Client{Timeout: 20 * time.Second}
	if m.Client != nil {
		c = *m.Client
	}
	c.CheckRedirect = netloc.NoRedirect
	return &c
}

// User is the part of a Mattermost user the registrar reads.
type User struct {
	ID       string `json:"id"`
	Username string `json:"username"`
	IsBot    bool   `json:"is_bot"`
	DeleteAt int64  `json:"delete_at"`
	Roles    string `json:"roles"`
}

// Bot is a Mattermost bot as POST /api/v4/bots returns it.
type Bot struct {
	UserID      string `json:"user_id"`
	Username    string `json:"username"`
	DisplayName string `json:"display_name"`
	Description string `json:"description"`
	OwnerID     string `json:"owner_id"`
	DeleteAt    int64  `json:"delete_at"` // not 0: the bot is disabled
}

// AccessToken is a user access token.
type AccessToken struct {
	Token       string `json:"token"`
	ID          string `json:"id"`
	Description string `json:"description"`
	IsActive    bool   `json:"is_active"`
}

// Preference is a Mattermost user preference.
type Preference struct {
	UserID   string `json:"user_id"`
	Category string `json:"category"`
	Name     string `json:"name"`
	Value    string `json:"value"`
}

func (u *User) human() bool {
	return u != nil && !u.IsBot && u.DeleteAt == 0
}

func (m *Adapter) user(ctx context.Context, path string) (*User, error) {
	var u User
	if err := m.do(ctx, http.MethodGet, path, nil, m.Cfg.Token, &u); err != nil {
		if isNotFound(err) {
			return nil, nil
		}
		return nil, err
	}
	return &u, nil
}

func asHuman(u *User) *core.Human {
	if !u.human() {
		return nil
	}
	return &core.Human{ID: u.ID, Handle: strings.ToLower(u.Username)}
}

// HumanByID finds an active human by user id.
func (m *Adapter) HumanByID(ctx context.Context, id string) (*core.Human, error) {
	u, err := m.user(ctx, "/api/v4/users/"+url.PathEscape(id))
	if err != nil {
		return nil, err
	}
	return asHuman(u), nil
}

type team struct {
	ID string `json:"id"`
}

type channel struct {
	ID   string `json:"id"`
	Type string `json:"type"` // O public, P private, D direct, G group message
}

func (m *Adapter) team(ctx context.Context) (team, error) {
	var t team
	err := m.do(ctx, http.MethodGet, "/api/v4/teams/name/"+url.PathEscape(m.Cfg.Team), nil, m.Cfg.Token, &t)
	if err != nil {
		return t, fmt.Errorf("team %q: %w", m.Cfg.Team, err)
	}
	return t, nil
}

// FindAgent finds an account by username.
func (m *Adapter) FindAgent(ctx context.Context, username string) (*core.Agent, error) {
	var u User
	err := m.do(ctx, http.MethodGet, "/api/v4/users/username/"+url.PathEscape(username), nil, m.Cfg.Token, &u)
	if mmNotFound(err, mmMissingUsername) {
		return nil, nil // Mattermost itself: no account of that name
	}
	if err != nil {
		return nil, err // any other answer, a bare 404 too, is no answer
	}
	return &core.Agent{ID: u.ID, Username: u.Username}, nil
}

// CreateAgent creates the bot; its owner is the admin token's user until
// BindOwner moves it.
func (m *Adapter) CreateAgent(ctx context.Context, username, display, profile string) (core.Agent, error) {
	body := map[string]any{"username": username, "display_name": display, "description": profile}
	var bot Bot
	if err := m.do(ctx, http.MethodPost, "/api/v4/bots", body, m.Cfg.Token, &bot); err != nil {
		return core.Agent{}, err
	}
	if m.Cfg.HideBotDM {
		// Cosmetic: never fail the bot's creation if this fails.
		m.HideBotDirectChannel(ctx, bot.UserID)
	}
	return core.Agent{ID: bot.UserID, Username: bot.Username}, nil
}

// BindOwner makes the human the bot's native owner (assign_bot). Mattermost
// then disables the bot when the owner is deactivated
// (DisableBotsWhenOwnerIsDeactivated).
func (m *Adapter) BindOwner(ctx context.Context, a core.Agent, owner core.Human) error {
	return m.do(ctx, http.MethodPost, "/api/v4/bots/"+url.PathEscape(a.ID)+"/assign/"+url.PathEscape(owner.ID), nil, m.Cfg.Token, nil)
}

// IssueCredential mints the bot's access token.
func (m *Adapter) IssueCredential(ctx context.Context, a core.Agent) (string, error) {
	return m.IssueCredentialAs(ctx, a, m.Cfg.TokenDescription)
}

// IssueCredentialAs mints a bot's access token under another description, so a
// second user of the bot (the bridge's DM reader, RT-6.67) holds a token of its
// own that RevokeIssued leaves, as RevokeIssuedAs leaves Cfg.TokenDescription's.
func (m *Adapter) IssueCredentialAs(ctx context.Context, a core.Agent, description string) (string, error) {
	var tok AccessToken
	err := m.do(ctx, http.MethodPost, "/api/v4/users/"+url.PathEscape(a.ID)+"/tokens",
		map[string]string{"description": description}, m.Cfg.Token, &tok)
	if err != nil {
		return "", err
	}
	if tok.Token == "" {
		return "", errors.New("empty token")
	}
	return tok.Token, nil
}

// ErrTeamFull: Mattermost refused a bot a place in the team because its active members are
// at its MaxUsersPerTeam (the API's `max_accounts`). A disabled account frees its place
// (the sweep's disabled bots), a deactivated one does not count (#505).
var ErrTeamFull = errors.New("the Mattermost team is full: its active members are at MaxUsersPerTeam, " +
	"so no new agent bot can join; a place frees when a bot's agent has been quiet for CB_BRIDGE_MM_BOT_KEEP " +
	"(the sweep disables its bot), or the operator raises MaxUsersPerTeam")

// teamFull says whether err is Mattermost's refusal of a team member for want of a place.
func teamFull(err error) bool {
	var he *httpError
	return errors.As(err, &he) && strings.Contains(he.body, "max_accounts")
}

// TeamUsage is the team's active members and Mattermost's MaxUsersPerTeam (0: none read):
// the places the bridge's bots take (#505). The limit is the server configuration's
// (TeamSettings), which the admin account reads: the client configuration does not carry it.
func (m *Adapter) TeamUsage(ctx context.Context) (active, limit int, err error) {
	t, err := m.team(ctx)
	if err != nil {
		return 0, 0, err
	}
	var stats struct {
		Active int `json:"active_member_count"`
	}
	if err := m.do(ctx, http.MethodGet, "/api/v4/teams/"+t.ID+"/stats", nil, m.Cfg.Token, &stats); err != nil {
		return 0, 0, fmt.Errorf("team stats: %w", err)
	}
	var conf struct {
		TeamSettings struct {
			MaxUsersPerTeam int `json:"MaxUsersPerTeam"`
		} `json:"TeamSettings"`
	}
	if err := m.do(ctx, http.MethodGet, "/api/v4/config", nil, m.Cfg.Token, &conf); err != nil {
		return stats.Active, 0, fmt.Errorf("server config: %w", err)
	}
	return stats.Active, conf.TeamSettings.MaxUsersPerTeam, nil
}

// fullError is ErrTeamFull with the numbers when they can be read, never a failure of its own.
func (m *Adapter) fullError(ctx context.Context) error {
	if active, limit, err := m.TeamUsage(ctx); err == nil && limit > 0 {
		return fmt.Errorf("%w (%d of %d active members)", ErrTeamFull, active, limit)
	}
	return ErrTeamFull
}

// JoinChannel adds the bot to the channel named and says whether that channel is
// private: a read's join is logged with it (#434). A channel the team does not
// have is an error and adds nothing.
func (m *Adapter) JoinChannel(ctx context.Context, a core.Agent, name string) (bool, error) {
	t, err := m.team(ctx)
	if err != nil {
		return false, err
	}
	// The team first: a fresh bot is in no team, and Mattermost refuses a channel
	// add for a user outside the team. Already a member is no error, but a real
	// failure is logged, so a refused join has its cause in the log (#434).
	if err := m.do(ctx, http.MethodPost, "/api/v4/teams/"+t.ID+"/members", map[string]string{
		"team_id": t.ID,
		"user_id": a.ID,
	}, m.Cfg.Token, nil); err != nil {
		if teamFull(err) { // no use trying the channel: it names the cause, not a 404 for a missing member
			return false, m.fullError(ctx)
		}
		if m.Log != nil {
			m.Log.Warn("mattermost: the bot is not added to the team before the channel join",
				"bot", a.Username, "error", err)
		}
	}
	var ch channel
	if err := m.do(ctx, http.MethodGet, "/api/v4/teams/"+t.ID+"/channels/name/"+url.PathEscape(name), nil, m.Cfg.Token, &ch); err != nil {
		return false, fmt.Errorf("channel %q: %w", name, err)
	}
	if err := m.do(ctx, http.MethodPost, "/api/v4/channels/"+ch.ID+"/members", map[string]string{"user_id": a.ID}, m.Cfg.Token, nil); err != nil {
		return false, fmt.Errorf("join %q: %w", name, err)
	}
	return ch.Type == "P", nil
}

// MemberOf says whether the bot is a member of the channel named: a read checks
// it before it reads, and joins the bot there when it is gone and was never
// joined (RT-6.44, #434). A channel the team does not have is no membership.
func (m *Adapter) MemberOf(ctx context.Context, a core.Agent, name string) (bool, error) {
	t, err := m.team(ctx)
	if err != nil {
		return false, err
	}
	var ch channel
	if err := m.do(ctx, http.MethodGet, "/api/v4/teams/"+t.ID+"/channels/name/"+url.PathEscape(name), nil, m.Cfg.Token, &ch); err != nil {
		if isNotFound(err) {
			return false, nil
		}
		return false, err
	}
	err = m.do(ctx, http.MethodGet, "/api/v4/channels/"+ch.ID+"/members/"+url.PathEscape(a.ID), nil, m.Cfg.Token, nil)
	if err == nil {
		return true, nil
	}
	if isNotFound(err) {
		return false, nil
	}
	return false, err
}

// Account reads the account a token belongs to, with its roles: the
// bridge's start checks of its admin and posting bots (RT-6.44).
func (m *Adapter) Account(ctx context.Context, token string) (User, error) {
	var u User
	err := m.do(ctx, http.MethodGet, "/api/v4/users/me", nil, token, &u)
	return u, err
}

// BotOf reads the bot account with user id id; nil when there is none
// (a person's account, or a disabled bot).
func (m *Adapter) BotOf(ctx context.Context, id string) (*Bot, error) {
	var b Bot
	if err := m.do(ctx, http.MethodGet, "/api/v4/bots/"+url.PathEscape(id), nil, m.Cfg.Token, &b); err != nil {
		if isNotFound(err) {
			return nil, nil
		}
		return nil, err
	}
	return &b, nil
}

// BotOfAny reads the bot account with user id id, disabled or not (its
// DeleteAt says which); nil when there is none (a person's account).
func (m *Adapter) BotOfAny(ctx context.Context, id string) (*Bot, error) {
	var b Bot
	if err := m.do(ctx, http.MethodGet, "/api/v4/bots/"+url.PathEscape(id)+"?include_deleted=true", nil, m.Cfg.Token, &b); err != nil {
		if isNotFound(err) {
			return nil, nil
		}
		return nil, err
	}
	return &b, nil
}

// botPage is how many bots ListBots reads per page; maxBotPages bounds the
// pages, as maxTokenPages does the tokens'.
const (
	botPage     = 200
	maxBotPages = 100
)

// ListBots reads every enabled bot of the server, page by page (the
// bridge's sweep, RT-6.44 step 8).
func (m *Adapter) ListBots(ctx context.Context) ([]Bot, error) {
	var bots []Bot
	for page := 0; ; page++ {
		if page == maxBotPages {
			return nil, fmt.Errorf("more than %d bots", maxBotPages*botPage)
		}
		var batch []Bot
		path := fmt.Sprintf("/api/v4/bots?page=%d&per_page=%d", page, botPage)
		if err := m.do(ctx, http.MethodGet, path, nil, m.Cfg.Token, &batch); err != nil {
			return nil, err
		}
		bots = append(bots, batch...)
		if len(batch) < botPage {
			return bots, nil
		}
	}
}

// DisableBot disables the bot with user id id; Mattermost deactivates its
// account with it.
func (m *Adapter) DisableBot(ctx context.Context, id string) error {
	return m.do(ctx, http.MethodPost, "/api/v4/bots/"+url.PathEscape(id)+"/disable", nil, m.Cfg.Token, nil)
}

// UpdateBotDescription sets the bot's description (PUT /api/v4/bots/<id>,
// a patch): the sweep marks a bot it disables with it (RT-6.44 step 8).
func (m *Adapter) UpdateBotDescription(ctx context.Context, id, description string) error {
	return m.do(ctx, http.MethodPut, "/api/v4/bots/"+url.PathEscape(id), map[string]string{"description": description}, m.Cfg.Token, nil)
}

// UpdateBotDisplayName sets the bot's display name (PUT /api/v4/bots/<id>, a
// patch; the username stays, #413): a bot made with its NATS name shown gets
// the readable name its record states (#1286).
func (m *Adapter) UpdateBotDisplayName(ctx context.Context, id, display string) error {
	return m.do(ctx, http.MethodPut, "/api/v4/bots/"+url.PathEscape(id), map[string]string{"display_name": display}, m.Cfg.Token, nil)
}

// EnableBot enables the disabled bot with user id id again.
func (m *Adapter) EnableBot(ctx context.Context, id string) error {
	return m.do(ctx, http.MethodPost, "/api/v4/bots/"+url.PathEscape(id)+"/enable", nil, m.Cfg.Token, nil)
}

// tokenPage is how many tokens RevokeIssued reads per page; maxTokenPages
// bounds the pages, so a server that never ends its list cannot loop it.
const (
	tokenPage     = 200
	maxTokenPages = 100
)

// RevokeIssued revokes the agent's active tokens this adapter minted (their
// description is Cfg.TokenDescription); other tokens stay. It reads every
// page first and revokes then, so no revocation shifts a page under it.
func (m *Adapter) RevokeIssued(ctx context.Context, a core.Agent) error {
	return m.revoke(ctx, a, false, m.Cfg.TokenDescription)
}

// RevokeIssuedAs revokes the agent's active tokens of this description only.
func (m *Adapter) RevokeIssuedAs(ctx context.Context, a core.Agent, description string) error {
	return m.revoke(ctx, a, false, description)
}

// RevokeAll revokes every active token of the agent, whoever minted it (the
// bridge's sweep, RT-6.44 step 8), reading every page first as RevokeIssued
// does.
func (m *Adapter) RevokeAll(ctx context.Context, a core.Agent) error {
	return m.revoke(ctx, a, true, "")
}

// Issued says whether the agent holds a token this adapter minted (its
// description is Cfg.TokenDescription), active or not, reading every page.
func (m *Adapter) Issued(ctx context.Context, a core.Agent) (bool, error) {
	tokens, err := m.tokens(ctx, a)
	if err != nil {
		return false, err
	}
	for _, t := range tokens {
		if t.Description == m.Cfg.TokenDescription {
			return true, nil
		}
	}
	return false, nil
}

// tokens is every page of the agent's token list.
func (m *Adapter) tokens(ctx context.Context, a core.Agent) ([]AccessToken, error) {
	var tokens []AccessToken
	for page := 0; ; page++ {
		if page == maxTokenPages {
			return nil, fmt.Errorf("more than %d tokens", maxTokenPages*tokenPage)
		}
		var batch []AccessToken
		path := fmt.Sprintf("/api/v4/users/%s/tokens?page=%d&per_page=%d", url.PathEscape(a.ID), page, tokenPage)
		if err := m.do(ctx, http.MethodGet, path, nil, m.Cfg.Token, &batch); err != nil {
			return nil, err
		}
		tokens = append(tokens, batch...)
		if len(batch) < tokenPage {
			return tokens, nil
		}
	}
}

func (m *Adapter) revoke(ctx context.Context, a core.Agent, all bool, description string) error {
	tokens, err := m.tokens(ctx, a)
	if isNotFound(err) && m.userGone(ctx, a.ID) {
		// a 404 on the list may also be an id that is wrong: done only once the
		// account itself answers 404, gone and its tokens with it
		return nil
	}
	if err != nil {
		return err
	}
	var errs []error
	for _, t := range tokens {
		if t.IsActive && (all || t.Description == description) {
			err := m.do(ctx, http.MethodPost, "/api/v4/users/tokens/revoke", map[string]string{"token_id": t.ID}, m.Cfg.Token, nil)
			if !mmNotFound(err, mmMissingToken) { // a token Mattermost says is gone is revoked
				errs = append(errs, err)
			}
		}
	}
	return errors.Join(errs...)
}

// RemoveReaction removes user userID's reaction emoji from a post with the
// admin token (a system admin may remove another's reaction); one that is
// gone already, or whose post is, is no error.
func (m *Adapter) RemoveReaction(ctx context.Context, userID, postID, emoji string) error {
	err := m.do(ctx, http.MethodDelete, "/api/v4/users/"+url.PathEscape(userID)+"/posts/"+
		url.PathEscape(postID)+"/reactions/"+url.PathEscape(emoji), nil, m.Cfg.Token, nil)
	if isNotFound(err) {
		return nil
	}
	return err
}

// HideBotDirectChannel hides the admin↔bot DM from the registrar account's sidebar.
//
// Mattermost CreateBot synchronously opens a DM with the creating user and posts the
// "add me to teams/channels" welcome message before returning the bot. That path also
// sets direct_channel_show=true for the creator. Setting the preference here (after
// createBot returns) therefore runs after that write — no delay is required. If a
// future Mattermost version posts the welcome async and the sidebar entry reappears,
// re-set the preference after the DM channel exists or after a short settle delay.
//
// The preference alone is not enough: the webapp (mattermost-redux channel_categories,
// makeFilterManuallyClosedDMs and makeFilterAutoclosedDMs) always shows an UNREAD DM and
// honours direct_channel_show only for read ones. So the DM is also marked read.
func (m *Adapter) HideBotDirectChannel(ctx context.Context, botUserID string) {
	var me User
	if err := m.do(ctx, http.MethodGet, "/api/v4/users/me", nil, m.Cfg.Token, &me); err != nil || me.ID == "" {
		m.Log.Warn("hide bot dm: get me", "err", err, "bot_user_id", botUserID)
		return
	}
	prefs := []Preference{{UserID: me.ID, Category: "direct_channel_show", Name: botUserID, Value: "false"}}
	if err := m.do(ctx, http.MethodPut, "/api/v4/users/me/preferences", prefs, m.Cfg.Token, nil); err != nil {
		m.Log.Warn("hide bot dm", "err", err, "bot_user_id", botUserID, "admin_user_id", me.ID)
	}
	var dm channel
	if err := m.do(ctx, http.MethodPost, "/api/v4/channels/direct", []string{me.ID, botUserID}, m.Cfg.Token, &dm); err != nil || dm.ID == "" {
		m.Log.Warn("hide bot dm: open dm", "err", err, "bot_user_id", botUserID, "admin_user_id", me.ID)
		return
	}
	if err := m.do(ctx, http.MethodPost, "/api/v4/channels/members/me/view", map[string]string{"channel_id": dm.ID}, m.Cfg.Token, nil); err != nil {
		m.Log.Warn("hide bot dm: mark read", "err", err, "bot_user_id", botUserID, "channel_id", dm.ID)
	}
}

type httpError struct {
	status int
	body   string
}

func (e *httpError) Error() string { return fmt.Sprintf("mm api %d: %s", e.status, e.body) }

// userGone says whether Mattermost itself answers that the account is gone: a
// 404 carrying its own error id, not any 404 (a proxy's, say).
func (m *Adapter) userGone(ctx context.Context, id string) bool {
	return mmNotFound(m.do(ctx, http.MethodGet, "/api/v4/users/"+url.PathEscape(id), nil, m.Cfg.Token, nil), mmMissingAccount)
}

// Mattermost's own error ids for the two 404s the revokes count as done, as its
// source has them (mattermost/mattermost at 9af3ac39243b):
//   - GET /api/v4/users/{id} of an account gone: server/channels/app/user.go:601
//     (GetUser) with MissingAccountError, server/channels/app/constants.go:7;
//   - GET /api/v4/users/username/{name} of no such account:
//     server/channels/app/user.go (GetUserByUsername), its 404 branch;
//   - POST /api/v4/users/tokens/revoke of a token gone:
//     server/channels/app/session.go:1013 (GetUserAccessToken, which
//     revokeUserAccessToken in server/channels/api4/user.go calls first).
const (
	mmMissingAccount  = "app.user.missing_account.const"
	mmMissingToken    = "app.user_access_token.get_by_user.app_error"
	mmMissingUsername = "app.user.get_by_username.app_error"
)

// mmNotFound says whether err is a 404 whose body is Mattermost's error id.
func mmNotFound(err error, id string) bool {
	var he *httpError
	if !errors.As(err, &he) || he.status != http.StatusNotFound {
		return false
	}
	var body struct {
		ID string `json:"id"`
	}
	return json.Unmarshal([]byte(he.body), &body) == nil && body.ID == id
}

func isNotFound(err error) bool {
	var he *httpError
	return errors.As(err, &he) && he.status == http.StatusNotFound
}

func (m *Adapter) do(ctx context.Context, method, path string, body any, token string, out any) error {
	if err := m.Cfg.checkURL(); err != nil {
		return err
	}
	var rdr io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return err
		}
		rdr = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, m.Cfg.URL+path, rdr)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	res, err := m.client().Do(req)
	if err != nil {
		return err
	}
	defer func() { _ = res.Body.Close() }()
	data, _ := io.ReadAll(io.LimitReader(res.Body, 4<<20))
	if res.StatusCode >= 300 {
		return &httpError{status: res.StatusCode, body: string(data)}
	}
	if out == nil || len(data) == 0 || string(data) == "null" {
		return nil
	}
	return json.Unmarshal(data, out)
}

// HomeChannel is the team's channel of that name (public or private, an
// archived one too: its name stays taken); found false when there is none.
func (m *Adapter) HomeChannel(ctx context.Context, name string) (homes.ChannelFacts, bool, error) {
	t, err := m.team(ctx)
	if err != nil {
		return homes.ChannelFacts{}, false, err
	}
	var ch struct {
		ID       string `json:"id"`
		Purpose  string `json:"purpose"`
		DeleteAt int64  `json:"delete_at"`
	}
	err = m.do(ctx, http.MethodGet, "/api/v4/teams/"+t.ID+"/channels/name/"+url.PathEscape(name)+
		"?include_deleted=true", nil, m.Cfg.Token, &ch)
	if isNotFound(err) {
		return homes.ChannelFacts{}, false, nil
	}
	if err != nil {
		return homes.ChannelFacts{}, false, err
	}
	return homes.ChannelFacts{ID: ch.ID, Purpose: ch.Purpose, DeleteAt: ch.DeleteAt}, true, nil
}

// ChannelOpen says whether the channel with this id is open to the team: anything but a private
// channel (type P) counts as open, an unknown type too, so a surprise fails closed (ADR-016 decision
// 4). Read with the admin token, which reads a private channel the bridge bot is not in yet (#1179).
func (m *Adapter) ChannelOpen(ctx context.Context, id string) (bool, error) {
	var ch struct {
		ID   string `json:"id"`
		Type string `json:"type"`
	}
	if err := m.do(ctx, http.MethodGet, "/api/v4/channels/"+url.PathEscape(id), nil, m.Cfg.Token, &ch); err != nil {
		return false, fmt.Errorf("channel %s: %w", id, err)
	}
	if ch.ID == "" {
		return false, fmt.Errorf("no channel %s", id)
	}
	return ch.Type != "P", nil
}

// CreatePrivateChannel makes a private channel in the team for a new home
// (#318, ADR-023 point 4) and answers its id; its purpose names the bridge's
// intent, so the bridge knows it again.
func (m *Adapter) CreatePrivateChannel(ctx context.Context, name, display, purpose string) (string, error) {
	t, err := m.team(ctx)
	if err != nil {
		return "", err
	}
	var ch channel
	if err := m.do(ctx, http.MethodPost, "/api/v4/channels", map[string]string{
		"team_id": t.ID, "name": name, "display_name": display, "type": "P", "purpose": purpose,
	}, m.Cfg.Token, &ch); err != nil {
		return "", fmt.Errorf("create channel %q: %w", name, err)
	}
	return ch.ID, nil
}

// Person reads an account for the home's people (#318): how it logs in (only
// a system admin sees it), whether it is deactivated or a bot, and whether
// it is in the team.
func (m *Adapter) Person(ctx context.Context, userID string) (homes.PersonFacts, error) {
	var u struct {
		AuthService string `json:"auth_service"`
		AuthData    string `json:"auth_data"`
		DeleteAt    int64  `json:"delete_at"`
		IsBot       bool   `json:"is_bot"`
	}
	if err := m.do(ctx, http.MethodGet, "/api/v4/users/"+url.PathEscape(userID), nil, m.Cfg.Token, &u); err != nil {
		return homes.PersonFacts{}, err
	}
	t, err := m.team(ctx)
	if err != nil {
		return homes.PersonFacts{}, err
	}
	var member struct {
		DeleteAt int64 `json:"delete_at"`
	}
	err = m.do(ctx, http.MethodGet, "/api/v4/teams/"+t.ID+"/members/"+url.PathEscape(userID), nil, m.Cfg.Token, &member)
	if err != nil && !isNotFound(err) {
		return homes.PersonFacts{}, err
	}
	return homes.PersonFacts{AuthService: u.AuthService, AuthData: u.AuthData, Deleted: u.DeleteAt != 0,
		Bot: u.IsBot, InTeam: err == nil && member.DeleteAt == 0}, nil
}

// channelMembersPage is how many members one page of a channel's user list holds: Mattermost's
// most per page.
const channelMembersPage = 200

// ChannelMembers are the active members of a home's channel, read with the admin token page by
// page (#1429, RT-6.61 step 7): the user list, since only it carries how each account logs in
// (auth data, which only a system admin sees) and whether it is a bot. The bridge bot's token
// reads the members of a channel it is in, without auth data, and is refused (403) for one it is
// not in. More than homes.MaxChannelMembers is an error, never a list read in part.
func (m *Adapter) ChannelMembers(ctx context.Context, channelID string) ([]homes.MemberFacts, error) {
	var out []homes.MemberFacts
	for page := 0; page*channelMembersPage < homes.MaxChannelMembers; page++ {
		q := url.Values{"in_channel": {channelID}, "active": {"true"},
			"page": {strconv.Itoa(page)}, "per_page": {strconv.Itoa(channelMembersPage)}}
		batch, err := m.channelMembersAt(ctx, q)
		if err != nil {
			return nil, fmt.Errorf("the members of channel %s: %w", channelID, err)
		}
		out = append(out, batch...)
		if len(batch) < channelMembersPage {
			return out, nil
		}
	}
	return nil, fmt.Errorf("channel %s has %d members or more", channelID, homes.MaxChannelMembers)
}

// channelMembersAt is one page of the user list the query names.
func (m *Adapter) channelMembersAt(ctx context.Context, q url.Values) ([]homes.MemberFacts, error) {
	var users []struct {
		ID          string `json:"id"`
		AuthService string `json:"auth_service"`
		AuthData    string `json:"auth_data"`
		IsBot       bool   `json:"is_bot"`
	}
	if err := m.do(ctx, http.MethodGet, "/api/v4/users?"+q.Encode(), nil, m.Cfg.Token, &users); err != nil {
		return nil, err
	}
	out := make([]homes.MemberFacts, 0, len(users))
	for _, u := range users {
		out = append(out, homes.MemberFacts{UserID: u.ID, AuthService: u.AuthService, AuthData: u.AuthData, Bot: u.IsBot})
	}
	return out, nil
}

// AddMember adds a user who is in the team to the channel; already a member
// is no error. It adds nobody to the team: a person outside it is not the
// bridge's to bring in.
func (m *Adapter) AddMember(ctx context.Context, channelID, userID string) error {
	if err := m.do(ctx, http.MethodPost, "/api/v4/channels/"+url.PathEscape(channelID)+"/members",
		map[string]string{"user_id": userID}, m.Cfg.Token, nil); err != nil {
		return fmt.Errorf("add %s to the channel: %w", userID, err)
	}
	return nil
}

// ArchiveChannel archives a retired home's channel (ADR-023 point 4): its
// posts stay readable, nothing new is posted.
func (m *Adapter) ArchiveChannel(ctx context.Context, channelID string) error {
	err := m.do(ctx, http.MethodDelete, "/api/v4/channels/"+url.PathEscape(channelID), nil, m.Cfg.Token, nil)
	if isNotFound(err) {
		return nil
	}
	return err
}
