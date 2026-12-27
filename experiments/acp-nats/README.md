# ACP over NATS (#1473): an experiment, not product

A host process starts an ACP agent (only the built-in `fake`) and tunnels its JSON-RPC lines over a
private nats-server: frames of at most 256 KiB with sequence and epoch, resend and explicit gaps,
backpressure, a closed method list, signed start and prompt, a nonce store. The plan is binding:
`scratchpad/1473/plan-1473-acp.md`; ADR-034 stays a proposal. Nothing here is shipped or documented in arc42.

Run the tests (nats-server 2.15.3 listens on 127.0.0.1 only, started through `bus_testrig.natsproc`):

    CB_TEST_NATS=1 CB_NATS_SERVER=<nats-server> uv run --directory mcp pytest -q ../experiments/acp-nats/tests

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
open question to ADR-034.
