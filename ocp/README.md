# FlashSystem monitoring on OpenShift

Adds FlashSystem to the Prometheus and Grafana you already run. It installs two small collectors, some
starter alerts and no extra Prometheus or Grafana. They run as ordinary pods, so no VM is needed.

**Pilot software, provided as is. It isn't an IBM product and isn't covered by IBM Support.** Run it beside your
current monitoring, not in place of it. Written for OpenShift 4.19 and later; not yet proven on a live cluster.

    FlashSystem :7443  <--  sv-exporter (one pod per array)   <--  OpenShift Prometheus  <--  your Grafana
                       <--  sv-helper   (health, PBR, alerts)

## Before you start
| Need | Who |
|---|---|
| Pods can reach every array's management IP on TCP 7443 | Network team |
| A Monitor-role account on each array, used only for this | Storage team |
| User workload monitoring switched on | Cluster admin |
| `oc`, project admin, and the `monitoring-edit` role in the project | Whoever installs it |

Check the network from the cluster. `200` is good, `000` means it's blocked:

    oc run nettest --rm -it --restart=Never --image=registry.access.redhat.com/ubi9/ubi -- \
      curl -sk -m 10 -o /dev/null -w '%{http_code}\n' https://ARRAY_IP:7443/rest/explorer/

## 1. Switch on user workload monitoring (cluster admin, once)
    oc -n openshift-monitoring edit configmap cluster-monitoring-config

Add `enableUserWorkload: true` under `data: config.yaml: |`. If the ConfigMap doesn't exist, create it with that
line. Don't replace an existing one, or you'll lose its other settings.

**Set how long history is kept.** The default is 24 hours, and it's lost on a pod restart without a volume:

    oc -n openshift-user-workload-monitoring edit configmap user-workload-monitoring-config

    data:
      config.yaml: |
        prometheus:
          retention: 30d
          volumeClaimTemplate:
            spec:
              storageClassName: YOUR_BLOCK_STORAGE_CLASS
              resources: {requests: {storage: 40Gi}}

This Prometheus is shared by every project, so agree the size and retention with the cluster admin.

## 2. Install
    cp spectrumVirtualize.example.yml spectrumVirtualize.yml     # then add your arrays and login
    oc login ...
    ./ocp/deploy.sh

It builds the images in the cluster, stores the login as a Secret, starts everything and lists each array as UP or
DOWN. Building needs the internal image registry and access to docker.io, github.com, proxy.golang.org, pypi.org and
registry.access.redhat.com. If that's not allowed, build the two images elsewhere, push them to your registry and run:

    IMAGE_EXPORTER=reg/sv-exporter:1 IMAGE_HELPER=reg/sv-helper:1 ./ocp/deploy.sh

## 3. Grafana
**If Grafana already shows OpenShift metrics,** use Dashboards > New > Import, upload
`grafana/dashboards/flashsystem.json` and pick that data source.

**If it doesn't,** a cluster admin can create a read-only token. It can read metrics for the whole cluster:

    oc -n flashsystem-monitoring apply -f ocp/grafana-access.yaml
    oc adm policy add-cluster-role-to-user cluster-monitoring-view -z grafana-reader -n flashsystem-monitoring
    oc -n flashsystem-monitoring extract secret/grafana-reader-token --keys=token --to=-
    oc -n openshift-monitoring get route thanos-querier -o jsonpath='https://{.spec.host}{"\n"}'

Add a Prometheus data source with that URL and an HTTP header `Authorization` = `Bearer TOKEN`.

**If they use a Prometheus of their own** outside OpenShift, that Prometheus needs a remote write or federation set up
by its owner.

## 4. Test before relying on it
| Test | Pass |
|---|---|
| Compare IOPS, latency and capacity with the FlashSystem GUI | They match closely |
| Compare the alert count with the array's event log | Same |
| Block one array, or put a wrong IP in for it | That array shows DOWN, the others keep reporting, an alert fires in about 5 minutes |
| Delete the collector pods | They restart and charts carry on |
| Send a test alert to the NOC's tool | It arrives |
| Run for 2 to 4 weeks | No gaps, and no noise from the alerts |

## Alerts
`alerts.yaml` covers array not answering, rejected login, failed or degraded parts, new event log alerts, offline
volumes, RPO missed, replication stopped, partnership down, and space. **Thresholds are starting points.** Routing to
email, ServiceNow or PagerDuty is set in Alertmanager by the cluster admin.

## Everyday commands
| To do this | Run |
|---|---|
| Add an array, change the login, or update | Edit `spectrumVirtualize.yml`, then `./ocp/deploy.sh` |
| See why an array is DOWN | `oc -n flashsystem-monitoring logs deploy/sv-helper \| tail -20` |
| Remove everything | `oc delete project flashsystem-monitoring` |

If you ran the cluster role command in step 3, also undo it:
`oc adm policy remove-cluster-role-from-user cluster-monitoring-view -z grafana-reader -n flashsystem-monitoring`

## Known limits
- No latency or IOPS per volume.
- Array certificates aren't checked (`VerifyCert: false`).
- The recovery point value's unit hasn't been confirmed. Compare it with the GUI.
- If an array rejects the login, its sv-exporter pod keeps trying. Fix the login or take the array out promptly.
- A Secret is readable by anyone with admin or edit rights in the project, so limit who has access.
