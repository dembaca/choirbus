# The console in a real browser (#1810)

A trial run: on a fresh local stack ([`dev/compose`](../README.md), the plain profile) carol signs in at the
operator console through Keycloak's form in headless Chromium, adds her first passkey with a virtual
authenticator, and the page is saved as one screenshot.

**It runs only on a GitHub Actions runner.** `run.sh` and the tests refuse to start anywhere else: the script
seeds and throws away the default stack, and a browser does not start in the sandboxes agents run in.
[`browser.yml`](../../../.github/workflows/browser.yml) calls it for a push to `test/1810-browser` and uploads
the screenshots; everything that may change is here, not in the workflow.

| File | What it is |
| --- | --- |
| `run.sh` | installs Chromium, seeds the stack, runs the test, throws the stack away also after a failure; prints how long each phase took and the memory in use once |
| `browser_*.py` | the tests; no other pytest run collects files of that name (`pytest.ini`) |
| `conftest.py` | the fixtures: `page`, `new_context(width=…)`, `home(person)`, `screenshot(page, name)` |
| `steps.py` | signing in, the virtual authenticator (one per page, a pop-up needs its own), a person's home |
| `compose.runner.yml` | laid over `compose.yml`: the bus's services run as the runner's user, who owns `secrets/` |
| `logcheck.py`, `scrub.py` | what may reach the job log (below) |

Collecting is fine anywhere, from the repository's root:

```bash
uv run --directory mcp --locked --with playwright==1.66.1 \
  pytest -c "$PWD/dev/compose/browser/pytest.ini" --rootdir "$PWD/dev/compose/browser" \
  "$PWD/dev/compose/browser" --collect-only
```

## What the public may see

The repository, its job logs and its artifacts are public.

- **The artifact** holds `screenshots/*.png` and nothing else: no trace, video or page source.
  `steps.screenshot` takes only pages of the console without a password field.
- **The job log.** What `seed.sh`, the tests and the containers say goes to files. `logcheck.py` prints a file
  only when it finds none of the stack's own secrets in it (`.env`, `secrets/`) and nothing in the form of one
  made while the stack ran (a JWT, a bearer or cookie header, NATS credentials, a login's `code=` or `state=`, a
  long random word); else it prints that the file was withheld and which kinds it found. It fails closed. A
  Mattermost id has the form of a Mattermost token, so Mattermost's log is as good as always withheld.
- **A test's error** loses what was typed into a field and the query of every address first (`scrub.py`).

The containers' logs are shown only after a failure. The tests of all this need no stack:
[`tests/hooks/test_browser_logcheck.py`](../../../tests/hooks/test_browser_logcheck.py).

## When the sign-in fails

Keycloak runs on plain http at `127.0.0.1` and marks its cookies `Secure`. Should Chromium drop them, the test
ends with `KEYCLOAK'S SECURE COOKIES OVER HTTP WERE NOT KEPT`, what Keycloak said and the names of the cookies the
browser holds.
