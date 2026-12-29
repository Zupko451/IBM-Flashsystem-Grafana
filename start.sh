#!/usr/bin/env bash
# Checks the setup, then builds and starts everything. Run it again after any change.
cd "$(dirname "$0")" || exit 1
CFG=spectrumVirtualize.yml
stop() { echo; echo "STOPPED: $1"; exit 1; }

command -v podman >/dev/null || stop "Podman isn't installed. See README, step 1."
podman info >/dev/null 2>&1 || stop "Podman isn't running. On a Mac: podman machine init (first time only), then podman machine start"
podman compose version >/dev/null 2>&1 || stop "No compose tool found. On a Mac: brew install podman-compose"

[ -f "$CFG" ] || { cp spectrumVirtualize.example.yml "$CFG" && chmod 644 "$CFG"
  stop "Created $CFG. Put your array IPs and login in it, then run ./start.sh again."; }
grep -v '^[[:space:]]*#' "$CFG" | grep -q CHANGE_ME && stop "$CFG still has CHANGE_ME in it."
grep -q '^extra_labels' "$CFG" && stop "Remove extra_labels from $CFG. It makes IBM's exporter mix up node names."

# YAML needs every array entry to start at the same column.
badline=$(awk '/^[ \t]*#/{next} /\t/{print NR; exit} /^ *- /{match($0,/^ */); if(n==""){n=RLENGTH} else if(RLENGTH!=n){print NR; exit}}' "$CFG")
[ -z "$badline" ] || stop "Line $badline of $CFG is out of line. Every array must start with the same number of spaces as the first one (two spaces, then a dash), with no tabs."
IPS=$(grep -v '^[[:space:]]*#' "$CFG" | sed -n 's/.*ipAddress:[[:space:]]*["'\'']*\([^][:space:],}"'\'']*\).*/\1/p')
[ -n "$IPS" ] || stop "No ipAddress found in $CFG."
echo "Checking arrays on port 7443 (no login is sent)..."
bad=""
for ip in $IPS; do
  code=$(curl -sk -m 8 -o /dev/null -w '%{http_code}' "https://$ip:7443/rest/explorer/")
  if [ "$code" = 000 ]; then echo "  $ip  NO ANSWER"; bad="$bad $ip"; else echo "  $ip  ok"; fi
done
COUNT=$(printf '%s\n' "$IPS" | wc -l | tr -d ' ')
if [ -n "$bad" ]; then
  [ "$(printf '%s' "$bad" | wc -w | tr -d ' ')" -lt "$COUNT" ] || stop "No array answered. Check your VPN, the IPs, and that port 7443 is open."
  echo "  Carrying on without$bad. It will show as DOWN; the other arrays aren't affected."
fi

echo "Starting one exporter per array ($COUNT)..."
podman compose down >/dev/null 2>&1            # keeps the history; clears exporters for removed arrays
LEFT=$(podman ps -aq --filter name='^fs-grafana_')   # containers another copy of this kit left behind
[ -z "$LEFT" ] || podman rm -f $LEFT >/dev/null 2>&1
podman pod rm -f pod_fs-grafana >/dev/null 2>&1      # history is in volumes, which stay
mkdir -p targets
{
  echo "# Written by start.sh. Don't edit; it's replaced every time."
  echo "services:"
  i=0; for ip in $IPS; do
    [ "$i" -gt 0 ] && cat <<EOF
  exporter-$i:
    image: localhost/fs-grafana-exporter:local
    environment: {ARRAY: "$i"}
    volumes: ["./spectrumVirtualize.yml:/etc/sv/spectrumVirtualize.yml:ro,z"]
    restart: unless-stopped
EOF
    i=$((i + 1))
  done
} > compose.override.yaml
[ "$COUNT" -gt 1 ] || rm -f compose.override.yaml
{
  i=0; sep="["; for ip in $IPS; do
    name=exporter; [ "$i" -gt 0 ] && name=exporter-$i
    printf '%s\n  {"targets": ["%s:9119"], "labels": {"address": "%s"}}' "$sep" "$name" "$ip"
    sep=","; i=$((i + 1))
  done; printf '\n]\n'
} > targets/exporters.json

HELP="Start failed. If a download failed, your VPN may block it:
disconnect, run: podman compose build && podman compose pull    then reconnect and run ./start.sh again."
podman compose build || stop "$HELP"
podman compose up -d || stop "$HELP"

echo "Waiting for the first collection..."
for _ in $(seq 1 12); do
  sleep 5
  out=$(curl -s -m 5 localhost:9120/metrics | grep '^fs_up{')
  [ "$(printf '%s\n' "$out" | grep -c '^fs_up')" -ge "$COUNT" ] && ! printf '%s' "$out" | grep -q ' 0.0$' && break
done
printf '%s\n' "$out" | sed -E 's/.*address="([^"]*)".*resource="([^"]*)".* ([01])\.0$/  \2 (\1): \3/; s/: 1$/: UP/; s/: 0$/: DOWN/'
if [ -z "$out" ] || printf '%s' "$out" | grep -q ' 0.0$'; then
  echo "Something isn't collecting. See why with: podman compose logs helper | tail -20"
fi
echo
echo "Grafana: http://localhost:3000  (first login: admin / admin)  > Dashboards > FlashSystem basics"
echo "Allow 2 minutes for the first charts, and set the time range to Last 15 minutes."
