// Package core holds what the registrar's enrolment protocol left to the
// bridge: the signed records (mode, mandate, debug, crown, release), the key
// that signs them, the error kinds and the chat accounts they name. It never
// imports a provider's client (registrar/mattermost is one).
package core

// Human is a person on the chat provider, never a bot.
type Human struct {
	ID     string // provider user id
	Handle string // username, lower case, without "@"
}

// Agent is a bot account on the chat provider.
type Agent struct {
	ID       string // provider user id of the bot
	Username string
}
