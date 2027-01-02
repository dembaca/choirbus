# The Helm chart

The chart installs the central services of a Choirbus installation
([ADR-033](../../docs/arc42/09-architecture-decisions.md#adr-033-a-helm-chart-for-the-central-components)).
How to install, update and run it is the [setup guide](../../docs/operator-guide.md); this page
is for installing from a checkout and for trying the chart on a throwaway cluster.

## A lab or a pre-release installation

A release from 0.124.0 on has its images and its chart ([installing with the chart](../../docs/operator-guide.md#install-with-the-chart)); this section is
for an installation that runs a release branch or `main`, or a release before 0.124.0, where no
image has the tag's version and the builds on `main` exist only for a service whose own paths
changed. Install the chart from the repository's directory, at the signed tag or at a release
branch, and name the images of the builds on `main`: the digests are in
each build's job summary, or `docker buildx imagetools inspect ghcr.io/dembaca/choirbus-auth:main`
(`choirbus-bridge`, `choirbus-console` alike):

```bash
helm install choirbus ./deploy/helm/choirbus -f lab-values.yaml \
  --set auth.image.digest=sha256:<auth> --set bridge.image.digest=sha256:<bridge> \
  --set console.image.digest=sha256:<console> \
  --set 'imagePullSecrets[0].name=ghcr-pull'
```

The images of `main` carry `ci-<short sha>` as their version, not the release's; the pull secret
is a Secret of type `kubernetes.io/dockerconfigjson` for GHCR until the owner makes the packages
public. The lab's values set `secretMounts.initImage` and `nats.reloader.image` like any other.

## Trying the chart locally

`deploy/helm/smoke.sh` installs the chart on a throwaway [kind](https://kind.sigs.k8s.io/)
cluster and checks that it comes up. It needs Docker, `kind`, `kubectl`, `helm`, `openssl`,
`curl` and Go (for `nk`, built once); nothing is installed on the machine beyond the cluster
`choirbus-smoke` and one registry container `choirbus-smoke-registry`.

```bash
deploy/helm/smoke.sh          # up, install, wait, helm test (when the chart has tests), down
deploy/helm/smoke.sh --keep   # leave the cluster for a look: kubectl --context kind-choirbus-smoke
deploy/helm/smoke.sh --down   # throw the cluster and the registry away
```

It builds the login service and the bridge from the checkout and pushes them, with the helper
images (shell, reloader, `nats` client), into the local registry, so that the chart's
`name@sha256:...` form resolves; makes the keys, a CA and a certificate that names the NATS
service; installs the chart with the bundled NATS; and stands in for Keycloak and Mattermost
with one static web server (the services need their addresses to start, so no login works and
no chat is bridged). It waits for the login service and NATS, and for the bridge when the
chart's NATS configuration lets the login service make the bridge's buckets (0.120.0). The
console is off in the chart by default and not part of it. It proves that the manifests,
the secret mounts, the TLS settings and the auth callout work together on a real cluster; it
does not prove a login, Keycloak or Mattermost. A CI job for it has to be added by the
repository's owner (a workflow change): one job on the release branch's checks, with `kind`
from a pinned action, running `deploy/helm/smoke.sh`.

## More than one NATS node (preview, #1253)

`nats.replicas` is `1` (the default: the render is what it always was), `3` or `5`; any other
number stops the render. Above 1 the chart renders a NATS cluster: the same configuration on every
node, `server_name` from the pod's name, a `cluster {}` block with the routes
`nats://<release>-nats-{0..N-1}.<release>-nats-headless:6222`, port 6222 on the headless Service
only (never on the Service agents dial, nor the external one), a network policy rule that lets the
NATS pods reach each other on 6222 and nobody else, a PodDisruptionBudget (`maxUnavailable: 1`), a
soft pod anti-affinity (one node each when the cluster has the room), and
`CB_AUTH_JS_REPLICAS` on the login service (from `nats.replicas`; the setting takes 1, 3 or 5).
The readiness probe asks `/healthz?js-enabled-only=true`: a node is ready when its JetStream runs,
not when the cluster has a leader, or the first node would never be ready alone and the ordered
start would stop there. Above 1 the render stops until three values answer three guards:

| Guard | Value | Why |
|---|---|---|
| The routes' certificate | `nats.cluster.tls.secretName` | Whoever can open a route joins as a server and sees everything, so the routes use mutual TLS (`verify: true`). An existing Secret of its own with `ca.crt`, `tls.crt` and `tls.key`: one certificate for every node, from a CA only the cluster trusts, with the SANs `*.<release>-nats-headless` and `*.<release>-nats-headless.<namespace>.svc` (the routes name the pods by `<pod>.<release>-nats-headless`) and both key usages, `serverAuth` and `clientAuth` (a node is the server and the client of a route). The chart does not make it. |
| Not released | `nats.clusterPreview: true` | A person's answer is confirmed stored only once ADR-046 is built in the console and the bridge; the lab says it accepts that. |
| One node to three | `nats.cluster.backupDone: true` | A cluster does not adopt a single node's data: a node started on a standalone's store directory shows no streams, **and deletes that volume's streams about 30 s after the cluster has a meta leader** (measured, nats-server 2.15.4), so the old volume is never attached to the new nodes. `true` says: this release is **new** (a new name, new volumes) and the old release's streams are backed up and will be restored into it (steps 1 to 7 of the guide); never set it for a release that runs on a volume of its own already. Back up the old release and restore into a new one first ([scale NATS from one node to three](../../docs/operator-guide.md#scale-nats-from-one-node-to-three)). |

Three nodes protect what is stored, not what is sent while a new leader is elected: a post sent in those seconds can be lost without an error (the sender's echo check reports it for a post to the home; direct messages, reactions and an answer from the console or the bridge are not confirmed until ADR-046 is built).

A guard answers only to the value `true` (`--set-string nats.clusterPreview=false` stops the render). The cluster block has `no_advertise: true`, so clients are not told every pod's IP.

**An existing release is never changed in place between one node and more,** in either direction (a single server refuses streams with three copies): the chart reads the release's StatefulSet with `lookup` and stops the render when its `replicas` is 1 and `nats.replicas` is more, or the other way; a StatefulSet at 0 counts as what its claim template's label says (a cluster's at 0 does not come back as one node, a single node's not as a cluster), and where there is no StatefulSet an old claim `data-<release>-nats-0` decides, but only when a cluster is asked for (a single node's claim is refused; a one-node install looks up no claim and refuses nothing: delete a cluster's leftover claim before it). Where `lookup` answers nothing (`helm template`, and GitOps tools that render without the cluster) nothing is refused, so the guide's way, a new release, is yours to keep. A new release for the restore runs with `auth.paused: true` (no login service pod) until the streams are restored.

**Port 6222.** With `networkPolicy.enabled: false` only the mutual TLS protects the route port: any pod that reaches 6222 can try to open a route, and the certificate check is the only gate. Keep the network policy on for a cluster.

**Start and claims.** A cluster renders `podManagementPolicy: Parallel` (with the default ordered start and `minReadySeconds`, each pod would start 30 s after the previous one is ready, and a fresh cluster would form late); a one-node render has neither, since both fields cannot change on an existing StatefulSet. A cluster's claim template carries the label `choirbus.io/nats-cluster: "true"`. Where `lookup` can see the cluster (not under `helm template`), the render refuses a cluster when a claim `data-<release>-nats-0` without that label exists (an old single node's volume would be attached to a cluster node and its streams deleted after about 30 s), and when a StatefulSet scaled to 0 has no labelled claim template. **Never reuse the name of the old release while its claim exists** (`helm uninstall` keeps it): install the cluster under a new name.

**Kubernetes 1.34 or newer.** A cluster's pods start in parallel (`podManagementPolicy: Parallel`), and on Kubernetes up to 1.33 the rolling update then waits only for readiness: `minReadySeconds` counts only from 1.34, so the promised 30 s are missing and a stream can lose its majority during a rollout. A cluster render stops on an older version (`semverCompare "<1.34-0"` on the cluster's version); under `helm template` say it with `--kube-version 1.34.0` (a Helm release whose default is older), also for `helm lint`. A one-node render asks for no version.

**Rolling updates.** `nats.cluster.minReadySeconds` (30 by default; an explicit 0 is 0) is the StatefulSet's `minReadySeconds`: the next node restarts only that long after the previous one is ready, because the readiness probe (`/healthz?js-enabled-only=true`) is green before a node has caught up. It does **not** cover a node that needs longer to catch up: check `nats server report jetstream` (or `/healthz` on each node) before the next update.

`ci/cluster-values.yaml` answers the guards for `helm lint` (with `--kube-version 1.34.0`); the steps and the checks of the
move are in the [setup guide](../../docs/operator-guide.md#scale-nats-from-one-node-to-three), the
design in [the deployment view](../../docs/arc42/07-deployment-view.md).
