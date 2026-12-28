# ACP over NATS (#1473): an experiment, not product

A host process starts an ACP agent from a fixed template (the built-in `fake`, and `claude` where the
host's switches name an adapter) and tunnels its JSON-RPC lines over a
private nats-server: frames of at most 256 KiB with sequence and epoch, resend and explicit gaps,
backpressure, a closed method list, signed start and prompt, a nonce store. The plan is binding:
`scratchpad/1473/plan-1473-acp.md`; ADR-034 stays a proposal. Nothing here is shipped or documented in arc42.

Run the tests (nats-server 2.15.3 listens on 127.0.0.1 only, started through `bus_testrig.natsproc`):

    CB_TEST_NATS=1 CB_NATS_SERVER=<nats-server> uv run --directory mcp pytest -q ../experiments/acp-nats/tests

With `--with pytest-xdist` and `-n 4` they run in parallel.

Without `CB_TEST_NATS=1` only the frame and resume tests run; the host tests are skipped.

Per session the host has one writer to `.out` and one to the agent's stdin; the `.in` callback
waits on neither, so a session whose client does not acknowledge or whose agent does not read
holds up no other. Client messages are parsed strictly (UTF-8 only, at most 64 levels deep,
counted in one linear pass, no NaN or Infinity); the host's docstring (`src/acpx/host.py`) says
what each refusal answers. An agent that exits by itself has its process group ended at once, and
that group id is never signalled again.

Known and left open: the client's `Acp-Epoch` and `Acp-Seq` are deduplicated before anything is
verified, so any sender on `.in` can shut a tunnel with a high epoch or take a seq first.
`test_a_forged_high_epoch_frame_does_not_shut_the_tunnel` shows it (`xfail`, strict); it is an
open question to ADR-034. With the server's users (below) only the user `client` sends on `.in`.

## The nats-server's users

Only start and prompt are signed; a permission answer is not. So the server decides who may send on
`.in`: it has exactly two users and lets no one in without a password (`src/acpx/natsconf.py`, no
`no_auth_user`), `<m>` the machine:

| User | Publish | Subscribe |
|---|---|---|
| `client` | `acpx.ctl.<m>`, `acpx.<m>.*.in`, `acpx.<m>.*.ack` | `acpx.<m>.*.out`, `_INBOX.>` |
| `host` | `acpx.<m>.*.out`, and the reply to a request it got (`allow_responses`) | `acpx.ctl.<m>`, `acpx.<m>.*.in`, `acpx.<m>.*.ack` |

That is what the code uses: the host answers a control request with `msg.respond` and publishes
nothing else under `_INBOX`; the client's `nc.request` waits on an `_INBOX.<id>.*` subscription; a
flush is a PING. `python -m acpx.natsconf --port P --machine M --client-password-file F
--host-password-file F --out FILE` writes the server's configuration (127.0.0.1 only, 0600, never
overwritten; the passwords stand in it in plain text). Host and client log in with
`--nats-user NAME --nats-password-file FILE` (both or neither; the file 0600 or 0400, not empty, one
trailing newline stripped); the password is never on the command line, in the URL or in a log.

The known limit: under corral the agent shares the host's sandbox and can read the host's password.
With it it gets the host's rights only: it can read `.in` (prompts and permission answers), forge
`.out` towards the client and answer a control request, but never publish on `.in`, `.ack` or the
control subject, so it can neither send a permission answer of its own nor a prompt or a start. But its forged
`.out` can show a permission question with harmless text and the id of a real pending request (the client's
`resume.InOrder` takes a newer epoch): the person's yes then approves something other than what they read. The
permission questions protect against accidents, not against an agent that attacks the tunnel (ADR-034).

## Templates and the agent's environment

A start names a template; the host alone decides what it runs (`src/acpx/host.py`, `TEMPLATES` and
`templates_from`). Every switch is checked before the host connects; a refused one ends it with exit 2.

| Switch | What |
|---|---|
| `--fake-root DIR` | optional: the only directory a start of `fake` may set its cwd in; without it a start of `fake` is refused (`template`). A host with neither `--fake-root` nor `--claude-cmd` is refused |
| `--claude-cmd /abs/exe` | the `claude` template's executable, an absolute path of an executable file; without it there is no template `claude` and a start of it is refused (`template`) |
| `--claude-arg ARG` | repeatable, after `--claude-cmd` (`--claude-arg=--x` for one with a dash) |
| `--claude-root DIR` | needed with `--claude-cmd`: the only directory a start of `claude` may set its cwd in |
| `--claude-exe /abs/claude` | optional: `CLAUDE_CODE_EXECUTABLE` for the adapter, an absolute path of an executable file |
| `--claude-config-dir DIR` | optional, off by default: `CLAUDE_CONFIG_DIR`, an absolute directory. Without it the adapter reads the person's `~/.claude/settings.json`, which brings their plugins and hooks (the bus plugin included) and `permissions.defaultMode`. Whether a real run uses an empty config directory is the owner's decision |
| `--claude-env NAME` | repeatable: copies NAME from the host's environment into the template `claude` only, e.g. corral's `CLAUDE_CODE_TMPDIR`, `CORRAL_SANDBOX`, `CORRAL_SIDECAR_SOCKET`, `CORRAL_AUDIT_PATH`. A name that looks like a credential or a loader variable, or one the template sets itself, is refused at start; one not set is left out and logged |

The adapter in sight is `@agentclientprotocol/claude-agent-acp` 0.120.1, a Node script, so a real host
would run `--claude-cmd /abs/path/node --claude-arg /abs/path/dist/index.js`. Nothing here installs or
runs it; the tests use a stub (`tests/env_agent.py`).

A root (`--fake-root`, `--claude-root`) must be an absolute, normalized path of an existing directory
that is no link, and neither `/` nor the home directory nor one above it. It need not be empty: a
restarted host finds in it what its agent wrote before, and `session/load` needs that. Use an empty
test directory for `claude`.

The agent never gets the host's environment. It gets exactly (`agent_env`, `AGENT_ENV_PASS`):

    HOME USER LOGNAME LANG LC_ALL TERM TMPDIR SHELL      (each only when the host has it)
    PATH=<directory of the template's executable>:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin

and `claude` beside that `CLAUDE_AGENT_ACP_PROTOCOL=v1`, `CLAUDE_CODE_EXECUTABLE` only with
`--claude-exe`, `CLAUDE_CONFIG_DIR` only with `--claude-config-dir`. No `ANTHROPIC_*`, no
`CLAUDE_CODE_OAUTH_TOKEN` or other `CLAUDE_*`, no token, key, proxy or cloud credential, no
`PYTHON*`/`NODE_*`. How a real agent logs in stays open for the owner; on macOS Claude Code's login is
in the Keychain, which is why `HOME` and `USER` pass.

An agent's stderr goes to `<state-dir>/agent-logs/<session>.stderr.log` (0600, new per start, at most
1 MiB, then a line says it was cut; an old one is emptied and made 0600 again), never into the frames. A log that
cannot be opened (a link, a directory) costs the log, never the agent: its stderr is read and dropped. A real adapter may log prompt text there.
The gate drops notifications the list does not have (the adapter's `_auth/status_update`,
`auth/status_update`, `quota/status_update`); the host logs each such method once per session.

## The permission mode of `claude`

A session of `claude` counts only in the permission mode `default`, where Claude Code asks before it writes or runs anything not read-only (`methods.REQUIRED_MODE`): the adapter starts in `auto` without a setting, and there Claude Code decides alone. The host refuses a `session/new` or `session/load` the agent answers in another mode, or without one (`agent-mode`, -32013), and ends a session whose agent reports `current_mode_update` away from it. `corral/0-prepare.sh` also sets `permissions.defaultMode` in the test's `claude-config`, but the agent can write that file, so the host's check is the guard.

Open for ADR-034: `plan`, stricter than `default`, ends a session too (a list of allowed modes is needed),
and a switch is noticed only when the agent reports it, so what it does before that the host does not stop:
the hard limit stays corral's sandbox, the client's permission question comes on top.

## The terminal client against `fake`

`python -m acpx.client` (`src/acpx/client.py`) signs a start and each prompt with a test key, runs
`initialize` (protocol 1, fs and terminal off) and `session/new`, takes one prompt per line, shows text
chunks as they stream and every other update as one line, and asks `allow? [y/N]` for a permission
request (yes `allow_once`, no `reject_once`, never `allow_always`), showing each option's kind and name.
While the question is open, updates are shown and the question asked again; a second permission
request waits and is asked after the first (not answered `cancelled`). At a terminal only a line typed
after the question was shown answers it (a line typed ahead stays the next prompt); from a pipe the
next line does. Ctrl-C in a turn sends
`session/cancel`; a second Ctrl-C, a Ctrl-C at the prompt or SIGTERM stops the session and exits; end
of file runs what was typed ahead, then stops. ACP's `Authentication required` answer (code -32000 and that message) prints "Claude Code
is not logged in on this machine" and stops. The fake agent asks for a permission on a prompt with
`ASK`, with updates while it waits on `ASKBUSY`, twice at once on `ASK2`; `SLOW` streams for 10 s, to cancel.

On 127.0.0.1, from the repository's root (`$D` an empty directory of your own):

    export PYTHONPATH=$PWD/experiments/acp-nats/src
    mkdir -p $D/work
    (umask 077; openssl rand -hex 24 > $D/client.pass; openssl rand -hex 24 > $D/host.pass)
    uv run --directory mcp python -m acpx.natsconf --port 14222 --machine m1 \
        --client-password-file $D/client.pass --host-password-file $D/host.pass --out $D/nats.conf
    nats-server -c $D/nats.conf &                            # end it afterwards
    uv run --directory mcp python -m acpx.client keygen --key $D/client.key --pin $D/signers
    uv run --directory mcp python -m acpx.host --nats nats://127.0.0.1:14222 --machine m1 \
        --nats-user host --nats-password-file $D/host.pass \
        --state-dir $D/state --signer-file $D/signers --fake-root $D/work &
    sleep 61                                                 # a new state dir: the boot fence
    uv run --directory mcp python -m acpx.client run --nats nats://127.0.0.1:14222 --machine m1 \
        --nats-user client --nats-password-file $D/client.pass \
        --key $D/client.key --template fake --cwd $D/work

A host that finds no nonce file refuses every word signed in its first minute (`boot-fence`, see
`src/acpx/nonces.py`); the client then says `[start refused: boot-fence]`. The key file is never
overwritten; `keygen` appends the pin line to the signer file. Exit codes: 0 a session ended as asked,
1 one ended on an error answer, 2 a refused start.

Not yet handled by the client: a host restart (a new epoch needs a new signed start and
`session/load`), `authenticate`, and any agent request but `session/request_permission`, which it
answers -32601.

## Under corral (step 2, a real Claude Code)

`corral/run-host.sh` starts the host with `mcp/.venv`'s Python as the program of a corral sandbox:
`CLAUDE_CONFIG_DIR=<T>/claude-config XDG_CONFIG_HOME=<T>/xdg corral run claude --project <T>/work --command <REPO>/experiments/acp-nats/corral/run-host.sh -- <host args>`.
`corral/corral.yml.example` is the `.corral.yml` for `<T>/work`: read-only grants for the worktree, uv's Pythons,
the adapter and the signer file, read-write for the host's state. Host, adapter and Claude Code share that sandbox;
the `CLAUDE_CONFIG_DIR` keeps the person's own Claude configuration, plugins and hooks out, and `XDG_CONFIG_HOME=<T>/xdg` (no `corral/config.yml` there) the person's own corral config: its Docker, paths, environment names and agent args would otherwise reach the sandbox (lists of all layers merge, a project config cannot drop them); the example also sets `docker.enabled: false`. The step scripts `corral/0-prepare.sh` … `5-check.sh`
(settings in `corral/env.sh`: `ACP_T`, default `~/acp-test`; `ACP_K`, default `~/acp-client`, the client's key, the NATS
user `client`'s password and the server's configuration, which no grant reaches) hold the long commands. `0-prepare.sh`
makes the passwords (`$K/nats-client.pass`, `$T/nats-host.pass`, 0600) and `$K/nats.conf` once; `2-server.sh` runs the
server from it; the host (`3-host.sh`, only the template `claude`) logs in as `host`, the client (`4-client.sh`) as `client`. Not yet run under corral: `0-prepare.sh` ends with `corral validate` and
`--dry-run`.
