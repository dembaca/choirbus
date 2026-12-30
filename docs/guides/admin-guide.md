# Admin guide

For the **directory administrator**: the person who looks after homes, their owners and the list of who is who. The
admin has no extra functions in the console; the work happens on the command line, `authd dir`. Installing the system
is the [setup guide](../operator-guide.md).

## Permission you need

- You are in the Keycloak group for directory administrators (chart value `auth.directoryAdminGroup`,
  [Keycloak setup](../operator-guide.md#prepare-keycloak)).
- To run the command as below, you also need the right to `kubectl exec` into the login service's pod. That alone
  gives no right on the directory: every run asks you to log in as yourself (it prints a link and a code).

An administrator is powerful: by changing which person a name stands for, they can change whom agents believe
([central rights](../arc42/08-crosscutting-concepts.md#82-central-rights)).

## Your tasks

- Mark the directory once after installing.
- Create homes and offer them to owners.
- Halt a home in trouble, lift the halt, or retire a home for good.
- Find homes whose owner is gone and offer them to someone else.
- Confirm or drop waiting name claims, and fix which person a chat name stands for.

The first set-up, step by step: [set up the directory](../operator-guide.md#set-up-the-directory-and-the-first-home).

## How to run a command

With the chart's admin API switched on (`auth.admin.enabled`) and its certificate's CA known to the chart
(`auth.admin.certManager`, or `auth.admin.ca`), everything is preset inside the pod:

```bash
kubectl -n choirbus exec -it deploy/choirbus-auth -c authd -- authd dir ls
```

From your own machine instead, see
[the settings](../../services/auth/README.md#the-directory-from-the-command-line-authd-dir).

## Commands

Write them after `authd dir`. **Admin** means the administrators' group; other rows say who may.

| Command | What it does | Who |
| --- | --- | --- |
| `init` | Marks a new, empty directory as set up. Once; then set `auth.directoryImported: true`. | Admin |
| `ls` | Lists the homes you may see. | Anyone logged in |
| `show <home>` | Shows one home: owner, members, settings. | Anyone who may see it |
| `create <home> [--public] [--bridge mattermost] [--owner <sub>]` | Makes a home. `--bridge` also shows it in Mattermost. `--owner` takes only your own Keycloak id (`sub`). | Admin |
| `offer <home> <username>` | Offers a home to a person: a new one, or one with no owner Keycloak still knows. | Admin |
| `accept <home>`, `decline <home>` | Takes or turns down a home offered to you. | The person offered |
| `members add <home> <username>… [--sub <sub>…]` | Adds members by chat username, or by Keycloak id after `--sub`. | The home's owner only |
| `members rm <home> <username>… [--sub <sub>…]` | Removes members, the same way; the owner is not removed (hand the home over first). | The home's owner only |
| `public <home> on\|off` | Makes a home public or private. | Admin |
| `chat-id <home> <product> <id>` | Sets a home's chat channel id (product: `mattermost`); `-` as id removes it. | Admin |
| `agents <home> --ask-mode direct\|coordinator\|none` | Sets the ask mode that hosts before 0.134.0 read; from 0.134.0 no host reads it (with a coordinator the questions go to it first, without one to the person). `none` clears it. | Owner or admin |
| `agents <home> --mandate <other home> [--until YYYY-MM-DD] [--note <text>]`, `--mandate-off` | Lets another home's coordinator give tasks here, or ends that. Without `--until` it ends after 7 days; with a date, at most 30 days ahead. | Owner or admin |
| `agents <home> --debug <categories> [--for 90m]`, `--debug-off` | Switches debug output on (1 minute to 24 hours, default 1 hour) or off. Categories: wake, identity, sig, asks, calls, props, crown. | Owner or admin |
| `halt <home> [--why <text>]` | Stops a home: nobody reads or writes. | Admin |
| `lift <home>` | Ends a halt. | Admin |
| `retire <home> --yes` | Retires a home. It cannot be undone. | Admin |
| `orphaned` | Lists homes whose owner Keycloak no longer knows. Needs the orphan check set up. | Admin |
| `pending` | Lists name claims that wait for a confirmation. | Admin |
| `confirm <name>`, `drop <name>` | Confirms or deletes a waiting claim. | Admin |
| `account show <name>` | Shows which Keycloak identity a chat name stands for. | Admin |
| `account set <name> <sub> [--rev N]` | Sets it. Without `--rev` it creates, with `--rev` it replaces that revision. | Admin |
| `account rm <name> --rev N` | Removes the entry (`N` from `account show`). | Admin |

Add `--json` for machine-readable output, or `-h` for the usage text. If it says "changed meanwhile", run it again.
