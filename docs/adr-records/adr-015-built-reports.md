# ADR-015, the console: the build reports of its additions

> **Moved word for word** from `docs/arc42/09-architecture-decisions.md` (ADR-015) on 2026-12-13 (#839); nothing
> in the blocks below was changed. They are the notes of what each part of the console's decisions built, with
> the plan rows, issues and versions; the decisions themselves stay in ADR-015, where each block's place now
> carries a pointer to its number here. The first block is the console's own "Built as / notes".

## Block 1: Built as / notes

**Built as / notes:**
- The owner's decisions of 2026-11-23: the console stands alone, its only login is Keycloak (OpenID Connect), and it reads and writes only the bus on NATS, with no dependency on Mattermost. So it shows only what the bus carries on NATS; much of what it needs is not there yet (point 12), and one need changes ADR-014 point 10.
- Decided the same day (ADR-016 is the source): the console was built reading only first (open point 5; it writes since 0.115.0); its server is in Python, reusing `tasks.py` and `stats.py`, with Go as the fallback (open point 6); an operator sees the public channels, the channels of their own agents and those of agents that trust them directly, never transitively, with an agent's guest channels read-only (open point 3 and point 4).
- Until the bus has its own channel directory, the login service takes membership from Mattermost behind a replaceable interface: a temporary exception to "no dependency on Mattermost".
- The "Homes" tab is "Manage" since 0.120.0 (#817 slice 5): the tab order is Agents, Asks, Progress, Manage, Stats, with Stats always last, and the view id stays `homes`. The pages for trusted people by invitation (ADR-024, RT-6.52) are built into it in steps; the first step is the TypeScript twin of the signed objects (`console/web/src/trust/signedobj.ts`, run against `tests/vectors/signed-approval.json`), which brings `hash-wasm` (Argon2id, MIT, pinned to 4.12.0, no network load) into the bundle; the page that imports it also needs `script-src 'self' 'wasm-unsafe-eval'` in the console's `Content-Security-Policy`, which is not loosened before then. The second step (PR 2b) builds two actions on it, in the Yours view ("People your agents trust"; Administration stays for administrators): the owner's key at a host (a passkey made in the browser, the host's one-time code as a MAC) and an invitation (Argon2id in the browser, the code shown once and kept nowhere), each sent through `POST /v1/trust/send`; the console's `Content-Security-Policy` now has `script-src 'self' 'wasm-unsafe-eval'` for that one WebAssembly module, and no `unsafe-eval` or inline script. The actions are offered only for homes with an agent on a host of 0.120.0 or later (the presence's `version`), and a login older than 10 minutes asks for a new one first. The third step adds, in the same view: the invitation's text for the owner to hand over (the code separately, another way), "Accept an invitation" (the person pastes both, makes their own passkey; the code is checked against the invitation's code key in the page), renewal, removal and withdrawal. The route is for operators today, so acceptance from a person outside the operators group waits for a send-only right (asked of dembaca). A new key for a person already pinned follows. Since step 6 the page's send also works for a person outside the operators group (an invited member), over the login service's send-only credential of ADR-024's amendment of 2026-12-13: the console's server connects once for each send with that login's access token and a key of the session's own, only for a home the login service lists for them, and takes the person's anchor from the login service's `GET /v1/homes` (RT-6.52 steps 10a and 10c). **0.123.0 removes inviting other persons** (ADR-024's amendment of 2026-12-15): the view keeps three steps for the person's own key ("Your key at a host", "Add another key", "Remove a lost key"), shown without the `?trust=1` flag to everyone with a home, a person outside the operators group included; invitation, acceptance, renewal, removal and withdrawal are gone from the page and from `trust/build.ts` and `trust/signedobj.ts`, `hash-wasm` is no dependency any more, and the `Content-Security-Policy` is back to `script-src 'self'`.
- What the proposal did not verify is listed in point 13. The rest of stage 1 (a NATS credential per person, the asks, the `STATS` lines on NATS) is specified in the addition of 2026-11-25 at the end of this record (fifteen points).

The pilot's cards (fixed after the lab pilot, 2026-11-25): a card is keyed
by the agent's name on the bus (a 25-character hash since #274, before it
`agent-` and 26 characters; the
presence subject's last token) and shows the bot's username the agent's
presence states (`name` beside `bot`, RT-6.37 step 6), the name
`coordinator("who")` shows; the bus name stays in the detail as "id on the
bus". The username is a label an agent may state falsely, never the key: the
owner beside it is the attested one, a name any other known card (also
offline, within 24 h) states is shown on neither, and a presence without it
(an older MCP server) shows the bus name.
Harness, model, task, branch, the number of open asks and the time of the
agent's last post in its home come from the agent's presence too (RT-6.37
step 6; decided by the owner on 2026-11-25: the card's data rides the
presence the console already reads; the last post's time, #201, is a
time only, never a word of the post). Like the
name they are self-stated: displayed as text, bounded on decode, never
trusted for a decision. An older MCP server states none of them, and a
field that breaks its bound (a branch that is no safe git ref name) is
left out: the card says "n/a" for it, never "other" or empty. The card's
other fields (project, role, kind, `for`, `trusts`, capabilities) are not
on what the console reads: it says "n/a" for each. After a restart the
server is not ready until it has read the fleet's replay (`/healthz`
answers 503) and the proxy in front answers 503 meanwhile: the app shows
"syncing…" for a 503 and tries again every 3 s, an error only after
2 minutes of it.

## Block 2: Built in part

**Built in part** (0.110.0): points 1, 2 and 4 on the console's and on the host's
side, point 3's packages and their publishing workflow, two parts of point 5 (the login
command and adding a person by username), decided point 4, the withdrawn claim, and
point 4's last part, the old release names out of the docs (the *Built (0.110.0)* notes below); what no such
note names is not built yet. It touches hook trust and release and signing, so every part
takes the full way, the security read included. The two reads of this addition's draft (PR #540) went in on the
same day: one fingerprint over six values instead of the keys alone, the
refetch at every start, the release's commit instead of the tag's name, and
the rule for a pin that cannot be verified. The base is the amendment proposed for setup through the
console (PR #193, of 2026-11-26), cut down to what the nine answers took;
what it holds beyond that is listed under *Not decided here*.

## Block 3: Built (0.110.0): the console's side

**Built (0.110.0): the console's side** (plan row 6, the served settings; the
console server, RT-6.48). What the build decided where the text above left it
open:

- **The path and the shape.** `GET /settings/v1`, answering
  `{"form": 1, "settings": {…}, "pin": {"tag", "commit"}}` under the host's own
  names, or `"pin": null` with `"pin_status"`, one of `unsigned`,
  `bad signature`, `unsupported key`, `unknown signer`, `commit mismatch`, `tag mismatch` and
  `no pin`; the detail of a failed check goes to the log only. With no value set
  the settings object is empty, never a 404. No CORS header.
- **The values' source.** A console setting per served value,
  `CB_CONSOLE_SERVE_<rest>` (`docs/env-names.md`), never the console's own
  issuer, client or NATS address, each checked at the start.
- **The rate numbers and the trusted-proxy rule.** One global token bucket of
  300 a minute; a per-client bucket of 20 a minute only behind a proxy listed in
  `CB_CONSOLE_TRUSTED_PROXIES`, the client found as the bridge finds it for its
  read buckets (the right-most `X-Forwarded-For` entry that is no trusted
  proxy); `429` with `Retry-After` over the bound.
- **The pin from a tag-object file.** The pin is `CB_CONSOLE_PIN_TAG` and
  `CB_CONSOLE_PIN_COMMIT`; the evidence is the tag object's bytes
  (`CB_CONSOLE_PIN_TAG_FILE`, `git cat-file tag v<x.y.z>`), checked once at the
  start against the release keys (`CB_CONSOLE_RELEASE_SIGNERS_FILE`,
  authorized_keys form, no options) as `git verify-tag` would, in Python, since
  the image has no git. A security key's user-presence flag is under the
  signature and no rule reads it, as `ssh-keygen -Y verify` reads none (OpenSSH
  10.6p2 accepts a signature without it and refuses `no-touch-required` in an
  allowed-signers file as an unknown option). The health answer names the pin's
  state; a pin that does not verify leaves the console ready.
- **The fingerprint's code** is the MCP package's (`served.py`), so the host's
  side computes byte for byte what the operator's command
  (`console-settings-fingerprint`) prints.

## Block 4: Built (0.110.0): the host's side

**Built (0.110.0): the host's side** (plan row 7; the MCP server, RT-6.48
steps 8 to 14). What the build decided where the text above left it open:

- **The two settings.** `CB_SETTINGS_URL`, the console's address (`https://`
  only, turned into the URL fetched by `served.settings_url`, which now also
  lowercases the host), and `CB_SETTINGS_FINGERPRINT`, one fingerprint or two
  comma-separated (the current and the next). A wrong form of either keeps the
  session off the bus with the reason rather than stopping the server, so that
  `bus_info` can say why. Without `CB_SETTINGS_URL` nothing changes.
- **Where the fetch runs.** In `entry.main`, before the server module is
  imported, once per process (`hostsettings.start`); the values go into the
  server's own environment (`config.put`) and so reach its children, not the
  hooks' or the shell's: the `cli/` scripts' own Mattermost paths for a bot
  handed in by hand still read their values from the shell (RT-6.48 step 14).
- **The value rule on the host.** The console's rule for a served value (no
  blank, backslash, control, format or surrogate character) moved into
  `served.py` (`unserved_char`, `check_values`), and so did its escaping for
  showing a value (`shown`); the console uses both from there. One value that
  breaks it refuses the whole answer, and a malformed answer is not taken for a
  missing one: the cache is not read then.
- **The gate.** One check where each bus path starts: the bus client
  (`compose.client_from_env`, which every tool reaches through `_get_client`),
  the NATS start, the login and the release check. A test calls every MCP tool
  with the gate closed and asserts that none makes a client, a NATS bus or a
  login, so a tool added later is covered.
- **The cache and the confirmed set.** `served_answer` and `served_confirmed`
  (one pair per console since 0.130.0, ADR-038 point 5; the single entries are no longer
  written from 0.135.0)
  in the login's file store (`keystore.HostFile`); the cache is written only
  after an answer that matched, read only when the console does not answer,
  only for the same URL, and checked against the given fingerprints like a
  fresh answer. A store entry the file store refuses (a symlink, another owner,
  readable by others) keeps the session off. **Under corral** the cache keeps
  only the six values under the fingerprint: option (a), decided by the owner on
  2026-12-03 (bus ask n1:ai-agent-bus-dev:7836) over no cache under corral (b)
  and the whole answer (c); the choice is one function
  (`hostsettings._cacheable`).
- **`bus_info`'s `settings`** in every branch: the source, the console, the
  computed and given fingerprints, which of the six differ from the confirmed
  set, which of the five others changed since the last start, the pin beside
  the running version (the tag only, unless a package names the commit it
  started the server from: see *the packages* below) and
  the reason. The pin informs only.

## Block 5: Built (0.110.0): the login command

**Built (0.110.0): the login command** (plan row 9, #511; RT-6.34 steps 9 to 11).
`/ai-agent-bus:login`, the plugin's first command, runs `bin/mm-agent-login.sh`, and
`bus_info.login` carries the same state for OpenCode and pi, the waiting link and code
included: the owner's decision of 2026-12-03 (bus ask n1:ai-agent-bus-dev:7894) over
only "a link waits", with the outbound refusal of RT-6.34 step 11 beside it. What the
build decided where the text above left it open:

- **The states.** `token` (never `on_bus`: that is `bus_info`'s word for the whole session), `waiting` (by the device link at this machine, or by an
  approval the responsible human was asked for by direct message), `cooling`, `error`,
  `starting` and `none`, each with a reason; the error's text only through the server's
  cause rule. While a grant waits the state carries its link and code, checked as the
  terminal line is; the script prints only the named fields, never the raw answer.
- **The new approval** is `POST /v1/login/again` on the hook API, started at once instead
  of at the next reconnect; never while a grant waits, a token is held or the cooldown
  runs, and at most four an hour per server process.
- **The decline backoff.** A declined approval cools down 1, 5, 15, then 60 minutes for
  each decline in a row, kept in the host's cooldown mark across restarts; an approval
  resets it.
- **The outbound check.** While a grant waits, the server refuses a tool call, a shell
  post, a file or a status label that carries its code or link in any spelling, with a
  fixed text; what stands behind a miss is that only the responsible human's approval
  counts.
- **The reasons of plan row 9.** `bus_info` names the MCP handshake it waits for, a home
  outside `CB_NATS_HOMES` and a home not granted, by the session's own channel alone,
  instead of `bot token required`.

## Block 6: Built (0.110.0): adding a person by username

**Built (0.110.0): adding a person by username** (plan row 14 of #527, decision 7;
RT-6.40 step 5). `authd dir members add|rm <channel> <name>…` sends usernames in
`add_names` and `remove_names`; the login service resolves them and stores the `sub`.
What the build decided where the text above left it open:

- **The reader.** The strict one the trust lists use: the account entry and the
  identity's record must name each other. A password account's claim no admin
  confirmed resolves to nobody, even when the index holds the name; a claim an admin
  dropped leaves no trace, so its name reads as one no account holds.
- **The order.** Owner and revision first, then the form of each name (ASCII only),
  then the lookup, so only a channel's owner learns whether a name resolves. At most
  100 names a call, checked before any lookup.
- **All or nothing.** One 422 names every refused name with its reason (no account,
  moving, pending, not a member, not a username) and nothing changes.
- **The answer names the `sub`.** Each name comes back with the `sub` it resolved
  to, the one `show` lists, so the owner sees whom a name brought in; the log keeps
  the name and the `sub` of every change.
- **`--sub`.** A word is always a name; `--sub` makes the words after it Keycloak
  ids, and the two mix in one call. A name given twice, or beside its own `sub`,
  counts once; one identity both added and removed in one call is refused (400).
- **Whom a name means.** Whoever last proved it on the bus: the index follows
  Mattermost only at a proven login, so a name given to someone else resolves to its
  earlier holder until one of them logs in. Asking Mattermost at the time of adding
  is a later option.
- **A membership is the identity's.** A name that moves on leaves the membership
  with the old `sub`; removing by that name is refused with "use --sub".

## Block 7: Built (0.110.0): the packages, without publishing

**Built (0.110.0): the packages, without publishing** (plan row 10, #464; RT-6.20
and RT-6.27 step 1). The OpenCode plugin and the pi extension run in two modes:
from a checkout as before, or as a package whose directory carries
`build-info.json`, `start.py`, `pins.txt` and `build-pins.txt`, which
`scripts/pack-packages.sh` writes from a commit's own files and nothing commits. A
directory inside a checkout is never a package. Publishing them (decided point 3) is
the next row's, *Built (0.110.0): publishing* below.

- **Point 3's check failed as measured.** `uvx` from git does not install what
  `uv.lock` pins: it has no `--locked`, and without pins it resolved 19 of the 42
  packages of the export to other versions. It does not check hashes either: a
  requirements file or a constraints file with a wrong hash installed all the same
  (uv 0.13.4, also with `UV_REQUIRE_HASHES` and `UV_VERIFY_HASHES`), and
  `--constraints` does not bind the build backend (hatchling 1.33.0 built despite a
  pin to 1.20.0; only `--build-constraints` binds it).
- **The pins: an environment of its own with hashes,** the owner's decision of
  2026-12-03 (bus ask n1:ai-agent-bus-dev:8036), over exact versions through
  `uvx --constraints` and vendored wheels. The package's `start.py` makes one
  environment per commit in the user's cache: `uv venv`, the dependencies with
  `uv pip install --require-hashes` from `uv export --frozen --no-dev
  --no-emit-project` with hashes, every build with `--build-constraints
  build-pins.txt --require-build-hashes`, then the MCP server itself with `--no-deps`
  from the repository at the commit, and a marker written last that names the commit
  and the digest of both pin files; a later start reuses it only on that marker.
  Hash-checked: every dependency and every build dependency (the project's backend,
  hatchling with its own, and setuptools for the one dependency the lock has only as
  an sdist). Not hash-checked: the MCP server, which a git URL fetches by its commit
  (`--require-hashes` refuses a git requirement without a hash, and none can be given),
  and the Python interpreter, which the plugin takes from `uv python find --no-config
  --no-project --system '>=3.11,<3.15'` (never a virtual environment of the workspace; the
  range is the MCP package's `requires-python`, what its lock has wheels for, #635). Every
  uv call gets `--no-config` and no `UV_*` variable but the cache, the Python directory
  and network settings; the package empties the others for the server, the same set. The least uv is 0.13.0, the first with
  `uv pip install --require-build-hashes`.
- **A second line behind the hashes:** the server carries its commit's `uv.lock`
  and checks at its start, before any third-party import, that nothing is missing that
  a no-dev install needs here, nothing is installed the lock does not name, nothing at
  another version, and that the package's commit is the installed one.
- **The commit comes from the package's build-info only,** exactly 40 lower-case hex
  digits, and reaches the server as `CB_RUNNING_COMMIT`, which `bus_info`'s pin
  compares with tag and commit; a checkout's entry carries it empty. The skill comes
  from the server's own package, never from a path an environment variable names.
  Point 3's "a commit cannot be pointed elsewhere" holds for the tree; that the commit
  is one of this repository's releases is the signed tag's and the registry's
  provenance to prove (RISK-42), not the commit's.

## Block 8: Built (0.110.0): publishing

**Built (0.110.0): publishing** (plan row 11, #464; RT-6.20 and RT-6.27 step 1;
RISK-42). `.github/workflows/publish.yml` publishes the OpenCode plugin as
`@choirbus/opencode` and the pi extension as `@choirbus/pi`, public, on a pushed `v*`
tag. The scope `@choirbus` is the owner's answer of 2026-12-04 on the bus (ask
n1:ai-agent-bus-dev:8155), the name the repository will be renamed to. Not run yet: the
first publish waits for the owner's setup
([publishing the packages](../releasing.md#publishing-the-packages-the-repositorys-owner)). From 0.110.0 every version comes only from the workflow, with provenance; the
one exception is a placeholder `0.0.0` of each package, with no code and no provenance,
which the owner publishes by hand once because npm takes a trusted publisher only for a
package that exists (the owner's decision of 2026-12-04, bus ask n1:ai-agent-bus-dev:8490).
What the build decided:

- **Three jobs, each with its own rights, none at the top** (`permissions: {}`). The
  tag check (`contents: read`) runs `scripts/verify-release-tag.sh`: the name exactly
  `v<x.y.z>` in the console's pin form (`PIN_TAG_RE`), an annotated tag object named as
  its ref and pointing at a commit, SSH-signed, `git verify-tag` passing against the
  keys of the repository variable `RELEASE_SIGNERS` (bare keys, the form of the
  console's signers file; a file inside the checkout is refused, so no key from the
  tagged tree counts), `.claude-plugin/plugin.json` at the commit naming the version,
  and the commit an ancestor of `main`, named only by its full ref
  `refs/remotes/origin/main` (a short `origin/main` would resolve a tag or branch of that
  name first); no system or global configuration, no `GIT_CONFIG_*` variable, no replace
  object or graft takes part, and the verify call fixes `ssh-keygen` as its program on its
  command line, above the repository's own configuration; and the run's own commit and
  ref must be the tag's. The pack and publish jobs run exact versions of Node, npm and uv
  (the pack job's uv resolves the build pins). The pack job (`contents: read`, no `id-token`) checks out that commit, never
  the tag's name again, runs `scripts/pack-packages.sh` and `npm pack`, and hands on
  the two tarballs' sha256 as job outputs. The publish job (`id-token: write` only, in
  the environment `npm-publish`) checks nothing out and builds nothing: it takes the
  tarballs whose sha256 match the pack job's outputs, not a file in the artifact, and
  publishes them with `npm publish --provenance` through npm's trusted publishing, so
  no npm token is stored anywhere. Every action is pinned by its commit. A re-run for a
  version npm already has ends at npm's refusal, which the step names as such.
- **The repository is taken from GitHub at publish time, never written by hand,**
  because of the planned rename: the workflow passes `github.repository`, and
  `pack-packages.sh` writes it into `build-info.json` and into each packed
  `package.json` (`git+https://github.com/<repository>.git`, the directory), which
  npm's provenance and trusted publishing compare. `start.py` fetches the MCP server
  from that repository, **but only from its own list** `REPOSITORIES`, today exactly
  `dembaca/ai-agent-bus` and `dembaca/choirbus`, compared as written (no host, no `.git`,
  no path, no other case), and only beside the start's own commit; every other value
  refuses the start before any uv or git call. `pack-packages.sh` reads the same list
  from the packed commit's `start.py`, so a fork's workflow fails at pack. The fourth
  step of the rename (#356) adds `dembaca/choirbus` before that repository exists: the
  packages built from the release tag after the owner renamed the repository name the
  new one, and without it every one of them would refuse to start. From that merge until
  the rename, the allow-listed name not yet created is only as safe as the owner's
  account, with which the agents' `gh` acts today; the owner renames the repository
  right after the release PR's merge to keep that window short, and a later release
  drops the old name. The first three steps left the list alone: the first makes the
  code find the new names, the second moves the Python package to `choirbus` (the
  distribution `choirbus`, the console script `choirbus-mcp` and still `mattermost-ai-agent-bus-mcp` beside it,
  the import name `choirbus` that the operator console's server and the fault-run rig
  use too) and the files a package lays out (`opencode/plugin/choirbus.ts`,
  `pi/choirbus.ts`, `skills/choirbus/`; the start's `DIST`, `ENTRY` and `MARKER`
  follow), the third renames the Go modules, the images (`ghcr.io/dembaca/choirbus-auth`, `-bridge`, `-console`; the operator console's
  image is built from `console/server/Dockerfile` as before) and the console's web package
  (`choirbus-console-web`), none of which a package's start reads. A rewritten
  `build-info.json` can therefore name a commit of the writer's choice from
  one listed repository, nothing else (RISK-37).
- **Names in the tree, version only in the package.** `opencode/package.json` and
  `pi/package.json` carry the final names, a `files` list and `publishConfig.access`
  `public`, and keep `"private": true` and no version, so `npm publish` in a checkout
  refuses; `pack-packages.sh` writes the version and drops `private` in the packed copy
  only.
- **What guards the workflow lies outside the tree.** GitHub runs `publish.yml` from
  the tagged commit, so its tag check cannot guard against a tag someone else pushed
  with a changed workflow. The guards are the owner's settings: a tag ruleset that lets
  only the owner create, update or delete `v*` tags, the environment `npm-publish`
  with the owner as required reviewer and `v*` tags only, and the trusted publisher on
  npmjs.com bound to this repository, `publish.yml` and that environment. The agents
  get a fine-grained GitHub token of their own for this repository, contents and pull
  requests only, no administration and no environments, outside the ruleset's bypass
  (the owner's answer of 2026-12-04, bus ask n1:ai-agent-bus-dev:8367); until it is in
  place their `gh` acts with the owner's token, and these guards are conduct, not
  limits (RISK-42). Agents never create or push a tag, never publish, never approve
  the environment and never change these settings.
- **A dry run on a pull request:** `checks.yml`'s `publish-dry-run` packs the head
  with `plugin.json`'s version and `npm pack --dry-run`s both, `contents: read` only,
  when the packages' files, these scripts or `publish.yml` change. The informational
  `release-tag.yml` is gone: its name check is part of the tag check.

## Block 9: Built (0.110.0): the withdrawn claim (decided point 4)

**Built (0.110.0): the withdrawn claim (decided point 4)** (plan row 12; the bridge,
RT-6.30 step 2). The bridge's operator sets `CB_BRIDGE_RELEASE_WITHDRAWN`, the
CHANGELOG's `Withdrawn:` versions, and the bridge signs them as the release record's
`withdrawn` claim, absent when unset so the record stays byte for byte as before. What
the build and its security read decided:

- **The pin stays in the console.** The read weighed moving the pin into the bridge's
  record, under the bridge's keys, and kept it in the console: no host verifies a tag
  signature, so a second verifier in the bridge buys nothing a host can check, and the
  console's check (point 4) already serves no pin that does not verify.
- **The cost: the pin and the list do not know each other.** A console that pins a
  release the bridge lists as withdrawn serves it as verified; withdrawing a release
  means moving the pin too, and a host's `bus_info` is where the two meet (RT-6.48
  step 5).
- **One form for both sides.** Each entry is a concrete `v<x.y.z>` as a host reads it
  (no leading zeros, at most six digits a number, the console's pin rule), never
  `latest`; at most 16; signed in version order, a version named twice counted once,
  so two spellings of one set sign the same bytes. A repeat is taken, not refused:
  gathering the `Withdrawn:` lines of several CHANGELOG entries names a version twice
  in good faith.
- **Only beside a concrete version, never the record's own or a newer one.** With
  `latest` or keys only a host compares nothing and shows no line (RT-6.30 step 3), so a
  list there would be signed, served and logged as served while it reaches no host: it
  is refused. Beside a concrete version, a record cannot name as newest a release it
  withdraws.
- **It belongs to the record:** the list alone needs the release signers and the
  bridge's signing key, and the refusal names the list and what it misses.
- **A refused list stops the start.** The plan had "only the record is not served". The
  build stops the bridge instead, for three reasons: one failure mode, as for a wrong
  release version or signers file today; the typo shows at a restart the operator
  watches, in the log's `bridge: stopped` line; and a record quietly not served would
  fail silently, every host reading "no release set" while `/healthz` stays green. The
  cost is the bridge's whole work: it relays nothing to Mattermost until the list is
  fixed.
- **The version setting is bounded too.** `CB_BRIDGE_RELEASE_VERSION` now takes at most
  six digits a number, the hosts' rule; a longer number made every host refuse the
  whole record ("bad version").
- **No `Needs:` line.** The hosts of 0.108.0 and 0.109.0 read `withdrawn` as one of
  the optional claims of plan B piece 14b; a test loads their reader from the tags and
  verifies the Go bridge's record with it. A host informs only: no stop, no install,
  no gate, also on the withdrawn version itself.

## Block 10: Built (0.110.0): the old release names leave the docs (point 4)

**Built (0.110.0): the old release names leave the docs (point 4)** (plan row 13 of
#527). `CB_RELEASE_SIGNERS` and `CB_RELEASE_URL` are gone from the running text and
from CLAUDE.md's *Releasing*, which now says why every tag is signed: the console's pin
check (RT-6.48 step 5), the only check of a tag; no host verifies one. The names stay
only in the lists of refused old names (the rename maps in `config.py` and
`bin/mm-agent-lib.sh`, the refused rows of `docs/env-names.md`), and the history of the
decision on updates from a signed release (ADR-011) and of ADR-014 keeps them. Nothing
changes for a host: an old `MM_` name set alone still refuses the start.

## Block 11: Built (0.111.0)

**Built (0.111.0)** (the console server, `marketplace.py`; RT-6.48 steps 15 to 17).
What the build decided where the text above left it open:

- **The answers.** `GET /marketplace.json` is built once at the start by
  `marketplace.answer` from the `Pin` object `served.body` gets. Verified and at
  v0.111.0 or later (the numbers compared): `200`, `application/json`, the keys
  `name`, `owner`, `description`, `plugins`, the one entry `choirbus` with source
  `github`, `repo`, `ref` and `sha`, no `version`. A pin not verified, also no pin
  at all: `503`, `text/plain`, `marketplace: pin not verified`. A verified pin before
  v0.111.0: `503`, `marketplace: pin before v0.111.0`. No repository set: `404 not
  found`, as any unknown path, outside the rate bound. Every answer carries the
  headers of `/settings/v1`: `no-store`, `nosniff`, `no-referrer`, the CSP, no CORS
  header; the 503 carries no `Retry-After`.
- **One rate bound.** Both public paths count against one `served.Bound`, so a
  flood on either meets the other's 429.
- **The health answer** gets a third line, `marketplace: served`, `off`,
  `not served: pin not verified` or `not served: pin before v0.111.0`, after the
  `pin:` line; the first line stays `ok`.
- **The settings.** `CB_CONSOLE_MARKETPLACE_REPO`: unset or empty serves no
  marketplace; anything but an entry of the console's `MARKETPLACE_REPOSITORIES`
  (a copy of `REPOSITORIES`, pinned equal by a test), compared as written after
  the usual strip of surrounding blanks, stops the start. `CB_CONSOLE_MARKETPLACE_NAME`:
  default `choirbus`; Claude Code's rule (a letter or digit first, then letters,
  digits, `.`, `_`, `-`, no `..`, at most 64), and neither the prefix `claudeai-` nor
  one of the 24 names Claude Code keeps for itself, nor `official` beside `anthropic`
  or `claude` (Claude Code's "impersonates an official marketplace"), all compared
  without case, so `Agent-Skills` and `claude-official-bus` are refused too. It is checked also without a repository: a
  wrong name stops the start.

