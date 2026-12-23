"""Fault runs for the agent bus.

This harness measures the bus itself (`natsrig.nats_bus_run`): two real
`choirbus` processes with their home over NATS, one posting and one receiving,
through a byte proxy in front of a real nats-server. `runner.echo_run` remains
the loop that proves the harness works where the bus does not run. See
`measurands.toml` for what is measured and why. `coord` hard-stops the
coordinator and measures the take-over (ADR-014 phase 1). Since 0.118.0 the
server has no Mattermost path, so the rig has no Mattermost transport.
"""

__all__ = ["bus", "cli", "coord", "measurands", "natsproc", "natsrig", "natsserver", "proc", "proxy", "runner"]
