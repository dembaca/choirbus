# The Helm chart

The chart installs the central services of a Choirbus installation
([ADR-033](../../docs/arc42/09-architecture-decisions.md#adr-033-a-helm-chart-for-the-central-components)).
How to install, update and run it is the [operator guide](../../docs/operator-guide.md); this page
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
