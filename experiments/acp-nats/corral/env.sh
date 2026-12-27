# Sourced by the step scripts. T: the test folder (only T/work is writable for the agent);
# K: the client's key, outside every path the sandbox may read; R: this worktree.
R=$(cd "$(dirname "$0")/../../.." && pwd)
T=${ACP_T:-$HOME/acp-test}
K=${ACP_K:-$HOME/acp-client}
NATS_PORT=14222
NATS=nats://127.0.0.1:$NATS_PORT
MACHINE=amalthea
ADAPTER=$T/adapter/node_modules/@agentclientprotocol/claude-agent-acp/dist/index.js
export CLAUDE_CONFIG_DIR="$T/claude-config"
export PYTHONPATH="$R/experiments/acp-nats/src"
