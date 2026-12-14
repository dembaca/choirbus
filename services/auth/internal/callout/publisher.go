package callout

import (
	"context"

	"github.com/nats-io/nats.go"
)

// NATSPublisher publishes one record on the service's JetStream connection in
// the tenant account (the homes watcher's records, homes.Publisher). It is not
// read back: a server configuration that refuses the publish shows it only in
// the connection's error log.
type NATSPublisher struct {
	NC *nats.Conn
}

// Publish publishes body on subject and flushes it within ctx.
func (n NATSPublisher) Publish(ctx context.Context, subject string, body []byte) error {
	if err := n.NC.Publish(subject, body); err != nil {
		return err
	}
	return n.NC.FlushWithContext(ctx)
}
