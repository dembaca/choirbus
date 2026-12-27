package mm

import "context"

type throttleKey struct{}

// WithThrottle is ctx carrying f, which a caller that makes Mattermost requests
// on ctx's behalf calls before each (the person-DM reader's request bound,
// RT-6.67 step 1).
func WithThrottle(ctx context.Context, f func(context.Context)) context.Context {
	return context.WithValue(ctx, throttleKey{}, f)
}

// Throttle waits as the throttle ctx carries asks, if any.
func Throttle(ctx context.Context) {
	if f, ok := ctx.Value(throttleKey{}).(func(context.Context)); ok && f != nil {
		f(ctx)
	}
}
