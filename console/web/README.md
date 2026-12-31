# The operator console's browser app, "Choirbus" (ADR-015)

The browser app of the operator console
([ADR-015](../../docs/arc42/09-architecture-decisions.md#adr-015-operator-web-console)):
React with TypeScript on Vite, as [`site/`](../../site) already is, served by the
console server ([`../server`](../server)) in its image. It reads the bus as the
logged-in person and writes only what ADR-015 point 1 names; what it shows is
[RT-6.43](../../docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator).

This file keeps what belongs to the folder alone: how to build, run and test
it, its settings and its mock, and the few details only this folder fixes.

## Run

```bash
npm install
npm run dev        # the mock bus at http://localhost:5173
npm run typecheck  # tsc --noEmit
npm test           # vitest
npm run build      # vite build → dist/
```

CI builds it like `site/`: `npm ci && npm run typecheck && npm test && npm run build`
(the `console` job in `.github/workflows/checks.yml`). The image build writes
`dist/build.json` beside `index.html` (`scripts/build-info.mjs`, from the build
arguments `VERSION` and `REVISION`) for the server to serve: see
[the server's build version](../server/README.md#the-build-version).

## Settings

`VITE_CB_CONSOLE_API` is the API base path (`""` to serve the API beside the
built app, or a path like `/api` in front of it) — never a cross-origin URL:
the login's session cookie is same-origin, and the console answers no
cross-origin request (ADR-015 point 4). A 401 sends the page to the server's own
`/login` once per page load and sends no further request (`src/api/http.ts`;
RT-6.43 step 1). Without a base, a development run uses the mock; the built app
asks the server that serves it. The old `VITE_CONSOLE_API` is refused by the
build, not ignored ([docs/env-names.md](../../docs/env-names.md)).

For development against a console server on `127.0.0.1`, uncomment the
`server.proxy` line in `vite.config.ts` and set `VITE_CB_CONSOLE_API=""`.

## The mock in development

`src/api/mock.ts` serves the API of ADR-015 point 10 behind the same
`ConsoleApi` interface the real server implements, out of data shaped like the
bus's and changing on its own, so the agents list visibly lives without a
backend. `?own=set` (`ended`, `elsewhere`, `reading`, `unread`;
`src/api/mockOwn.ts`) shows the Manage page's signed settings in each state they
can be read back in. It is development only: the production build takes the
server, and carries neither the mock nor its sample data. The mock's operator is
a stand-in — what a person may see is the login service's rule, never this
interface's (ADR-015 point 2).

## The look

ADR-015 point 3 has the design; this folder keeps how it is built. Every colour
is a token in `src/app.css`, and `src/contrast.test.ts` pins the tokens' text
contrast at 4.5:1. The fonts are self-hosted (`src/fonts/`, OFL) and hashed into
`/assets/` by the build, so no font host is called. Light by default; dark
follows `prefers-color-scheme` until the top bar's sun/moon toggle picks one,
which this browser keeps (`src/theme.ts`). `prefers-reduced-motion` turns
transitions off. The Stats charts are drawn by hand: no chart library.

## Sizes and storage only this file states

Under 900 px the panel "At a glance" sits above the list and starts folded; the
graph strip is 400 to 460 px wide and the full width under 900 px.

What this browser keeps, under the operator's name: the choices ADR-015 points 6
and 8 keep per person and whether the graph strip is open (`src/prefs.ts`), and
the read positions (`src/reads.ts`). A storage that refuses is no error: then
nothing is remembered, and the console still works.

## The words the server's test quotes

`src/ui/agents.ts` holds two sentences, and
`console/server/tests/test_wire_contract.py` holds this file to them word for
word, as the CHANGELOG and ADR-015's stage 1 plan do:

"No per-agent numbers for agents of other owners. Rows are of own or trusted
agents running now: one has no row until its first STATS part arrives, and
loses it when it goes offline."

The list itself does not print them; of a single agent the detail says only what
is missing: "No numbers yet" where the card states a context or a last post,
else "No numbers yet, or not yours to see", and an offline one has no "Today"
block ([the stage 1 plan](../../docs/adr-records/adr-015-stage-1-plan.md)).
