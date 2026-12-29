"""FlashSystem / SVC helper exporter: health, alerts, RAID, power and policy-based replication.

Runs beside IBM's spectrum-virtualize-exporter and reads the same spectrumVirtualize.yml.
No model or code-level check: it asks each array and skips commands that array doesn't have.
Each array is polled in its own thread, so one bad array never holds up the others.
"""
import logging
import os
import re
import sys
import threading
import time

import requests
import urllib3
import yaml
from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import GaugeMetricFamily

CONFIG = os.environ.get("SV_CONFIG", "/etc/sv/spectrumVirtualize.yml")
PORT = int(os.environ.get("SV_PORT", "9120"))            # helper listen port
API_PORT = int(os.environ.get("SV_API_PORT", "7443"))
FAST = int(os.environ.get("SV_FAST_SECONDS", "60"))      # alerts, power, replication
SLOW = int(os.environ.get("SV_SLOW_SECONDS", "300"))     # hardware inventory, volumes
LOGIN_RETRY = int(os.environ.get("SV_LOGIN_RETRY_SECONDS", "3600"))  # after a rejected login
UNSUPPORTED_RETRY = 3600                                 # after a command the array refuses
MAX_VG_DETAIL = 100
log = logging.getLogger("sv-helper")


class ArrayError(Exception):
    pass


class LoginRejected(ArrayError):
    pass


class Unsupported(ArrayError):
    pass


class Client:
    def __init__(self, ip, user, password, verify):
        self.base = f"https://{ip}:{API_PORT}/rest/v1"
        self.user, self.password, self.verify = user, password, verify
        self.token, self.token_at, self.login_blocked_until = None, 0, 0
        self.http = requests.Session()

    def _post(self, path, headers, body=None):
        for wait in (2, 4, 8, None):
            try:
                r = self.http.post(f"{self.base}/{path}", headers=headers, json=body or {},
                                   verify=self.verify, timeout=(5, 25))
            except requests.RequestException as e:
                raise ArrayError(f"{path}: no answer ({type(e).__name__})") from None
            if r.status_code != 429 or wait is None:
                return r
            time.sleep(wait)

    def _login(self):
        if time.time() < self.login_blocked_until:
            raise LoginRejected("login was rejected earlier; not retrying yet")
        r = self._post("auth", {"X-Auth-Username": self.user, "X-Auth-Password": self.password})
        if r.status_code in (401, 403):
            self.login_blocked_until = time.time() + LOGIN_RETRY
            raise LoginRejected(f"login rejected (HTTP {r.status_code}); next try in "
                                f"{LOGIN_RETRY // 60} min, or restart after fixing the password")
        try:
            token = r.json()["token"] if r.status_code == 200 else None
        except (ValueError, KeyError, TypeError):
            token = None
        if not token:
            raise ArrayError(f"auth: unexpected reply (HTTP {r.status_code})")
        self.token, self.token_at = token, time.time()

    def ls(self, command):
        """Run a list command. Anything that isn't ls* is refused here, before it is sent."""
        if not re.fullmatch(r"ls[a-z]+(/[0-9]+)?", command):
            raise ValueError(f"refusing non-list command {command!r}")
        if not self.token:
            self._login()
        r = self._post(command, {"X-Auth-Token": self.token})
        if r.status_code in (401, 403) and time.time() - self.token_at > 60:   # expired token
            self._login()
            r = self._post(command, {"X-Auth-Token": self.token})
        if r.status_code == 204:
            return []
        if r.status_code != 200:
            kind = Unsupported if 400 <= r.status_code < 500 and r.status_code != 429 else ArrayError
            raise kind(f"{command}: HTTP {r.status_code} {r.text[:120]}")
        try:
            data = r.json() if r.text.strip() else []
        except ValueError:
            raise ArrayError(f"{command}: reply was not JSON") from None
        rows = data if isinstance(data, list) else [data]
        return [x for x in rows if isinstance(x, dict)]


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


BAD = {"offline", "excluded", "service", "failed", "inactive_configured", "deleting"}


def severity(state):
    """0 = OK, 1 = warning (degraded, syncing, anything unrecognised), 2 = failed."""
    s = str(state or "").lower()
    return 0 if s in ("online", "active") else 2 if s in BAD else 1


class Out(list):
    """Samples as (metric, labels, value)."""

    def put(self, metric, value, **labels):
        if value is not None:
            self.append((metric, {k: str(v if v is not None else "") for k, v in labels.items()}, float(value)))

    def part(self, kind, name, state, metric="fs_component_state"):
        self.put(metric, severity(state), kind=kind, component=name, state=state)


# ---- collectors ------------------------------------------------------------------------------
def nodes(c, o):
    try:
        rows = c.ls("lsnodecanister")
    except Unsupported:                       # SVC nodes
        rows = c.ls("lsnode")
    for r in rows:
        o.part("node", r.get("name"), r.get("status"))


def enclosures(c, o):
    for r in c.ls("lsenclosure"):
        o.part("enclosure", f"enclosure {r.get('id')}", r.get("status"))


def canisters(c, o):
    for r in c.ls("lsenclosurecanister"):
        o.part("canister", f"enclosure {r.get('enclosure_id')} canister {r.get('canister_id')}", r.get("status"))


def psus(c, o):
    for r in c.ls("lsenclosurepsu"):
        o.part("power supply", f"enclosure {r.get('enclosure_id')} PSU {r.get('PSU_id')}", r.get("status"))


def batteries(c, o):
    for r in c.ls("lsenclosurebattery"):
        name = f"enclosure {r.get('enclosure_id')} battery {r.get('battery_id')}"
        state = r.get("status")
        if str(state).lower() == "online" and str(r.get("end_of_life_warning")).lower() == "yes":
            state = "end_of_life"
        o.part("battery", name, state)


def drives(c, o):
    for r in c.ls("lsdrive"):
        o.part("drive", f"drive {r.get('id')} (enclosure {r.get('enclosure_id')} slot {r.get('slot_id')})",
               r.get("status"))


def raid(c, o):
    for r in c.ls("lsarray"):
        status, rs = r.get("status"), r.get("raid_status")
        state = status if severity(status) >= severity(rs) and severity(status) else rs
        o.part("RAID array", r.get("mdisk_name"), state)
        o.put("fs_raid_redundancy", num(r.get("redundancy")), array=r.get("mdisk_name"),
              pool=r.get("mdisk_grp_name"), level=r.get("raid_level"))


def pools(c, o):
    for r in c.ls("lsmdiskgrp"):
        o.part("pool", r.get("name"), r.get("status"))


def fc_ports(c, o):
    for r in c.ls("lsportfc"):
        if r.get("status") != "inactive_unconfigured":       # unused ports are not a problem
            o.part("FC port", f"{r.get('node_name')} port {r.get('port_id')} (id {r.get('id')})",
                   r.get("status"), "fs_connection_state")


def hosts(c, o):
    for r in c.ls("lshost"):
        o.part("host", r.get("name"), r.get("status"), "fs_connection_state")


def volumes(c, o):
    counts = {"online": 0, "degraded": 0, "offline": 0}
    for r in c.ls("lsvdisk"):
        s = str(r.get("status"))
        counts[s] = counts.get(s, 0) + 1
    for s, n in counts.items():
        o.put("fs_volumes", n, status=s)


def enclosure_stats(c, o):
    for r in c.ls("lsenclosurestats"):
        metric = {"power_w": "fs_power_watts", "temp_c": "fs_temperature_celsius"}.get(r.get("stat_name"))
        if metric:
            o.put(metric, num(r.get("stat_current")), enclosure=r.get("enclosure_id"))


def alerts(c, o):
    rows = [r for r in c.ls("lseventlog")        # the array leaves out fixed events by default
            if str(r.get("status")).lower() == "alert" and str(r.get("fixed")).lower() != "yes"]
    o.put("fs_unfixed_alerts", len(rows))
    seen = {}
    for r in rows:
        key = (r.get("error_code"), r.get("object_type"), r.get("object_name"), r.get("description"))
        seen[key] = seen.get(key, 0) + 1
    for (code, typ, name, desc), n in list(seen.items())[:50]:
        o.put("fs_alert", n, error_code=code, object_type=typ, object_name=name, description=desc)


def partnerships(c, o):
    for r in c.ls("lspartnership"):
        if str(r.get("location")).lower() != "local":
            state = r.get("partnership")
            o.put("fs_partnership_up", 1 if state == "fully_configured" else 0, partner=r.get("name"), state=state)


def _vg_labels(r):
    return dict(volume_group=r.get("name"), policy=r.get("replication_policy_name"))


def replication(c, o):
    """Status and RPO met yes/no, from the one-call summary view."""
    rows = [r for r in c.ls("lsvolumegroupreplication") if r.get("replication_policy_name")]
    o.put("fs_replicated_volume_groups", len(rows))
    for r in rows:
        for key, state in r.items():
            m = re.fullmatch(r"link(\d+)_status", key)
            if m and state:
                o.put("fs_replication_running", 1 if state == "running" else 0, link=m[1], state=state, **_vg_labels(r))
            m = re.fullmatch(r"location(\d+)_within_rpo", key)
            if m and state in ("yes", "no"):
                o.put("fs_replication_within_rpo", 1 if state == "yes" else 0,
                      recovery_system=r.get(f"location{m[1]}_system_name"), **_vg_labels(r))


def recovery_points(c, o):
    """Current recovery point needs one call per volume group, so it runs on the slow cycle."""
    rows = [r for r in c.ls("lsvolumegroupreplication") if r.get("replication_policy_name")]
    for r in rows[:MAX_VG_DETAIL]:
        for d in c.ls(f"lsvolumegroupreplication/{r['id']}"):
            for key, value in d.items():
                m = re.fullmatch(r"location(\d+)_running_recovery_point", key)
                if m and num(value) is not None:
                    o.put("fs_replication_recovery_point", num(value),
                          recovery_system=d.get(f"location{m[1]}_system_name"), **_vg_labels(r))
        time.sleep(0.2)


COLLECTORS = [(f.__name__, f, FAST) for f in (alerts, enclosure_stats, partnerships, replication)] + \
             [(f.__name__, f, SLOW) for f in (nodes, enclosures, canisters, psus, batteries, drives, raid, pools,
                                              fc_ports, hosts, volumes, recovery_points)]


class Array:
    def __init__(self, t):
        self.ip = str(t["ipAddress"])
        self.client = Client(self.ip, str(t["userid"]), str(t["password"]), bool(t.get("VerifyCert", False)))
        self.name, self.info = self.ip, {}
        self.up, self.login_ok, self.last_error = 0, 1, None
        self.cache = {}      # collector -> (next run, ok or None if the array lacks the command, samples)
        self.lock = threading.Lock()

    def poll(self):
        try:
            rows = self.client.ls("lssystem")
            up, login_ok = 1, 1
            info = rows[0] if rows else {}
        except ArrayError as e:
            up, login_ok, info = 0, 0 if isinstance(e, LoginRejected) else 1, None
            if str(e) != self.last_error:
                log.error("%s (%s): %s", self.name, self.ip, e)
            self.last_error = str(e)
        with self.lock:
            self.up, self.login_ok = up, login_ok
            if not up:
                self.cache.clear()
                return
            self.last_error = None
            self.info, self.name = info, info.get("name") or self.ip
        for name, fn, every in COLLECTORS:
            if time.time() < self.cache.get(name, (0,))[0]:
                continue
            out, ok, again = Out(), 1, every - 1
            try:
                fn(self.client, out)
            except Unsupported as e:
                log.info("%s: %s not available here, skipping for an hour (%s)", self.name, name, e)
                out, ok, again = Out(), None, UNSUPPORTED_RETRY
            except Exception as e:                      # one failing part must not hide the rest
                log.warning("%s: %s failed: %s", self.name, name, e)
                out, ok, again = Out(), 0, FAST - 1
            with self.lock:
                self.cache[name] = (time.time() + again, ok, out)
            time.sleep(0.2)                             # stay well under the array's request limit

    def run(self):
        while True:
            start = time.time()
            try:
                self.poll()
            except Exception:
                log.exception("%s: unexpected error", self.name)
            time.sleep(max(5, FAST - (time.time() - start)))

    def samples(self):
        with self.lock:
            o = Out()
            o.put("fs_up", self.up, address=self.ip)
            o.put("fs_login_ok", self.login_ok)
            if self.up:
                o.put("fs_info", 1, product=self.info.get("product_name"), code_level=self.info.get("code_level"))
                for name, (_, ok, out) in self.cache.items():
                    if ok is not None:
                        o.put("fs_collector_ok", ok, collector=name)
                    o.extend(out)
            return [(m, {"resource": self.name, **labels}, v) for m, labels, v in o]


HELP = {
    "fs_up": "1 if the array answered", "fs_login_ok": "0 if the array rejected the login",
    "fs_component_state": "Hardware, RAID and pools: 0 OK, 1 warning, 2 failed",
    "fs_connection_state": "Hosts and configured FC ports: 0 OK, 1 warning, 2 down",
    "fs_replication_recovery_point": "Current recovery point as reported by the array",
}


class Exporter:
    def __init__(self, arrays):
        self.arrays = arrays

    def collect(self):
        fams, seen = {}, set()
        for a in self.arrays:
            for metric, labels, value in a.samples():
                names = list(labels)
                key = (metric, tuple(labels.values()))
                if key in seen:
                    continue
                seen.add(key)
                if metric not in fams:
                    fams[metric] = GaugeMetricFamily(metric, HELP.get(metric, metric), labels=names)
                fams[metric].add_metric(list(labels.values()), value)
        return fams.values()


def read_targets(path):
    try:
        with open(path) as fh:
            return (yaml.safe_load(fh) or {}).get("targets") or []
    except yaml.YAMLError as e:                 # say where, never what: the file holds passwords
        mark = getattr(e, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise SystemExit(f"{path}: the layout is wrong{where}. Check the spaces at the start of the line.") from None


def load(path):
    targets = read_targets(path)
    for i, t in enumerate(targets, 1):
        for key in ("ipAddress", "userid", "password"):
            if not t.get(key):
                raise SystemExit(f"{path}: array number {i} has no {key}")   # never prints the entry
    if not targets:
        raise SystemExit(f"{path}: no arrays listed under targets")
    return [Array(t) for t in targets]


def split(index, out):
    """Write a config holding one array only. On OpenShift each IBM exporter pod gets its own array."""
    targets = read_targets(CONFIG)
    if index >= len(targets):
        raise SystemExit(f"no array number {index + 1} in the config; {len(targets)} listed")
    with open(out, "w") as fh:
        yaml.safe_dump({"targets": [targets[index]]}, fh)
    print(f"array {index + 1}: {targets[index]['ipAddress']}")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "split":
        return split(int(sys.argv[2].rsplit("-", 1)[-1]), sys.argv[3])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    arrays = load(CONFIG)
    for a in arrays:
        threading.Thread(target=a.run, daemon=True, name=a.ip).start()
    registry = CollectorRegistry()
    registry.register(Exporter(arrays))
    start_http_server(PORT, registry=registry)
    log.info("watching %d array(s), metrics on :%d", len(arrays), PORT)
    threading.Event().wait()


if __name__ == "__main__":
    main()
