package directory

import (
	"context"
	"errors"
	"log/slog"
)

// ErrNoSub: after the import membership needs the identity's `sub`.
var ErrNoSub = errors.New("directory: membership needs the identity's sub")

// Channels is callout.Channels over the directory (ADR-016 point 2): the
// directory answers by `sub` (ADR-032 point 3; Mattermost no longer answers
// for anyone). The import's mark is read on each call only as the guard
// against a lost bucket (Store.Imported: ErrImportMissing when the operator
// said the directory is imported and it holds no mark).
type Channels struct {
	Store *Store
}

// Memberships is the lookup by username alone, which the directory cannot
// answer: it needs the `sub` and refuses.
func (c Channels) Memberships(ctx context.Context, username string, channels []string) (map[string]bool, error) {
	return c.MembershipsFor(ctx, username, "", channels)
}

// MembershipsFor answers for the identity by `sub`. An error is an unknown
// answer, never a "no".
func (c Channels) MembershipsFor(ctx context.Context, username, sub string, channels []string) (map[string]bool, error) {
	if _, err := c.Store.Imported(ctx); err != nil {
		return nil, err
	}
	if sub == "" {
		return nil, ErrNoSub
	}
	return c.Store.Memberships(ctx, sub, channels)
}

// MembershipsOf answers for who as the token presents them, its group claim included (ADR-043
// point 5, RT-6.61). An error is an unknown answer, never a "no".
func (c Channels) MembershipsOf(ctx context.Context, who Who, channels []string) (map[string]bool, error) {
	if _, err := c.Store.Imported(ctx); err != nil {
		return nil, err
	}
	if who.Sub == "" {
		return nil, ErrNoSub
	}
	return c.Store.MembershipsOf(ctx, who, channels)
}

// ClosedHomes are the halted or retired channels among those asked that the
// identity would read (RT-6.50 step 8).
func (c Channels) ClosedHomes(ctx context.Context, sub string, channels []string) ([]ClosedHome, error) {
	if _, err := c.Store.Imported(ctx); err != nil {
		return nil, err
	}
	if sub == "" {
		return nil, ErrNoSub
	}
	return c.Store.ClosedHomes(ctx, sub, channels)
}

// HomeFacts is what the directory says of a home, as the agent's attestation states it (RT-6.41).
type HomeFacts struct {
	// Owner is the anchor of the home's owner, "" when it has none or its owner has no identity
	// (ADR-030 part C).
	Owner string
	// Public says whether every identity of the tenant may read the home (ADR-016 decision 4), nil
	// when the home was not read: a host counts that as public (#1495).
	Public *bool
}

// Home is the home's facts, the zero value for an unknown home. They come from one read of the
// channel; when the owner cannot be read, Public is returned beside the error.
func (c Channels) Home(ctx context.Context, home string) (HomeFacts, error) {
	if _, err := c.Store.Imported(ctx); err != nil {
		return HomeFacts{}, err
	}
	ch, _, ok, err := c.Store.Channel(ctx, home)
	if err != nil || !ok {
		return HomeFacts{}, err
	}
	facts := HomeFacts{Public: &ch.Public}
	if ch.Owner == "" {
		return facts, nil
	}
	id, _, found, err := c.Store.Identity(ctx, ch.Owner)
	if err != nil || !found {
		return facts, err
	}
	facts.Owner = id.Anchor
	return facts, nil
}

// ListChannels is the directory's channels, for the bridge's credential
// (#318).
func (c Channels) ListChannels(ctx context.Context) ([]Channel, error) {
	if _, err := c.Store.Imported(ctx); err != nil {
		return nil, err
	}
	return c.Store.ListChannels(ctx)
}

// ChatIDs is the chat's own ids of the channels (RT-6.39 step 6), from the
// directory.
func (c Channels) ChatIDs(ctx context.Context, product string, names []string) (map[string]string, error) {
	if _, err := c.Store.Imported(ctx); err != nil {
		return nil, err
	}
	return c.Store.ChatIDs(ctx, product, names)
}

// Anchors gives the callout each identity's anchor (decisions 7 and 9).
type Anchors struct {
	Store *Store
	// Log gets the notice of a moved chat account name; nil is slog.Default().
	Log *slog.Logger
}

// Anchor records the login of `sub` as `display` and returns its anchor:
// for an identity the directory knows, the one it holds; for a new one,
// today's name `display` when it is free, before and after the import, else
// its `sub` (RT-6.39 step 2, #86). The host computes the agent's name and its
// presence token from `preferred_username`, so an anchor equal to it is what
// lets a new identity's home start over NATS. A name as anchor grants
// nothing: membership, the account index and the import's claims go by `sub`.
// The import's mark is still read, so a lost bucket refuses the login.
func (a Anchors) Anchor(ctx context.Context, sub, display string) (string, error) {
	if _, err := a.Store.Imported(ctx); err != nil {
		return "", err
	}
	id, err := a.Store.Login(ctx, sub, display, display)
	if err != nil {
		return "", err
	}
	if err := a.Store.redeem(ctx, sub, display); err != nil {
		return "", err
	}
	return id.Anchor, nil
}

// Known is the anchor the directory holds for `sub`, false for an identity it
// does not know yet. It writes nothing: the callout's emergency brake reads it
// before a login writes anything (#336, RT-6.39 step 4).
func (a Anchors) Known(ctx context.Context, sub string) (string, bool, error) {
	return Persons{Store: a.Store}.Anchor(ctx, sub)
}

// NameHeld says whether the account index holds the chat name for an
// identity (callout.NameHolder).
func (a Anchors) NameHeld(ctx context.Context, name string) (bool, error) {
	_, _, _, ok, err := a.Store.Account(ctx, "mattermost", name)
	if errors.Is(err, ErrBadKey) { // not a name the index can hold: nobody holds it
		return false, nil
	}
	return ok, err
}

// ResolveName reads who holds the chat name in the account index and why
// none does (callout.NameResolver): it writes nothing.
func (a Anchors) ResolveName(ctx context.Context, product, name string) (string, NameState, error) {
	return a.Store.ResolveName(ctx, product, name)
}

// Account keeps the account index (a person's chat name beside their `sub`)
// current from a verified login, by the token's `preferred_username`: the
// caller (the callout) calls it at every login that names one. A name now
// carried by another `sub` is ErrNameHeld and refuses the login until an
// administrator confirms the move (PutAccount): Keycloak lets a username be
// freed and given again, and trust lists name people by it. Any other error
// fails the login too: a stale index could hand trust meant for the new
// holder of a name to the old one.
func (a Anchors) Account(ctx context.Context, sub, name string) error {
	if _, err := a.Store.Imported(ctx); err != nil {
		return err
	}
	m, err := a.Store.ClaimFreeAccount(ctx, sub, "mattermost", name)
	log := a.Log
	if log == nil {
		log = slog.Default()
	}
	if m.Released != "" {
		log.Warn("directory: an unfinished move of a chat account name finished", "product", "mattermost",
			"name", name, "released", Short(m.Released))
	}
	if errors.Is(err, ErrNameHeld) {
		log.Warn("directory: a login names a chat account name another identity holds; refused until an administrator confirms",
			"product", "mattermost", "name", name, "sub", Short(sub))
	}
	return err
}

// Short keeps the first 8 characters of a `sub` for a log line.
func Short(sub string) string {
	if len(sub) <= 8 {
		return sub
	}
	return sub[:8] + "…"
}

// PersonKeys is the person's key list (callout.KeyLister): read without writing.
func (a Anchors) PersonKeys(ctx context.Context, sub string) (PersonKeys, uint64, bool, error) {
	return a.Store.PersonKeys(ctx, sub)
}

// KeyListKept says whether a key list is kept for the identity (callout.KeyLister); a doubt is an error.
func (a Anchors) KeyListKept(ctx context.Context, sub, anchor string) (bool, error) {
	return a.Store.KeyListKept(ctx, sub, anchor)
}

// PersonKeyOwners are the `sub`s that hold a key list (callout.KeyLister).
func (a Anchors) PersonKeyOwners(ctx context.Context) ([]string, error) {
	return a.Store.PersonKeyOwners(ctx)
}
