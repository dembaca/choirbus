{{/* The name every object of a component carries. */}}
{{- define "choirbus.name" -}}
{{- printf "%s-%s" .root.Release.Name .component | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
The bundled NATS's in-cluster address, the default of the services' natsUrl: empty without the
bundled NATS. When its cert-manager certificate leaves the in-cluster names out
(nats.tls.certManager.internalNames: false, #1159), the services still dial the Service, by its
full name, and check the certificate against choirbus.natsTlsName.
*/}}
{{- define "choirbus.natsDefaultUrl" -}}
{{- $n := .Values.nats -}}
{{- if $n.bundled -}}
{{- if or (not $n.tls.certManager.enabled) $n.tls.certManager.internalNames -}}
{{- printf "tls://%s-nats:4222" .Release.Name -}}
{{- else -}}
{{- printf "tls://%s-nats.%s.svc:4222" .Release.Name .Release.Namespace -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
The default of tests.natsUrl: the bundled NATS's in-cluster address only where its certificate
names it. The nats CLI of the helm test pods has no TLS server name, so with
nats.tls.certManager.internalNames: false they need an address the certificate names.
*/}}
{{- define "choirbus.natsTestUrl" -}}
{{- $n := .Values.nats -}}
{{- if and $n.bundled (or (not $n.tls.certManager.enabled) $n.tls.certManager.internalNames) -}}
{{- printf "tls://%s-nats:4222" .Release.Name -}}
{{- end -}}
{{- end -}}

{{/*
The name a service checks the NATS server's certificate against (its CB_*_NATS_TLS_NAME); empty:
the URL's host. nats.tls.serverName where set; else, for a service on the default address, the
certificate's first dnsName when it leaves the in-cluster names out. Takes {root, url}, url
being the service's own natsUrl value.
*/}}
{{- define "choirbus.natsTlsName" -}}
{{- $n := .root.Values.nats -}}
{{- if $n.tls.serverName -}}
{{- $n.tls.serverName -}}
{{- else if and (not .url) $n.bundled $n.tls.certManager.enabled (not $n.tls.certManager.internalNames) -}}
{{- first $n.tls.certManager.dnsNames -}}
{{- end -}}
{{- end -}}

{{- define "choirbus.labels" -}}
app.kubernetes.io/name: choirbus-{{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end -}}

{{- define "choirbus.selector" -}}
app.kubernetes.io/name: choirbus-{{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end -}}

{{/*
A seed or key file a service reads: its Secret reference is copied by the init container
into the in-memory directory /run/choirbus (ADR-033, point 4). Takes a list of
dicts {file, ref}; renders the init container's script lines.
*/}}
{{- define "choirbus.copyScript" -}}
{{- range . }}
cp /in/{{ .file }} /out/{{ .file }} && chmod 0400 /out/{{ .file }}
{{- end }}
{{- end -}}

{{/* The projected volume sources for the same list. */}}
{{- define "choirbus.projectedSources" -}}
{{- range . }}
- secret:
    name: {{ required (printf "a Secret name for %s" .file) .ref.name | quote }}
    items:
      - key: {{ required (printf "a Secret key for %s" .file) .ref.key | quote }}
        path: {{ .file }}
{{- end }}
{{- end -}}

{{/* One environment variable of a service: a plain value, rendered only when it is set. */}}
{{- define "choirbus.env" -}}
{{- if . }}
{{- range $name, $value := . }}
- name: {{ $name | quote }}
  value: {{ $value | toString | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
An image reference the chart renders: pinned by digest, `...@sha256:` and 64 hex digits,
for every image the chart puts into a pod (the services, the init container, NATS and its
reloader, the test pods), so a tag that is pushed again cannot change what runs next to the
seeds. Takes {ref, path}; stops the render naming the value.
*/}}
{{- define "choirbus.pinned" -}}
{{- if not (regexMatch "^.+@sha256:[0-9a-f]{64}$" (toString .ref)) -}}
{{- fail (printf "%s: an image must be pinned by digest, ending in @sha256: and 64 hex digits; got %q" .path (toString .ref)) -}}
{{- end -}}
{{- .ref -}}
{{- end -}}

{{/*
The image of a component: repository@digest. A digest that is still the marker of the
pack step (publish.yml writes the real one, ADR-033 point 9) stops the render; any other
digest must be sha256 with 64 hex digits (choirbus.pinned).
*/}}
{{- define "choirbus.image" -}}
{{- if contains "@@" .digest -}}
{{- fail (printf "%s: the image digest is still a marker; set it (--set %s.image.digest=sha256:...) or install the published chart" .path .path) -}}
{{- end -}}
{{- include "choirbus.pinned" (dict "ref" (printf "%s@%s" .repository .digest) "path" (printf "%s.image" .path)) -}}
{{- end -}}

{{/*
extraEnv cannot set a name the chart owns, whether or not this run renders it: takes
{extra, owned, path}.
*/}}
{{- define "choirbus.guardExtra" -}}
{{- $owned := .owned -}}
{{- $path := .path -}}
{{- range $k, $_ := .extra }}
{{- if not (regexMatch "^[A-Za-z_][A-Za-z0-9_]*$" $k) }}{{ fail (printf "%s.extraEnv: %q is not an environment variable name" $path $k) }}{{ end }}
{{- if has $k $owned }}{{ fail (printf "%s.extraEnv: %s is set by the chart" $path $k) }}{{ end }}
{{- end }}
{{- end -}}

{{- define "choirbus.pullSecrets" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/*
A pod's labels: the chart's own, then the component's `podLabels`. A label the chart sets
(its selector's two among them) cannot be replaced: takes {c, extra, path}, and for another
object's labels `key`, the value's own name in the message (default podLabels).
*/}}
{{- define "choirbus.podLabels" -}}
{{- include "choirbus.labels" .c }}
{{- $path := .path }}
{{- $key := .key | default "podLabels" }}
{{- range $k, $v := .extra }}
{{- if has $k (list "app.kubernetes.io/name" "app.kubernetes.io/instance" "app.kubernetes.io/version" "app.kubernetes.io/managed-by" "helm.sh/chart") }}{{ fail (printf "%s.%s: %s is set by the chart" $path $key $k) }}{{ end }}
{{ $k | quote }}: {{ $v | toString | quote }}
{{- end }}
{{- end -}}

{{/*
A pod's annotations: the component's own (`checksum`, when given) and `podAnnotations`.
Takes {base, extra, path, comment}; renders nothing when both are empty.
*/}}
{{- define "choirbus.podAnnotations" -}}
{{- $all := deepCopy (.base | default dict) }}
{{- $path := .path }}
{{- range $k, $v := .extra }}
{{- if hasKey $all $k }}{{ fail (printf "%s.podAnnotations: %s is set by the chart" $path $k) }}{{ end }}
{{- $_ := set $all $k ($v | toString) }}
{{- end }}
{{- with $all -}}
annotations:
{{- if and $.comment $.base }}
  # {{ $.comment }}
{{- end }}
{{- toYaml $all | nindent 2 }}
{{- end }}
{{- end -}}

{{/*
A pod's own extra containers: each image is pinned by digest like every other image of the chart
(choirbus.pinned); the rest is the cluster's own. Takes {list, path}.
*/}}
{{- define "choirbus.extraContainers" -}}
{{- $path := .path }}
{{- range $i, $c := .list }}
{{- $_ := include "choirbus.pinned" (dict "ref" ($c.image | default "") "path" (printf "%s.extraContainers[%d].image" $path $i)) }}
{{- end }}
{{- toYaml .list }}
{{- end -}}

{{/*
What a component's pod takes beyond the chart's own: where it runs and how it resolves names
(hostAliases, dnsConfig, affinity, nodeSelector, tolerations). Takes the component's values;
renders nothing when none is set.
*/}}
{{- define "choirbus.podPlacement" -}}
{{- with .hostAliases }}
hostAliases: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .dnsConfig }}
dnsConfig: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .affinity }}
affinity: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .nodeSelector }}
nodeSelector: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .tolerations }}
tolerations: {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* The timings a probe may take (<component>.probes.liveness / .readiness); path (allowPath: the bridge liveness only) is read by the caller. Empty when none is set. */}}
{{- define "choirbus.probeTimings" -}}
{{- $out := dict -}}
{{- $keys := list "initialDelaySeconds" "periodSeconds" "timeoutSeconds" "failureThreshold" "successThreshold" -}}
{{- if .allowPath }}{{ $keys = append $keys "path" }}{{ end }}
{{- range $k, $v := .set }}
{{- if not (has $k $keys) }}{{ fail (printf "%s: %q is not a probe setting (%s)" $.path $k (join ", " $keys)) }}{{ end }}
{{- if ne $k "path" }}
{{- if not (has (kindOf $v) (list "int" "int64" "float64")) }}{{ fail (printf "%s.%s: must be a number, not %s %v" $.path $k (kindOf $v) $v) }}{{ end }}
{{- $_ := set $out $k $v }}
{{- end }}
{{- end }}
{{- if $out }}{{ toYaml $out }}{{ end }}
{{- end -}}

{{/* sizeLimit line of an emptyDir, if set */}}
{{- define "choirbus.sizeLimit" -}}
{{- if . }}sizeLimit: {{ . | quote }}{{ end }}
{{- end -}}

{{/*
choirbus.natsCa: a service's CA for NATS (#1195). Its own value when set; else, when the bundled
NATS's certificate comes from cert-manager with the in-cluster names (a private CA issuer: a public
one refuses them, and its certificate needs no CA of ours), that Secret's ca.crt; else none.
*/}}
{{- define "choirbus.natsCa" -}}
{{- $n := .root.Values.nats -}}
{{- if .own -}}
{{- toJson .own -}}
{{- else if and $n.bundled $n.tls.certManager.enabled $n.tls.certManager.internalNames -}}
{{- toJson (dict "name" (printf "%s-tls" (include "choirbus.name" (dict "root" .root "component" "nats"))) "key" "ca.crt") -}}
{{- else -}}
{}
{{- end -}}
{{- end -}}

{{/* The number of NATS nodes (nats.replicas): 1, 3 or 5; the same check for the StatefulSet and the login service's env. */}}
{{- define "choirbus.natsReplicas" -}}
{{- $r := int .Values.nats.replicas -}}
{{- if not (has $r (list 1 3 5)) }}{{ fail (printf "nats.replicas: 1, 3 or 5 (a cluster needs an odd count for a quorum); got %v" .Values.nats.replicas) }}{{ end -}}
{{- $r -}}
{{- end -}}

{{/* Why the NATS StatefulSet of a release may not take nats.replicas, or "" when it may. The input is
  what `lookup` returned (an empty map for nothing): the release's StatefulSet, or, when there is none, the
  claim data-<name>-0 an uninstalled release left. A change between one node and more is not made in place
  in either direction: a cluster does not adopt a single node's data, and a single server refuses streams
  with several copies. A StatefulSet at 0 (the volume backup of a single node) is what its claim template's
  label says it was; without a claim template it was a single node. Read by tests/helm with values for lookup. */}}
{{- define "choirbus.natsChangeRefusal" -}}
{{- $key := "choirbus.io/nats-cluster" -}}
{{- $cluster := gt (int .replicas) 1 -}}
{{- if .existing -}}
{{- $sp := default dict .existing.spec -}}
{{- $was := int $sp.replicas -}}
{{- $labels := dict -}}
{{- $vcts := default list $sp.volumeClaimTemplates -}}
{{- if $vcts -}}
{{- $labels = default dict (default dict (first $vcts).metadata).labels -}}
{{- end -}}
{{- /* More than one node was a cluster; a count of 1 or 0 is what its claim template's label says
  (a cluster scaled down by hand still carries it; a StatefulSet without a template was single). */ -}}
{{- $wasCluster := or (gt $was 1) (eq (toString (index $labels $key)) "true") -}}
{{- if ne $cluster $wasCluster -}}
{{- printf "nats.replicas: the StatefulSet %s runs %d node(s)%s and nats.replicas is %d: a change between one node and more is not made in place, in either direction (a cluster does not adopt a single node's data, and a single server refuses streams with several copies; a StatefulSet's claim templates cannot change either); install a new release (operator guide, \"Scale NATS from one node to three\")" .name $was (ternary " that were a cluster's" "" $wasCluster) (int .replicas) -}}
{{- end -}}
{{- else if .claim -}}
{{- $labels := default dict (default dict .claim.metadata).labels -}}
{{- $claimCluster := eq (toString (index $labels $key)) "true" -}}
{{- if and $cluster (not $claimCluster) -}}
{{- printf "nats.replicas: the claim data-%s-0 exists and is not a cluster's: an old volume would be attached to a cluster node and its streams deleted after about 30 s; install under a new release name, or delete the claim after a backup (operator guide, \"Scale NATS from one node to three\")" .name -}}
{{- else if and (not $cluster) $claimCluster -}}
{{- printf "nats.replicas: the claim data-%s-0 is a cluster's (it carries the label %s): a single server refuses its streams with several copies; install under a new release name, or delete the claim after a backup (operator guide, \"Scale NATS from one node to three\")" .name $key -}}
{{- end -}}
{{- end -}}
{{- end -}}
