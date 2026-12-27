# ACP over NATS (#1473): an experiment, not product

A host process starts an ACP agent (only the built-in `fake`) and tunnels its JSON-RPC lines over a
private nats-server: frames of at most 256 KiB with sequence and epoch, resend and explicit gaps,
backpressure, a closed method list, signed start and prompt, a nonce store. The plan is binding:
`scratchpad/1473/plan-1473-acp.md`; ADR-034 stays a proposal. Nothing here is shipped or documented in arc42.

Run the tests (nats-server 2.15.3 listens on 127.0.0.1 only, started through `bus_testrig.natsproc`):

    CB_TEST_NATS=1 CB_NATS_SERVER=<nats-server> uv run --directory mcp pytest -q ../experiments/acp-nats/tests

Without `CB_TEST_NATS=1` only the frame and resume tests run; the host tests are skipped.
