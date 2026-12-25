package directory

// AgentPresence is what an agent's own fresh presence states for its owner's list of agents
// (`GET /v1/my-agents`). The agent's own word, only shown: nothing is decided from it.
type AgentPresence struct {
	Follows, Pinned bool                  // RT-6.54 step 8
	Approvals       *AgentApprovals       // RT-6.52 step 13; nil: not stated, or not of its form
	ForeignRequests *AgentForeignRequests // RT-6.52 step 13, #1495; nil: not stated, or not of its form
}

// AgentApprovals is the level of signed approvals that holds in the agent's home: `level` is one
// of all, most, host and none, `until` the end of the record in force, `iat` the highest number
// the agent's host knows its owner signed, in force or not; each 0 (left out) without one. `asks`
// are the ids of its open asks for which an unsigned approval is enough, nil for none.
type AgentApprovals struct {
	Level string   `json:"level"`
	Until int64    `json:"until,omitempty"`
	Iat   int64    `json:"iat,omitempty"`
	Asks  []string `json:"asks,omitempty"`
}

// AgentForeignRequests is the number (`iat`) of the person's `foreign-requests` record in force at
// the agent's host.
type AgentForeignRequests struct {
	Iat int64 `json:"iat"`
}
