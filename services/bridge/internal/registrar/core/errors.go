package core

import "errors"

// Error kinds of a command on a signed record.
var (
	ErrBadRequest = errors.New("bad request")
	// ErrNoMode: no ask mode is set for the channel.
	ErrNoMode = errors.New("no mode set")
	// ErrNoMandate: no mandate is set for the channel.
	ErrNoMandate = errors.New("no mandate set")
	// ErrNoDebug: no debug setting holds for the channel (none, or ended).
	ErrNoDebug = errors.New("no debug set")
	// ErrNoCrown: the channel is no home the bridge bridges over NATS.
	ErrNoCrown = errors.New("no crown record")
)
