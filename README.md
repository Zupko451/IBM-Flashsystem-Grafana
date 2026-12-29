# FlashSystem monitoring in Grafana

A local test kit that puts IBM FlashSystem and SVC health, performance, capacity and policy-based
replication (PBR) into Grafana. It runs in containers on your laptop and only reads from the arrays.

**This is a peer test kit, not an IBM product, and it isn't covered by IBM Support.** It doesn't replace
Storage Insights: it has no latency or IOPS per volume.

## Get started
You need the VPN (or direct access) to the arrays on **TCP 7443**, and a login with the **Monitor** role.

**1. Install Podman (one time, on a Mac)**

    brew install podman podman-compose
    podman machine init
    podman machine start

On Linux, install `podman` and `podman-compose` from your package manager and skip the `machine` commands.
On Windows, use WSL; this hasn't been tested there.

**2. Download this repo and run the start script**

    chmod +x start.sh smoke-test.sh
    ./start.sh

The first run creates `spectrumVirtualize.yml` and stops.

**3. Put your array IPs and login in `spectrumVirtualize.yml`, then run it again**

    ./start.sh

It checks that the arrays answer, starts one exporter per array and tells you which arrays are up.

**4. Open http://localhost:3000** and log in with admin / admin. Go to **Dashboards > FlashSystem basics**.

## Everyday commands
| To do this | Run |
|---|---|
| Apply any change, such as adding an array | `./start.sh` |
| Test one array's login and API | `./smoke-test.sh ARRAY_IP USER` |
| See why an array isn't collecting | `podman compose logs helper \| tail -20` |
| Stop, keep the history | `podman compose down` |
| Stop and delete the history | `podman compose down -v` |
| After a reboot (Mac) | `podman machine start`, then `./start.sh` |

Keep only one copy of this folder. Running commands from an older copy can leave containers behind; `./start.sh` clears them.

## Which arrays
There's no model check. It should work on FlashSystem and SVC systems that run IBM Storage Virtualize and
answer REST on port 7443. The helper skips commands an array doesn't have. PBR needs code 8.5.2 or later.
DS8000, FlashSystem 900 and A9000 are different platforms and won't work.

Run so far on real FlashSystem 7300, 9100 and 9200 systems. SVC has only been tried against a simulated array.
**Please report your model, code level and what worked.**

## What's in it
| Part | Source |
|---|---|
| `exporter`, one per array: performance and capacity | IBM's open source [spectrum-virtualize-exporter](https://github.com/IBM/spectrum-virtualize-exporter) (Apache 2.0), downloaded and built at a fixed commit |
| `helper`: health, RAID, alerts, power, PBR | `helper/sv_helper.py` in this repo |
| `prometheus`, `grafana` | Standard public images |

The first build downloads from docker.io, github.com, proxy.golang.org, pypi.org and registry.access.redhat.com.

## Known limits
- **An array that stops answering doesn't affect the others.** Each array has its own exporter. That array shows DOWN
  and its own charts stop.
- **Rejected logins:** the helper waits an hour before retrying, but IBM's exporter keeps trying, which could lock an
  account. Fix the password or switch that array off with `#`.
- **Current recovery point** is the raw value from the array. Its unit hasn't been confirmed, so check the GUI.
- **Physical capacity and pool space differ.** Physical is what's on flash after data reduction. Pool is space assigned.
- The dashboard loads from a file, so use **Save as copy** to keep your own edits.

## Security
- `spectrumVirtualize.yml` holds the password in plain text. Git ignores it; don't share it or force-add it.
- Array certificates aren't checked by default (`VerifyCert: false`).
- Grafana, Prometheus and the exporters listen on localhost only.
- The helper refuses to send anything except `ls` commands.

## Credits
- Performance and capacity metrics come from
  [spectrum-virtualize-exporter](https://github.com/IBM/spectrum-virtualize-exporter), Copyright IBM Corp., by
  [its contributors](https://github.com/IBM/spectrum-virtualize-exporter/graphs/contributors), under the
  [Apache License 2.0](https://github.com/IBM/spectrum-virtualize-exporter/blob/master/LICENSE). It's used unmodified.
  Its authors aren't involved in this kit, so please report problems with the kit here, not to them.
- [Prometheus](https://prometheus.io) and [Grafana](https://grafana.com) are the work of their own projects.
- The helper and dashboard were written with AI assistance (Claude), with ideas from an IBM Bob prototype.

## On OpenShift
To add FlashSystem to an existing OpenShift Prometheus and Grafana, see [ocp/README.md](ocp/README.md).
