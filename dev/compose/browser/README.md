# The console in a real browser (#1810)

On a fresh local stack ([`dev/compose`](../README.md), the plain profile) a person signs in at the operator console
through Keycloak's form in headless Chromium and works there with a passkey of a virtual authenticator, while a real
MCP server is their agent on the bus.

| Test | What it proves | What it does not |
| --- | --- | --- |
| `browser_passkey.py` | carol signs in and adds her first passkey | |
| `browser_bus_restart.py` | the bus stopped under an open page and started again (#1810): what the page had stays on it, one notice says that it reads nothing, and the page reads again by itself, with no reload and no second sign-in, the person's agent listed again | that an answer sent while the bus was away arrives; any other service's restart; an outage this console ends by itself: a login it ends says "Sign in again" instead |
| `browser_coordinator.py` | While no agent of carol's runs in her home, the home says so and the switch's "Save with passkey" is off; once one runs, it is free without a reload (#1812). "No coordinator" signed with the passkey: the agent's host checks the signature and has no crown, the switch stands after a reload and also without the browser's own memory of it, read back from her signed record; then back. "Accept tasks from" another home signed with the passkey (#1383, RT-6.26): the host counts carol's own signed record, not the login service's entry, the choice stands after a reload, and her signed end ends it at the host | how the switch looks; the 180 days' end; that a task of the other home's coordinator then arrives; a mandate's end by its date; what the page says when only one of its two steps goes through |
| `browser_closing_a_home.py` | one home closed on the open page: the next ask in the other home can be answered within 45 s, with no new credential, login or page load (#1803) | other people's open consoles |
| `browser_full_card.py` | "go" is held back while the ask's class is not known and "no-go" is not (#1771); then a signed "go" reaches the agent | why a card would be late: the test puts `class_pending` into the server's answer itself, so that half checks the page alone |
| `browser_sign_settings.py` | alice, who never had a passkey, saves "Accept foreign requests from" and "Accept tasks from" unsigned; her first passkey signs both through "Sign 2 settings", one signature each; her agent's host first counts the unsigned records, then the signed ones; nothing is "not signed" after a reload (RT-6.64). "Later" in that dialog holds for the one tab (#1810): a no in it signs nothing, the two settings stay due, a second tab of hers neither shows the dialog by itself nor has them signed, and its own "Sign" opens the same two rows | a gesture cancelled on the way, a login older than ten minutes, what a followed task or a held request then does |
| `browser_removing_a_passkey.py` | dana replaces her passkeys (#1768, RT-6.55 step 5). The dialog opens with the focus on "Cancel" and shows what ends. After a refused send the passkey stays. "Sign with … & remove": the other passkey is asked for at the click, before any request, and signs once; a second page of hers that wants to remove the same passkey waits in the browser's own lock meanwhile and is closed there; the page that signed removes the passkey once, and the agent's host counts the setting under the new key, with its old end. With no agent in any home of hers the dialog says before the click that the coordinator switch is not signed again, and offers to sign the foreign requests' setting, which waits in her home for an agent (#1902); she takes "Remove only", and after it the box of the default settings speaks of no signature; the home's row says "No coordinator: passkey removed" beside a "Sign" that is off, and neither side of the two switches is pressed, since nothing can be read back | why the bus would refuse: the test makes that refusal up in the browser, so that part proves the page alone; that a browser would refuse a late prompt (Safari does, Chromium does not); what the page that waited does once it has the lock; that a setting signed again waits in a home without an agent until one comes; the last passkey; signed approvals and "Accept tasks from" |
| `browser_roles.py` | frank's two agents in his home (#1643, RT-6.70). "Designated Reviewers: Yes" is one signature, and both hosts say `reviewers: designated`; the dialog before a passkey's removal names what would end. The "Reviewer" button appears on a card by the hosts' word alone. A click there makes the role pending; the coordinator gets the wish and assigns; the second agent's host takes the role and the card shows it active; another click ends it (`ending`). "Coordinator" on the same card: the crown moves to that agent, and it reviews no more. dana, a member of the home, sees both symbols, no button and no switch. "Designated Reviewers: No": both hosts say so and the "Reviewer" button is gone | that a model answers a wish: the test makes the coordinator's calls (below); a home without a coordinator; a wish declined, lapsed or run out; the end of the 8 hours; another person's agent; how the symbols look |
| `browser_two_browsers.py` | bob in two browsers (#1595, RT-6.52 step 1f). A setting signed in the first shows in a second one that never kept it; what the second changes, the first takes over without a reload, and its next signature keeps the change, at the agent's host too. In the other test a refused gesture signs and sends nothing and the setting can be signed after it; once the passkey that signed is removed with "Remove only", both browsers say "Passkey removed" in the default settings, where no level can be picked; the first one, which has the setting, offers "Sign", the second one "Start over", and there the new passkey signs again | why a read would fail: the test aborts the page's own request, so "Could not be read" and "Try again" are proven of the page alone; a person's own Cancel: the authenticator refuses in their place; that a single home's own level is locked too |
| `browser_permission_prompt.py` | frank's agent, as Claude Code its host, opens a permission prompt: his page shows it in "Permission prompts", "Allow" signs once with his passkey and the row says "Allowed", the host's own verdict says the same; a no needs no passkey and the host gets the no (#1380, RT-6.13) | what a prompt looks like in his direct messages; a subagent's call; an answer that loses the race with the terminal; what a login older than the proof's window may answer |
| `browser_ninth_sign_in.py` | dana's ninth login at once: the login service refuses it at its callout, after Keycloak signed her in, so the sign-in itself works and only the console's reading is refused — one notice, no blank page — while the eight it holds keep reading | what she sees when the console closes her own oldest login (that cap is below the service's); a login refused for another reason; the way back once the eight have ended |
| `browser_pictures.py` | every view opens with its content, for bob, an operator; a picture of each at 1280 and 390 px, light and dark, and of the tab "Vibe" under "Add agent" (#1905) with a made-up address in the place of the join link | that a picture looks right: a person looks at them |

The tests share one stack and depend on no order: each makes its own homes and agents, and those that need a passkey
begin with an empty key list, which is emptied again after them (`no_passkeys`). Two are exceptions, each with a person of its own, and
run once per stack (`browser_roles.py` has frank for the bound of logins below, not for an order). `browser_sign_settings.py`: only a person who never had a passkey can leave a setting unsigned, so alice
belongs to it. `browser_removing_a_passkey.py`: after a key list was emptied no new key counts for approvals, and the dialog
has other ways out, so dana belongs to it. Two files have a stack of their own instead: `browser_ninth_sign_in.py`
fills a person's eight logins, which count for a quarter of an hour after they end, and `browser_bus_restart.py` takes
the bus away (`docker compose stop nats`, and `start` again, also after a failure). `run.sh browser-alone` runs those
two on their own stack, one after the other; without a part, `run.sh` runs the others and ignores them. Three things of
the services show in them:

- **A home made right after the bridge's start** may get no asks until another home comes (`first_home` in
  `conftest.py` says why, #1882): the run makes one home that nobody uses first. That steps round the gap, no test covers it.
- **The login service takes ten requests of a person at once, then two a second**, the page's and the test's alike.
  A test waits `REFILL_MS` where a click right after a page load would be refused with a 429 (#1883).
- **The login service holds eight logins of a person at once**, an ended one for 15 minutes more. Counted from the code,
  carol's tests and bob's come to about seven each: a further test that signs in as one of them may be the ninth. dana's test makes two, or three when it takes over
  five minutes; its two pages share one. frank's test makes about two of his and two of dana's.

**Who carries out a wish** (RT-6.70, read in the code for `browser_roles.py`). A wish is a request: it moves no role by itself.

- **"Reviewer" in a home with a coordinator: the agent that wears the crown must act.** Its host hands it the wish once, as
  the event `role_wish` (`roleholder._tell_wishes`), and does nothing more. The agent answers with
  `coordinator(action="reviewer", agent=<bus name>, state="on" | "end")` or `coordinator(action="decline", agent=…, why=…)`.
  The rest needs no model: its host writes the role record, the wished agent's host takes the role from it and says so in
  its presence, and its agent gets the event `role` (`active`, `ending`, `ended`).
- **"Coordinator": the agent that wears the crown must act too**, by an ordinary handover: the other's
  `coordinator(action="take")`, then its own `coordinator(action="release", to=<bus name>)`. `decline` works here as well.
- **Hosts alone, without a model, in three cases.** "Designated Coordinator: No": the wished agent's own host takes a
  "Reviewer" wish (`reviewhost.by_wish`). The coordinator that was there at the wish is gone: the claims ahead of the wished
  agent step aside once (`roleholder.step_aside_for`). The coordinator is another person's agent: its host declines each wish.
- **The switches need no model**: "Designated Reviewers: No" has the hosts end the roles, "Designated Coordinator: No" the crown.

An agent of these tests is scripted (`agents.py`) and answers nothing by itself. So the test waits for `role_wish` at the
coordinator (`BusAgent.event`) and makes those calls in its place.

**Known limits**, beside the table's right column:

- `browser_closing_a_home.py` waits 12 s after closing the home, so that the login service has ended its readers,
  before the agent asks: what an ask meets in those seconds is not covered. "Can be answered" means there only that
  "go" is offered; the test sends no answer to that ask.
- `browser_bus_restart.py` keeps the bus away for up to a minute before it starts it again, well past the page's own ten
  seconds: an outage shorter than those is not covered, and in them the page says nothing by design. The login's renewal
  while the bus is away is not covered either, nor any service but the bus.
- `browser_pictures.py` opens each view by its address, not by the console's own buttons.

**What fails a test beside its own steps** (`watch.py`): an uncaught error of a page, and any answer of the console's
from 400 on, but for two. A 429 is allowed until #1883 is fixed, and the log says how many there were. A 403 `refused`
of `POST /v1/trust/send` is allowed for a home the tests did not make: the page sends a setting to every home of the
person and passes over one without an agent of theirs. `browser_two_browsers.py` alone says `agents_only_in(home)`: for
bob's homes of other tests, whose agents ended with them, it is allowed then too, never for the home of its own agent.
`browser_removing_a_passkey.py` alone says `one_refusal_in(home)`: the one refusal it makes up itself; a second is a fault.

**A test that hangs** ends by its own limit (`pytest.ini`), with its picture and its teardown, and what the others said
is still printed. No test begins so late that `run.sh`'s limit for all of them could strike first (`conftest.py`).

**It runs only on a GitHub Actions runner.** `run.sh` and the tests refuse to start anywhere else: the script
seeds and throws away the default stack, and a browser does not start in the sandboxes agents run in.
[`browser.yml`](../../../.github/workflows/browser.yml) calls it once a night on `dev`, by hand
(`gh workflow run browser.yml --ref <branch>`) and for a push to `test/1810-browser`, and uploads the screenshots; everything that may change is here, not in the workflow.

| File | What it is |
| --- | --- |
| `install.sh` | downloads Chromium, with a second try, and shows that it starts |
| `run.sh` | calls it, seeds the stack, runs the tests, throws the stack away also after a failure; prints how long each phase took and the memory in use once |
| `browser_*.py` | the tests; no other pytest run collects files of that name (`pytest.ini`) |
| `conftest.py` | the fixtures: `page`, `new_context(width=…)`, `home(person)`, `no_passkeys(person)`, `member(owner, home, person)`, `agent(person, home, **settings)`, `agent_pair(person, home)` (two at once), `agents_only_in(home)`, `one_refusal_in(home)`, `screenshot(page, name)` |
| `steps.py` | signing in, the virtual authenticator (one per page, a pop-up needs its own; `share_with` puts its passkeys into another one), a person's home and keys, and every selector of a console page, by role and label |
| `agents.py` | an agent on the bus: the smoke test's `Agent` in a thread of its own; its files stay out of `secrets/`, its server's log is never shown; `move(home)` starts it anew in another home, `event(kind)` waits for one of its events; `coordinator_and_other(pair)` says which of two wears the crown |
| `watch.py` | what the browser saw go wrong beside a test's steps (above) |
| `compose.runner.yml` | laid over `compose.yml`: the bus's services run as the runner's user, who owns `secrets/` |
| `logcheck.py`, `scrub.py`, `logfields.py`, `pictures.py` | what may reach the job log and the artifact (below) |

Collecting is fine anywhere, from the repository's root:

```bash
uv run --directory mcp --locked --with playwright==1.66.1 \
  pytest -c "$PWD/dev/compose/browser/pytest.ini" --rootdir "$PWD/dev/compose/browser" \
  "$PWD/dev/compose/browser" --collect-only
```

## What the public may see

The repository, its job logs and its artifacts are public.

- **The artifact** holds `screenshots/*.png` and nothing else: no trace, video or page source.
  Only a page at the console's address without a password field is pictured, and none where the address, the text or a
  field that shows has what `logcheck.py` looks for, a login link or a code (`pictures.py`), looked at before and after the
  picture. In doubt there is no picture: `steps.screenshot` then fails the test and names the kind. A failed test
  leaves a picture of each page it had open, `failure-<test>-<n>.png`, or a line in the log that says why there is none.
- **The job log.** What `seed.sh`, the tests and the containers say goes to files. `logcheck.py` prints a file
  only when it finds none of the stack's own secrets in it (`.env`, `secrets/`) and nothing in the form of one
  made while the stack ran (a JWT, a bearer or cookie header, NATS credentials, a login's `code=` or `state=`, a
  device login's code, a long random word); else it prints that the file was withheld and which kinds it found. It fails
  closed, also on a file that is not UTF-8 throughout. A Mattermost id has the form of a Mattermost token, so a text
  that names one is withheld; of the containers' logs, Mattermost's included, only the fields below are looked at.
- **A test's error** loses what was typed into a field and the query of every address first (`scrub.py`).
  What an agent's host said loses the ids of people, chats, keys and posts too (`no_ids`).

The containers' logs are shown only after a failure, and no service's log ever as free text: of each line the time, the
level and, for the login service, the `event` (`logfields.py`), before `logcheck.py` checks what is left. Of lines in
another form, and of every service `logfields.py` has no form for (the two Caddy proxies `loopback` and `gateway`, and
any added later), only the number is told; Keycloak and the console log plain text here, so theirs are counted too. The
tests of all this need no stack: [`test_browser_watch.py`](../../../tests/hooks/test_browser_watch.py),
[`test_browser_logcheck.py`](../../../tests/hooks/test_browser_logcheck.py) and
[`test_browser_failure_output.py`](../../../tests/hooks/test_browser_failure_output.py).

## When the sign-in fails

Keycloak runs on plain http at `127.0.0.1` and marks its cookies `Secure`. Should Chromium drop them, the test
ends with `KEYCLOAK'S SECURE COOKIES OVER HTTP WERE NOT KEPT`, what Keycloak said and the names of the cookies the
browser holds.
