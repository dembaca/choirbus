{{/* The name every object of a component carries. */}}
{{- define "choirbus.name" -}}
{{- printf "%s-%s" .root.Release.Name .component | trunc 63 | trimSuffix "-" -}}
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
- name: {{ $name }}
  value: {{ $value | toString | quote }}
{{- end }}
{{- end }}
{{- end -}}
