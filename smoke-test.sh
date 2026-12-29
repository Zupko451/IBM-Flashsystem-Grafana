#!/usr/bin/env bash
# Usage: ./smoke-test.sh [array-ip] [user]     (password is always prompted)
# With no arguments, IP and user come from spectrumVirtualize.yml in this folder.
# Checks both REST paths: /rest/v1 (documented) and /rest (what IBM's exporter uses).
set -u
cfg() { sed -n "s/^[ -]*$1:[ ]*//p" spectrumVirtualize.yml 2>/dev/null | head -1 | sed "s/[ ]*#.*//; s/^['\"]//; s/['\"]\$//"; }
IP=${1:-$(cfg ipAddress)}; U=${2:-$(cfg userid)}
if [ -z "$IP" ] || [ -z "$U" ]; then echo "Usage: $0 ARRAY_IP USER"; exit 2; fi
echo "Array $IP, user $U"
read -rsp "Password: " P; echo
T=""; R=""
auth() { # retries only when the array says 429, never on bad credentials
  local n code
  for n in 1 2 3; do
    code=$(curl -sk -m 15 -o "$TMP" -w '%{http_code}' -X POST "https://$IP:7443/$1/auth" \
      -H "X-Auth-Username: $U" -H "X-Auth-Password: $P")
    R="HTTP $code $(cat "$TMP" 2>/dev/null)"
    [ "$code" = 429 ] || break
    sleep 3
  done
  T=$(sed -n 's/.*"token"[: ]*"\([^"]*\)".*/\1/p' "$TMP" 2>/dev/null)
}
TMP=$(mktemp); trap 'rm -f "$TMP"' EXIT
rc=0
for base in rest/v1 rest; do
  echo "== https://$IP:7443/$base"
  : > "$TMP"; auth "$base"
  if [ -z "$T" ]; then
    echo "  auth FAILED: $R"; rc=1
    case "$R" in "HTTP 000"*) echo "  (no response: VPN or firewall)";; *nvalid*) echo "  (wrong user or password; stopping)"; exit 1;; esac
    sleep 3; continue
  fi
  echo "  auth ok"
  for c in lssystem lssystemstats lsnodestats lsmdiskgrp; do
    sleep 1
    code=$(curl -sk -m 30 -o "$TMP" -w '%{http_code}' -X POST \
      "https://$IP:7443/$base/$c" -H "X-Auth-Token: $T" -H 'Content-Type: application/json' -d '{}')
    echo "  $c -> HTTP $code, $(wc -c <"$TMP" | tr -d ' ') bytes"; [ "$code" = 200 ] || rc=1
  done
  sleep 3
done
[ $rc = 0 ] && echo "ALL PASSED"
exit $rc
