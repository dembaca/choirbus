package callout

// A member's answer right (#1341, ADR-035 point 4 as amended): her reader answers the asks of the
// agents that are hers or trust her, in the homes of her sphere only, under her own anchor.

import (
	"context"
	"fmt"
	"slices"
	"time"

	natsjwt "github.com/nats-io/jwt/v2"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// memberAnswer is a member's answer right at one issue: the homes she may answer in, the
// credential's end and the right's (answerRight: the end with a home, else 0), which the login's
// own record names as answer_until (and, from it, answer_grace, #1547).
type memberAnswer struct {
	homes      []string
	exp, until int64
	noRecord   []string // the homes the first read kept for want of a record (directory.WithNoRecord)
}

// memberDirectory is what memberScope reads: the sphere and the answerable homes.
type memberDirectory interface {
	PersonSphere
	Answerable(ctx context.Context, sub string) ([]string, error)
}

// memberDir joins the directory's two readers a member's credential needs.
type memberDir struct {
	PersonSphere
	Persons
}

// memberScope reads a member's sphere (ADR-035 point 2) and her answer right: the homes where an
// agent that is hers or trusts her asks (Persons.Answerable, read at every issue like an
// operator's), cut to the sphere's homes (inSphere). No remark yet. A directory read that fails
// is the error, which refuses the credential.
func memberScope(ctx context.Context, dir memberDirectory, who directory.Who, now time.Time) (directory.Sphere, memberAnswer, error) {
	ctx, noRecord := directory.WithNoRecord(ctx)
	sp, err := sphereOf(ctx, dir, who) // the token's group claim counts for the sphere only (ADR-043 point 8)
	if err != nil {
		return sp, memberAnswer{}, fmt.Errorf("%w: sphere: %v", token.ErrDirectory, err)
	}
	answerable, err := dir.Answerable(ctx, who.Sub)
	if err != nil {
		return sp, memberAnswer{}, fmt.Errorf("%w: answerable homes: %v", token.ErrDirectory, err)
	}
	var ans memberAnswer
	ans.homes, ans.exp, ans.until = answerRight(inSphere(answerable, sp.Homes), now)
	ans.noRecord = noRecord.Homes()
	return sp, ans, nil
}

// inSphere is the answerable homes that are also the sphere's (#1341): a member answers only where
// she reads.
func inSphere(answerable, sphere []string) []string {
	return slices.DeleteFunc(slices.Clone(answerable), func(h string) bool { return !slices.Contains(sphere, h) })
}

// memberPermissions: publish only the login's own confirmation subject (RT-6.34), for each home
// of the answer right the answer subject with its own anchor (#1341), for each own agent in a
// home the member owns its two role wishes (RT-6.70 step 2, as an operator's), and the chat link
// request of this login under the person's anchor (#796: members are the console's main readers,
// the bridge checks the anchor against the home's owner and members); no remark, which the console
// offers no member yet; subscribe only on the login's deliver subjects (the denies come with
// memberConsumers). No trust subject, no JetStream API, no wildcard.
func memberPermissions(bus, tok, login string, ans memberAnswer, wish wishRight, req string) natsjwt.Permissions {
	var p natsjwt.Permissions
	p.Pub.Allow.Add(notices.ConfirmSubject(tok, login))
	allowEach(&p.Pub.Allow, ans.homes, func(h string) string { return AnswerSubject(bus, h, tok) })
	allowWishes(&p.Pub.Allow, wish, tok)
	if req != "" {
		p.Pub.Allow.Add(req + ".chatlinks." + tok + "." + login)
	}
	p.Sub.Allow.Add(DeliverPrefix + "." + consumers.PersonDeliverToken + "." + login + ".>")
	return p
}
