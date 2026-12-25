# k8s-monitoring

A Prometheus monitoring stack for a local [OrbStack](https://orbstack.dev) cluster. It copies the design of a private production setup, called the *reference setup* below, and adds silences as code, dashboards as custom resources, and a second Alertmanager to experiment with.

- [Silence an alert](#silence-an-alert)
- [Run it](#run-it)
- [How the monitoring is set up](#how-the-monitoring-is-set-up)
- [Official and personal Alertmanager](#official-and-personal-alertmanager)
- [Notifications: ntfy and Pushover](#notifications-ntfy-and-pushover)
- [Dashboards as custom resources](#dashboards-as-custom-resources)
- [Moving into ArgoCD or Terraform](#moving-into-argocd-or-terraform)
- [Tips for improving the reference setup](#tips-for-improving-the-reference-setup)
- [Uninstall](#uninstall)
- [Troubleshooting](#troubleshooting)

## Silence an alert

A silence stops notifications for the alerts it matches. The alerts still fire and still show in Prometheus. Here a silence is a Kubernetes resource, which [silence-operator](https://github.com/giantswarm/silence-operator) copies into Alertmanager.

```yaml
apiVersion: observability.giantswarm.io/v1alpha2
kind: Silence
metadata:
  name: demo-warning
  namespace: monitoring-personal
  labels:
    alertmanager: personal # or "official". Required.
spec:
  duration: 2h
  matchers: # an alert must match all of them
    - name: alertname
      value: DemoWarning
    - name: namespace
      value: demo
```

```console
kubectl apply -f examples/silence-personal.yaml    # start it
task silences                                      # list them all
kubectl delete -f examples/silence-personal.yaml   # end it early
```

**The `alertmanager` label decides which Alertmanager is silenced.** Without it, nothing happens: neither operator picks the silence up, and nothing warns you.

### Choose when it applies

| You want | Set |
| --- | --- |
| From now, for a while | `duration: 2h` (also `7d`, `1d12h`) |
| A maintenance window | `startsAt` and `endsAt`, as in [`examples/silence-official.yaml`](examples/silence-official.yaml) |
| Until you delete it | Neither. The operator then uses 100 years, so avoid this. |

### Choose what it matches

`matchType` is `=` (the default), `!=`, `=~` (regular expression) or `!~`. For example, two severities:

```yaml
    - name: severity
      value: warning|critical
      matchType: "=~"
```

Match at least `alertname` or `namespace`. A silence that only matches `severity: warning` hides every warning in the cluster.

### Good to know

- **Don't change the `alertmanager` label on an existing silence.** The old operator stops watching it, so its silence stays active even after you delete the resource. Delete the silence and create a new one. To clean up a leftover, expire it in the Alertmanager UI.
- **In Git, use `endsAt`, not `duration`.** A duration counts from when the resource was created. If ArgoCD recreates it, the silence starts over.
- **An expired silence does nothing, but the resource stays.** Delete the file when it's over.
- **Record the reason.** The operator doesn't copy one into Alertmanager, so put a comment or annotation in the file.
- **You can still use the Alertmanager UI** for something quick. The operators leave those silences alone. To end an operator's silence, delete the resource: if you only expire it in the UI, the operator can bring it back later.
- **Anyone who can create a `Silence` in any namespace can mute any alert.** On a shared cluster, set `enforcementRules` in the operator's values, which can limit silences to alerts from their own namespace.
- **Use the full resource name with kubectl:** `silences.observability.giantswarm.io`. The operator also installs an older, deprecated `Silence` type in the `monitoring.giantswarm.io` group.

## Run it

You need OrbStack with Kubernetes turned on (`orb start k8s`), `kubectl`, `helm` (3 or 4), and [`task`](https://taskfile.dev/docs/installation). The pods use about 1.2 GB of memory when idle.

```console
cd k8s-monitoring
task up
```

It takes two or three minutes the first time and ends with a list of addresses. OrbStack makes the `cluster.local` ones work in your Mac's browser, with no port-forwarding. `task password` prints the Grafana password; the user is `admin`.

Then try it:

1. Open ntfy at <http://localhost:8090/alerts> and allow notifications.
2. Run `task demo:on`. In about a minute, two alerts reach ntfy. Shortly after, they reach the official Alertmanager's email in Mailpit, at <http://mailpit.monitoring.svc.cluster.local:8025>.
3. Run `kubectl apply -f examples/silence-personal.yaml`. `DemoWarning` is now suppressed on the personal Alertmanager and still active on the official one.
4. Open the *Lab / Alerting overview* dashboard in Grafana to compare the two.
5. Run `task demo:off`. The "resolved" messages follow in about five minutes.

Every command names the `orbstack` context, so your current `kubectl` context doesn't matter and this can't reach a real cluster by accident. For a different local cluster, use `task up KUBE_CONTEXT=<name>`. Plain `kubectl` commands in this file do use your current context, so switch to `orbstack` first.

| Command | What it does |
| --- | --- |
| `task up` | Installs or upgrades everything. Safe to repeat. |
| `task manifests` | Applies only `manifests/`. Quick, for trying out changes. |
| `task status` | Shows pods, silences and dashboards |
| `task urls` | Lists the addresses again |
| `task check` | Checks the files, without a cluster |

> [!NOTE]
> This was tested on k3s 1.34 on Linux, with Helm 3 and 4, not on OrbStack itself. OrbStack's cluster is also based on k3s, and every image is published for Apple silicon. The parts specific to OrbStack (the `cluster.local` addresses and ntfy on `localhost`) come from [its documentation](https://docs.orbstack.dev/kubernetes/).

## How the monitoring is set up

```mermaid
flowchart LR
  targets["Pods, nodes, probes"] --> prom["Prometheus"]
  ingress["Ingress namespaces"] --> edge["Edge Prometheus"]
  prom --> thanos["Thanos Query"]
  edge --> thanos
  thanos --> grafana["Grafana"]

  prom -- every alert --> official["Official Alertmanager"]
  prom -- every alert --> personal["Personal Alertmanager"]
  official --> mailpit["Email (Mailpit)"]
  personal --> ntfy["ntfy"]
  personal -. optional .-> pushover["Pushover"]

  so1["silence-operator (official)"] --> official
  so2["silence-operator (personal)"] --> personal
  go["grafana-operator"] --> grafana
```

| Part | What it does | Where |
| --- | --- | --- |
| [kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack) | Installs the Prometheus Operator, Prometheus, the official Alertmanager, Grafana, node-exporter and kube-state-metrics | `values/kps.yaml` |
| Edge Prometheus | Scrapes only the `traefik` and `ingress-nginx` namespaces, whose metrics are the most numerous. It's empty until you install an ingress controller. | `manifests/edge-prometheus` |
| Thanos Query | One address that queries both Prometheus instances. Grafana uses it. | `values/thanos.yaml` |
| Blackbox exporter | Checks that URLs respond. Each check is a `Probe` resource. | `values/blackbox-exporter.yaml`, `manifests/probes` |
| silence-operator, twice | Turns `Silence` resources into silences | `values/silence-operator-*.yaml` |
| grafana-operator | Turns `GrafanaDashboard` resources into dashboards | `values/grafana-operator.yaml`, `manifests/dashboards` |
| Personal Alertmanager and ntfy | Your sandbox | `manifests/alertmanager-personal`, `manifests/ntfy` |
| Mailpit | A fake inbox. No email leaves the cluster. | `manifests/mailpit` |

Chart versions are in [`versions.env`](versions.env).

To monitor your own app, create a `ServiceMonitor`, `PodMonitor`, `Probe` or `PrometheusRule` in any namespace. Prometheus finds them all, with no special labels.

### Differences from the reference setup

| | Reference | Here |
| --- | --- | --- |
| Long-term storage | Mimir on S3, in production only | None. Prometheus keeps 3 days. |
| Email | A real mail relay | Mailpit |
| Ingress | Grafana behind Traefik | None needed |
| Blackbox exporter | Installed by Terraform, with a proxy for checks from outside the network | Installed with Helm, no proxy |
| Sizes | Up to 8 GB for one component | Small |
| Alert rules | Ignored without a `release` label | Always loaded |
| Silences, dashboards | Mostly made in the UI | Custom resources |

To add Mimir, install the `mimir-distributed` chart with an S3-compatible store, then add a `remoteWrite` entry under `prometheusSpec`. It needs several more GB of memory.

## Official and personal Alertmanager

Prometheus sends every alert to both. Each one decides on its own what to group, silence and send, so nothing you do to yours affects the official one.

| | Official | Personal |
| --- | --- | --- |
| Namespace | `monitoring` | `monitoring-personal` |
| Installed by | kube-prometheus-stack, like the reference setup | An `Alertmanager` resource, run by the same Prometheus Operator |
| Configuration | `alertmanager.config` in `values/kps.yaml` | [`manifests/alertmanager-personal/config.yaml`](manifests/alertmanager-personal/config.yaml) |
| Sends to | Email, one route per environment namespace | ntfy, and Pushover if you turn it on |
| Silence label | `alertmanager: official` | `alertmanager: personal` |

This list in `values/kps.yaml` sends the alerts to both. It replaces the chart's default, so the official one has to be in it:

```yaml
prometheus:
  prometheusSpec:
    alertingEndpoints:
      - name: kps-kube-prometheus-stack-alertmanager
        namespace: monitoring
        port: http-web
      - name: alertmanager-personal
        namespace: monitoring-personal
        port: http-web
```

### Tinker with yours

Edit `config.yaml`, then:

```console
task am:check                          # is the file valid?
task manifests                         # apply it; it loads within a minute or two
task am:route -- severity=critical     # which receivers would this alert reach?
```

If you apply a broken file, Alertmanager keeps running the old configuration. The reason is in its log:

```console
kubectl logs -n monitoring-personal alertmanager-personal-0 -c alertmanager --tail 5
```

You can also run a different Alertmanager version from the official one: set `version` in [`alertmanager.yaml`](manifests/alertmanager-personal/alertmanager.yaml).

### Why silence-operator is installed twice

One install can only talk to one Alertmanager. The chart also names everything `silence-operator`, whatever you call the release, so two installs clash even in different namespaces, because `ClusterRole` names are shared by the whole cluster. The second install therefore turns off its own CRDs and RBAC, and [a small binding](manifests/alertmanager-personal/silence-operator-rbac.yaml) reuses the first one's role.

## Notifications: ntfy and Pushover

| | ntfy (on by default) | Pushover (optional) |
| --- | --- | --- |
| Runs | In your cluster | As a paid service |
| Cost | Free | A one-time fee per platform |
| Alert text goes to | Nobody else | Pushover's servers |
| Works when your cluster is down | No | Yes, but the Alertmanager that calls it is down too |
| Phones | Needs a network path to your Mac | Works anywhere |
| Emergency alerts that repeat until acknowledged | No | Yes |
| Alertmanager support | Webhook and a template | Built in |

### ntfy

ntfy can read Alertmanager's webhooks directly, so there's no bridge to run:

```yaml
receivers:
  - name: ntfy
    webhook_configs:
      - url: http://ntfy.monitoring-personal.svc.cluster.local:8090/alerts?template=alerts
```

`/alerts` is the topic. `template=alerts` is [`manifests/ntfy/alerts.yml`](manifests/ntfy/alerts.yml), which writes the title and message and turns `severity` into a priority.

- **Open it at `localhost`, not at its `cluster.local` address.** Browsers only allow notifications on HTTPS or `localhost`.
- **It has no login.** OrbStack only publishes the port on your Mac by default. Before you expose it, set `auth-default-access: deny-all` in [`server.yml`](manifests/ntfy/server.yml) and [create users](https://docs.ntfy.sh/config/#access-control).
- **To get alerts on a phone**, the phone must reach the server, for example over Tailscale. Set `base-url` to that address. An iPhone also needs `upstream-base-url: https://ntfy.sh` for instant delivery, which sends a message ID, not the text, through ntfy.sh.

### Pushover

1. Copy your user key from [pushover.net](https://pushover.net).
2. Create an app token at [pushover.net/apps/clone/prometheus](https://pushover.net/apps/clone/prometheus).
3. Run `task pushover:enable` and paste both. They go into a Secret in the cluster, not into Git or your shell history.

Critical alerts now go to Pushover as well as ntfy. `task pushover:disable` undoes it. The configuration is in [`manifests/alertmanager-personal/pushover`](manifests/alertmanager-personal/pushover/config.yaml).

It sets the priority to 1 (high). Alertmanager's default for a firing alert is 2 (emergency), which sounds every minute until you acknowledge it.

The routing was tested with made-up keys, so the first real message will be yours.

## Dashboards as custom resources

Prometheus has no dashboards of its own; Grafana draws them. The [Grafana Operator](https://grafana.github.io/grafana-operator/docs/) adds a `GrafanaDashboard` resource and copies it into the Grafana you already have:

```yaml
apiVersion: grafana.integreatly.org/v1beta1
kind: GrafanaDashboard
metadata:
  name: my-dashboard
  namespace: monitoring
spec:
  instanceSelector:
    matchLabels: {grafana: kps} # the Grafana in manifests/dashboards/grafana.yaml
  folderRef: lab
  json: |
    {
      "title": "My dashboard",
      "uid": "my-dashboard",
      "panels": []
    }
```

[`alerting-overview.yaml`](manifests/dashboards/alerting-overview.yaml) is a complete example. To make your own:

1. Build it in the Grafana UI, which is the easy way to design one.
2. Export the JSON, and paste it into a file like the one above.
3. Add the file to `manifests/dashboards/kustomization.yaml` and run `task manifests`.
4. Check it with `kubectl get grafanadashboards -A`.

From then on, edit the file. The operator overwrites changes made in the UI. Give each dashboard a fixed `uid`, so that links to it keep working.

Instead of `json`, a dashboard can come from grafana.com or a ConfigMap:

```yaml
  # A published dashboard. `datasources` fills in the "import" question.
  grafanaCom: {id: 7587, revision: 3}
  datasources:
    - {inputName: DS_SIGNCL-PROMETHEUS, datasourceName: Prometheus}
```

```yaml
  # JSON in its own file, which editors and reviewers handle better
  configMapRef: {name: my-dashboard, key: dashboard.json}
```

For a dashboard that lives beside an app in another namespace, add `allowCrossNamespaceImport: true`, and use `folder: <title>` instead of `folderRef`. The operator also has `GrafanaFolder`, `GrafanaDatasource` and alerting resources. This lab uses a `GrafanaDatasource` for the personal Alertmanager.

### Compared with labelled ConfigMaps

The reference setup loads any ConfigMap labelled `grafana_dashboard: "1"`. That still works here, and the chart's own dashboards use it.

| | Labelled ConfigMap | `GrafanaDashboard` |
| --- | --- | --- |
| Extra software | None | An operator |
| If Grafana rejects it | Only Grafana's log says so | The resource's status says so |
| Folders and data sources | By annotation, or not at all | Their own resources |
| Dashboards from grafana.com | Copy the JSON | Give the ID |
| More than one Grafana | No | Yes |

If you only need a few dashboards in one Grafana, the ConfigMap is enough.

## Moving into ArgoCD or Terraform

`task up` is good for learning, but nobody can see from Git what is really installed. Both of the next steps are in this folder and tested. They use the same `values/` files, so you can switch without rewriting anything. **Use only one at a time for the same resources**, or they'll undo each other's changes.

### Moving into ArgoCD

[`argocd/`](argocd/) has one Application per chart and one for `manifests/`. Push your branch first, because ArgoCD reads from GitHub, then:

```console
task argocd:install                 # follows your current branch
REVISION=main task argocd:install   # follows main
```

- **It takes over what `task up` installed**, without restarting anything, because the release names are the same.
- **On an empty cluster it installs everything.** Some Applications show errors for the first few minutes, until the CRDs they need exist. ArgoCD keeps retrying.
- **Deploy by pushing to Git.** ArgoCD checks every three minutes or so. `task up` refuses to run while ArgoCD is in charge.
- **It reverts manual changes**, but only to fields that are in Git.
- **Deleting a file doesn't delete the resource**, because `prune` is off. Turn it on once you trust the setup.
- **For Pushover**, change the path in `argocd/apps/manifests.yaml` to `k8s-monitoring/manifests-pushover`, and create the Secret with `scripts/pushover-secret.sh orbstack`.
- **Helm still lists the releases.** Its records are now out of date. Leave them if you might go back; otherwise delete the Secrets labelled `owner=helm`.

To go back, run `task argocd:release` and then `task up ADOPT=true`, which lets Helm take over what ArgoCD installed.

### Moving into Terraform

[`terraform/`](terraform/) installs the same charts and reads the versions from `versions.env`. It doesn't adopt an existing install, so run `task down` first and delete the namespaces ([Uninstall](#uninstall)).

```console
cd terraform
terraform init
terraform apply
cd .. && task manifests
terraform -chdir=terraform output -raw grafana_password
```

Terraform doesn't manage what's inside `manifests/`. It checks a custom resource against its CRD while planning, and on the first run those CRDs don't exist yet.

### Trade-offs

| | ArgoCD | Terraform |
| --- | --- | --- |
| Notices drift | All the time, and can fix it | Only when someone runs `plan` |
| Preview before a change | A diff in the UI, usually after merging | `plan`, before merging |
| Cloud resources (buckets, IAM, DNS) | No | Yes, its main strength |
| Custom resources (silences, dashboards) | A natural fit | Awkward, because of the CRD order |
| Secrets | Needs Sealed Secrets, External Secrets or similar | Can create them, but they end up in the state file |
| Who can deploy | Anyone who can merge | Anyone with cluster and state access |
| When it breaks | Needs a working cluster | Runs from anywhere, so it can rebuild a cluster |
| Pace that suits it | Several changes a day | A few changes a month |

### Using both

Split by what each is good at, and give every resource exactly one owner:

| Layer | Owner | Examples |
| --- | --- | --- |
| Cloud | Terraform | Buckets, IAM roles, DNS |
| Cluster platform | Terraform, or ArgoCD once it's trusted | ArgoCD itself, CRDs, Helm charts |
| Day to day | ArgoCD | Silences, dashboards, alert rules, routes, probes |

To see it here, let Terraform install the charts and hand `manifests/` to ArgoCD:

```console
terraform apply -var argocd_manifests=true -var git_revision=main
```

**For the reference setup**, which already keeps its cloud resources and blackbox exporter in Terraform, a sensible order is:

1. Leave the cloud resources in Terraform.
2. Give ArgoCD the custom resources first: rules, monitors, dashboards, silences. That's low risk, and it's where Git helps most.
3. Move the hand-installed Helm releases into ArgoCD, on the test cluster first. They're adopted in place, as here.
4. Pass values such as IAM role names from Terraform to ArgoCD through Git or an annotation on ArgoCD's cluster Secret, not by copying them by hand.

## Tips for improving the reference setup

Most useful first. The first three are problems you can't see from the outside.

### Things that silently don't work

1. **The metric-dropping rules drop nothing.** They're written as extra scrape jobs named after the real ones, but an extra job doesn't change an existing one, and these have no targets. They also use `labeldrop` with metric names, and `labeldrop` compares against *label* names. Both were tested here: no metrics were dropped. Put the rule on the `ServiceMonitor` that collects the metric. The chart has a setting for each of its own:

   ```yaml
   kubelet:
     serviceMonitor:
       cAdvisorMetricRelabelings:
         - action: drop
           sourceLabels: [__name__]
           regex: container_blkio_device_usage_total|container_memory_failures_total
   ```

   Two cautions. Setting this list replaces the chart's own list of useful rules, so copy those in too. And add yours a few at a time: a dashboard may use some of these metrics, because until now none were really dropped.

2. **No alert can fire on ingress metrics.** The second Prometheus is connected to Alertmanager but loads no rules, and the main one doesn't have those metrics. Give the second one a `ruleSelector`, for example `matchLabels: {prometheus: edge}`, with `ruleNamespaceSelector: {}`, and label the rules to match.

3. **Rules without the `release` label are ignored without a warning**, although monitors and probes don't need one. Set `ruleSelectorNilUsesHelmValues: false`.

### Alerts and notifications

4. **Use the Watchdog alert.** It always fires, to prove that alerting works. Today it goes to the default inbox, where nobody would notice it stop. Send it every few minutes to a service such as [healthchecks.io](https://healthchecks.io), which alerts you when it goes quiet.
5. **Make the default receiver a team address**, not one person's.
6. **Group by `alertname` and `namespace`, not `job`.** Most Kubernetes alerts share one job (kube-state-metrics), so unrelated problems arrive as one email.
7. **Route on `severity`.** Critical and warning alerts currently go to the same place in the same way.
8. **Fix the links in notifications.** Alertmanager's and Prometheus's external URLs have no DNS name, and Grafana's `root_url` comes out as `http://…:3000`. Write the full public `https://` address for Grafana, and publish the other two behind single sign-on.
9. **Watch for missing metrics.** A rule such as `consumer_count == 0` stays quiet if the exporter itself is gone. Add an `absent()` rule.
10. **Combine copied rules.** One rule per queue can be a single rule, because the queue name is already a label. Use the `summary` and `description` annotations, which every notification template understands.
11. **Run two or three Alertmanagers in different zones.** With one, a node restart means no alerts.

### Installing and upgrading

12. **Share one values file between clusters**, plus a small one per cluster. The two files are about 260 lines and nearly the same, and one has already drifted: production Grafana signs its email as the test cluster.
13. **Set `grafana.deploymentStrategy.type: Recreate`.** That replaces scaling Grafana to 0 and back by hand after each upgrade.
14. **Use `grafana.admin.existingSecret`** instead of `--set grafana.adminPassword`, which leaves the password in the shell history.
15. **Compare before upgrading**, with the [helm-diff](https://github.com/databus23/helm-diff) plugin, or move to ArgoCD.
16. **Plan to replace the Thanos chart.** Bitnami no longer updates it. Where both Prometheus instances already write to Mimir, Grafana could use Mimir and Thanos could go. Elsewhere, a small Deployment is enough, since only the query component runs.
17. **Set the `cluster` label with `externalLabels` on both Prometheus instances.** Now only one adds it, and only on the way to Mimir.

### Dashboards and data sources

18. **Move the hand-made dashboards and data sources into `GrafanaDashboard` and `GrafanaDatasource` resources.** `valuesFrom` reads credentials from a Secret, so migration scripts and password files aren't needed.
19. **Stop mapping IP addresses to node names by hand.** Add the node name to the metrics with a relabeling on the node-exporter `ServiceMonitor`, and new nodes show up correctly by themselves:

    ```yaml
    prometheus-node-exporter:
      prometheus:
        monitor:
          relabelings:
            - sourceLabels: [__meta_kubernetes_pod_node_name]
              targetLabel: node
    ```

## Uninstall

```console
task down
```

If ArgoCD manages the lab, run `task argocd:release` and `task up ADOPT=true` first, so that Helm knows what to remove. With Terraform, use `terraform destroy`; if you applied `manifests/` with the Taskfile, delete those first with `kubectl delete -k manifests`.

`task down` keeps the namespaces, the CRDs, and the Prometheus and Alertmanager volumes. To remove those too, check that nothing else in your cluster uses them, then:

```console
kubectl delete namespace monitoring monitoring-personal
kubectl get crd -o name | grep -E '(monitoring.coreos.com|integreatly.org|giantswarm.io)$' | xargs kubectl delete
kubectl delete service -n kube-system kps-kube-prometheus-stack-kubelet # made by the Prometheus Operator
```

Always remove `Silence` and `Grafana*` resources while their operators still run, as `task down` does. The operators have to confirm each deletion, and without them the namespace gets stuck in `Terminating`.

## Troubleshooting

| Problem | Try |
| --- | --- |
| `task up` says other operators are installed | Something else already runs a Prometheus, Grafana or silence operator. Two would fight over the same resources. |
| A silence does nothing | Run `task silences` and check the `ALERTMANAGER` column. Then compare its matchers with the alert's labels in the Alertmanager UI. |
| No browser notifications from ntfy | Open it at `localhost:8090`, and allow notifications in the browser and in macOS settings. |
| ntfy isn't on `localhost:8090` | Run `task forward:ntfy`. |
| `cluster.local` addresses don't open | They need OrbStack. Elsewhere, use `kubectl port-forward`. |
| A dashboard is missing | Run `kubectl describe grafanadashboard <name> -n monitoring`. |
| An alert doesn't resolve after you delete its rule | Wait. Alertmanager keeps it for four minutes after Prometheus stops sending it. |
