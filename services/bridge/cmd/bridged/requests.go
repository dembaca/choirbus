package main

import (
	"context"
	"log/slog"
	"sync"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/agentbots"
	"github.com/dembaca/choirbus/services/bridge/internal/chatlinks"
	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/dmrelay"
	"github.com/dembaca/choirbus/services/bridge/internal/files"
	"github.com/dembaca/choirbus/services/bridge/internal/goal"
	"github.com/dembaca/choirbus/services/bridge/internal/history"
	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
	"github.com/dembaca/choirbus/services/bridge/internal/persondm"
	"github.com/dembaca/choirbus/services/bridge/internal/postlinks"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// requestDeps is what the request scaffold's wiring takes from run (moved out of run so a test
// can start it with the lab's settings, #346).
type requestDeps struct {
	cfg         config.Config
	log         *slog.Logger
	nc          *nats.Conn
	kv          *store.KV
	seen        *store.Seen // nil: no person's DM is read (RT-6.67)
	set         *homes.Set
	client      *mm.Client
	accounts    *inbound.Accounts
	attests     *presence.Attestations
	snapshot    *presence.Snapshot
	claims      *presence.Claims
	copies      *mirror.Copies
	bots        *agentbots.Bots // nil without the agents' own bots (how the lab runs the bridge)
	agentStatus *agentStatus
	wg          *sync.WaitGroup
}

// requestWiring is what run needs back: the scaffold (nil while CB_BRIDGE_REQ_PREFIX is off) and
// which pieces were wired.
type requestWiring struct {
	rq            *requests.Handler
	permissionDMs bool              // set once the permission handler is wired
	fileCopies    bool              // set once the file handler is wired
	threadByBusID bool              // set once the history reads a thread by its bus id (#1629)
	personDMs     bool              // set once a person's DM is read and the agent's reply answered (RT-6.67)
	personDM      *persondm.Handler // that reader, nil while it does not run
}

// signalPieces names in the bridge's signal the pieces this wiring runs: 10 and 14
// (RT-6.13) once the permission handler is wired, 8 with the file handler, 13 once
// the history resolves bus ids (#1629), 15 once a person's DM is read and the
// agent's reply answered (RT-6.67 step 11).
func (rw requestWiring) signalPieces(in *inbound.Bridge) {
	in.PermissionDMs, in.FileCopies, in.ThreadByBusID = rw.permissionDMs, rw.fileCopies, rw.threadByBusID
	in.PersonDMReplies = rw.personDMs
}

// wireRequests wires the request scaffold when cfg.ReqPrefix is set.
func wireRequests(ctx context.Context, d requestDeps) requestWiring {
	var out requestWiring
	if d.cfg.ReqPrefix == "" {
		return out
	}
	cfg, log, nc, kv, set, client := d.cfg, d.log, d.nc, d.kv, d.set, d.client
	accounts, attests, snapshot, claims := d.accounts, d.attests, d.snapshot, d.claims
	copies, bots, agentStatus, wg := d.copies, d.bots, d.agentStatus, d.wg
	// The request scaffold (ADR-014 phase 5): requests on <req>.<kind>.<agent>
	// get this phase's "not built" answer on deliver.<agent>.req.<request id>
	// until a piece is wired in; piece 5 answers the history read and piece 8
	// the files. A lost
	// message fails the request; the handler retries a refused subscription
	// once a minute and only reports why it is not answering, so an image
	// rolled out before the lab's NATS rights leaves requests unanswered and
	// never stops the bridge; /healthz names the failure.
	handlers := agentStatus.handlers()
	// Plan B piece 10 (RT-6.13): a tool permission prompt is DMed to the agent's
	// responsible human, with the agent's own bot when it has one, else the
	// bridge bot; the human's reply or reaction there goes back over NATS on
	// <bus>.hu.dm.<agent>.<anchor token>. A proof of the binding needs the admin
	// token (without it, no prompt is sent).
	// Whose request it is and whom it may reach come from the login service's
	// attestations of the agents (attests).
	perm := &permission.Handler{Log: log, Homes: set, Accounts: accounts,
		Bridge: client, Publisher: inbound.Confirmed{NC: nc}, BusPrefix: cfg.BusPrefix,
		PromptsPrefix: cfg.PromptsPrefix, Console: cfg.ConsoleURL, Presence: snapshot, Attest: attests}
	if cfg.AdminToken != "" {
		perm.Users = mm.New(cfg.MMURL, cfg.AdminToken)
	}
	wireSeen(perm, d.seen, log)
	if bots != nil {
		perm.Bots = permissionBots{bots}
	}
	handlers["permission"] = perm.Piece
	out.permissionDMs = true
	wg.Add(1)
	go func() {
		defer wg.Done()
		perm.Run(ctx)
	}()
	pdm := wirePersonDM(ctx, d, perm)
	fhDMs := pdm != nil
	if fhDMs {
		// the agent's reply to a person's DM (RT-6.67 step 11): the signal names piece 15
		handlers["persondm"] = pdm.Reply
		out.personDMs, out.personDM = true, pdm
	}
	hist := &history.Handler{Log: log, Team: cfg.MMTeam, Homes: set, Presence: snapshot,
		People: accounts}
	if bots != nil {
		hist.Bots = bots
	}
	if kv != nil {
		// a thread by its bus id, through the mirror's id map (#1629); never a nil
		// *store.KV in the interface
		hist.Copies, hist.PropsPrefix = kv, cfg.Prefix
		out.threadByBusID = true
	}
	handlers["history"] = hist.Piece
	// The console's chat links (#796): the bridge alone knows which Mattermost post is
	// the copy of which bus message, so it answers the ids the console's read shows with
	// the site's absolute links — but only for a home whose owner and members hold the
	// asking person (the anchor the credential fixed in the subject, checked against the
	// login service's list). Without a site address, the id map or the people list, there
	// is no piece: the request gets the scaffold's "not built" answer and the console
	// shows its posts without a link. No signal piece: hosts read the numbers, and this
	// serves the console alone.
	if cfg.MMSite != "" && kv != nil {
		links := &chatlinks.Handler{Log: log, Site: cfg.MMSite, Team: cfg.MMTeam,
			Copies: postlinks.StoreCopies{Store: kv}, People: homes.NATSLogin{NC: nc}, Homes: set}
		handlers["chatlinks"] = links.Piece
	}
	fh := &files.Handler{Log: log, Team: cfg.MMTeam, Presence: snapshot,
		People: accounts, Copies: copies, Positions: kv, Homes: set}
	if bots != nil {
		fh.Bots = bots
	}
	if fhDMs {
		fh.DMs, fh.DMBots = d.kv, bots
	}
	handlers["file"] = fh.Piece
	// The goal record (RT-6.46): the home's crown holder writes it, the
	// claims - read from the start while this writer is wired, whatever piece
	// 9's switches say (crownClaims) - decide whether
	// the sender is that holder, and only this write reaches the GOALS
	// stream.
	gw := goalWriter(set, cfg, claims, snapshot, attests, goal.NATS{NC: nc})
	handlers["goal"] = gw.Piece
	out.fileCopies = true
	// the history names files' ids by the same rule as the live event (RT-6.42 step 2, #528)
	hist.FileCopies = out.fileCopies
	// The DM relay (#460, RT-6.47): a session without a Mattermost bot DMs an
	// agent that reads no NATS DM lane through its OWN bridge-made bot, never
	// the bridge bot; the recipient bot's replies come back on
	// <bus>.relay.dm.<agent>.<user id>. Without the agents' own bots every
	// relay is refused.
	relay := &dmrelay.Handler{Log: log, BotMarker: agentbots.Marker, PropsPrefix: cfg.Prefix,
		Publisher: inbound.Confirmed{NC: nc}, BusPrefix: cfg.BusPrefix}
	if bots != nil {
		relay.Bots = relayBots{bots}
	}
	if cfg.AdminToken != "" {
		// a reply names its bot's owner only as checked against the owner
		// Mattermost keeps, which only the admin token reads (#461 review)
		relay.Owners = adminOwners{mm.New(cfg.MMURL, cfg.AdminToken)}
	}
	// ... and by the anchor the login service's account record binds that
	// owner's account to (#472): without it the bot stays foreign to a
	// bot-less session whose owners are compared by anchors.
	relay.Anchors = accounts
	if me, err := client.Me(ctx); err == nil {
		relay.BridgeBotID = me
	} else {
		log.Warn("bridge: the bridge bot's id was not read; the DM relay cannot refuse it as a recipient", "error", err)
	}
	handlers["dm"] = relay.Piece
	wg.Add(1)
	go func() {
		defer wg.Done()
		relay.Run(ctx)
	}()
	rq := &requests.Handler{Log: log, Prefix: cfg.ReqPrefix, Handlers: handlers, Lane: files.Lane()}
	out.rq = rq
	wg.Add(1)
	go func() {
		defer wg.Done()
		if err := rq.Run(ctx, nc); err != nil && ctx.Err() == nil {
			log.Error("bridge: the request scaffold stopped", "error", err)
		}
	}()
	return out
}

// wireSeen gives the prompts' handler the seen bucket, when there is one: never a nil
// *store.Seen in the Judged interface.
func wireSeen(perm *permission.Handler, seen *store.Seen, log *slog.Logger) {
	if seen == nil {
		return
	}
	// the line on a yes from an edited post, once per post and edit in the seen
	// bucket, shared with the person-DM reader (RT-6.13 step 7, RT-6.67 step 7)
	perm.Edited = &permission.Teller{Told: seen, Log: log}
	// an answer the poll carried is judged for the person-DM reader, which then
	// sends no line on a later edit of it (RT-6.67 step 7)
	perm.Judged = seen
}

// wirePersonDM starts the person-DM reader (RT-6.67) when the bridge has the agents'
// own bots, the admin token (the account proof) and both buckets; it shares the
// prompts' account proof and their claim on an answer (perm). It returns the reader
// when it runs (nil while not), so the file handler serves the files of its carried
// posts and the request kind "persondm" posts the agent's reply.
func wirePersonDM(ctx context.Context, d requestDeps, perm *permission.Handler) *persondm.Handler {
	if d.bots == nil || d.cfg.AdminToken == "" || d.kv == nil || d.seen == nil {
		d.log.Info("bridge: a person's DM to an agent is not read: it needs the agents' own bots, " +
			"the admin token and both buckets")
		return nil
	}
	pdm := &persondm.Handler{Log: d.log, Bots: readerBots{d.bots}, Prover: perm, Claims: perm, Prompts: perm, Edited: perm.Edited,
		Presence: d.snapshot, Attest: d.attests, Members: mm.New(d.cfg.MMURL, d.cfg.AdminToken), Homes: d.set,
		Publisher: inbound.Confirmed{NC: d.nc}, State: d.kv, Seen: d.seen, BusPrefix: d.cfg.BusPrefix,
		PropsPrefix: d.cfg.Prefix, Keep: d.cfg.BotKeep}
	d.wg.Add(1)
	go func() {
		defer d.wg.Done()
		pdm.Run(ctx) // it waits for the replies' posts still running (RT-6.67 step 11)
		// the bridge's end: its reader tokens go with it (best effort, RT-6.67 step 1)
		end, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		d.bots.RevokeReaders(end)
	}()
	return pdm
}
