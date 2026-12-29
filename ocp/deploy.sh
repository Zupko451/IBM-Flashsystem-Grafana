#!/usr/bin/env bash
# Installs or updates the FlashSystem collectors on OpenShift. Run it again after any change.
#   ./ocp/deploy.sh [project]          default project: flashsystem-monitoring
# To use images from your own registry instead of building in the cluster:
#   IMAGE_EXPORTER=reg/sv-exporter:1 IMAGE_HELPER=reg/sv-helper:1 ./ocp/deploy.sh
cd "$(dirname "$0")/.." || exit 1
NS=${1:-flashsystem-monitoring}; CFG=spectrumVirtualize.yml
stop() { echo; echo "STOPPED: $1"; exit 1; }
try() { "$@" || stop "This failed: $*"; }

command -v oc >/dev/null || stop "The oc command isn't installed."
oc whoami >/dev/null 2>&1 || stop "Log in first with: oc login"
[ -f "$CFG" ] || stop "No $CFG. Copy spectrumVirtualize.example.yml to $CFG and put your arrays in it."
grep -v '^[[:space:]]*#' "$CFG" | grep -q CHANGE_ME && stop "$CFG still has CHANGE_ME in it."
grep -q '^extra_labels' "$CFG" && stop "Remove extra_labels from $CFG."
# YAML needs every array entry to start at the same column.
badline=$(awk '/^[ \t]*#/{next} /\t/{print NR; exit} /^ *- /{match($0,/^ */); if(n==""){n=RLENGTH} else if(RLENGTH!=n){print NR; exit}}' "$CFG")
[ -z "$badline" ] || stop "Line $badline of $CFG is out of line. Every array must start with the same number of spaces as the first one (two spaces, then a dash), with no tabs."
COUNT=$(grep -v '^[[:space:]]*#' "$CFG" | grep -c 'ipAddress:')
[ "$COUNT" -gt 0 ] || stop "No arrays found in $CFG."
echo "Cluster: $(oc whoami --show-server)   Project: $NS   Arrays: $COUNT"

oc get project "$NS" >/dev/null 2>&1 || try oc new-project "$NS" --skip-config-write
for v in create:servicemonitors.monitoring.coreos.com create:prometheusrules.monitoring.coreos.com; do
  oc -n "$NS" auth can-i "${v%%:*}" "${v#*:}" >/dev/null 2>&1 ||
    stop "You can't create ${v#*:} here. Ask a cluster admin to run: oc -n $NS policy add-role-to-user monitoring-edit $(oc whoami)"
done

if [ -z "$IMAGE_EXPORTER" ] || [ -z "$IMAGE_HELPER" ]; then
  CTX=$(mktemp -d); trap 'rm -rf "$CTX"' EXIT      # only build files go up, never the config
  mkdir "$CTX/sv-exporter" "$CTX/sv-helper"
  cp Containerfile "$CTX/sv-exporter/Dockerfile"
  cp helper/Containerfile "$CTX/sv-helper/Dockerfile"; cp helper/sv_helper.py "$CTX/sv-helper/"
  for i in sv-exporter sv-helper; do
    oc -n "$NS" get bc "$i" >/dev/null 2>&1 || try oc -n "$NS" new-build --name="$i" --binary --strategy=docker
    echo "Building $i (a few minutes the first time)..."
    try oc -n "$NS" start-build "$i" --from-dir="$CTX/$i" --follow --wait
  done
  REG=image-registry.openshift-image-registry.svc:5000/$NS
  IMAGE_EXPORTER=$REG/sv-exporter:latest; IMAGE_HELPER=$REG/sv-helper:latest
fi

oc -n "$NS" create secret generic flashsystem-config --from-file=spectrumVirtualize.yml="$CFG" --dry-run=client -o yaml |
  oc -n "$NS" apply -f - >/dev/null || stop "Couldn't store the config."
sed -e "s#IMAGE_EXPORTER#$IMAGE_EXPORTER#; s#IMAGE_HELPER#$IMAGE_HELPER#; s#^  replicas: 1\$#  replicas: REPL#" ocp/collectors.yaml |
  awk -v n="$COUNT" '/^kind: /{k=$2} /^  replicas: REPL$/{print "  replicas: " (k=="StatefulSet"?n:1); next} {print}' |
  oc -n "$NS" apply -f - || stop "Couldn't create the collectors."
try oc -n "$NS" apply -f ocp/monitoring.yaml -f ocp/alerts.yaml
try oc -n "$NS" rollout restart statefulset/sv-exporter deployment/sv-helper
try oc -n "$NS" rollout status deployment/sv-helper --timeout=180s
try oc -n "$NS" rollout status statefulset/sv-exporter --timeout=300s

echo "Waiting for the first collection..."
PY='import urllib.request as u;print(u.urlopen("http://localhost:9120/metrics",timeout=5).read().decode())'
for _ in $(seq 1 12); do
  sleep 5
  out=$(oc -n "$NS" exec deploy/sv-helper -- python -c "$PY" 2>/dev/null | grep '^fs_up{')
  [ "$(printf '%s\n' "$out" | grep -c '^fs_up')" -ge "$COUNT" ] && ! printf '%s' "$out" | grep -q ' 0.0$' && break
done
printf '%s\n' "$out" | sed -E 's/.*address="([^"]*)".*resource="([^"]*)".* ([01])\.0$/  \2 (\1): \3/; s/: 1$/: UP/; s/: 0$/: DOWN/'
if [ -z "$out" ] || printf '%s' "$out" | grep -q ' 0.0$'; then
  echo "Something isn't collecting. See why with: oc -n $NS logs deploy/sv-helper | tail -20"
fi

if ! oc -n openshift-user-workload-monitoring get pods 2>/dev/null | grep -q '^prometheus-user-workload.*Running'; then
  echo; echo "NOTE: I can't see user workload monitoring running (or you lack access to check)."
  echo "Prometheus won't collect this data until it's on. See ocp/README.md, step 1."
fi
echo; echo "Next: in the console, Observe > Metrics, query fs_up. Then import grafana/dashboards/flashsystem.json."
