---
name: ops-gluekube
description: "[ops] Operate and upgrade GlueKube clusters (kubeadm, built by Ansible, driven by AutoGlue): running make targets/actions (setup, sync, upgrade-cluster, upgrade-control-plane, rotate-master-nodes, rotate-certs-with-config, defrag-etcd, migrate-*), checking them before they run, handling platform.json/.env/hosts.yaml, and debugging etcd, ctrp DNS or cloud-init on a live cluster."
---

# GlueKube operations

The GlueKube repo's `readme.md` is the source of truth and is detailed. Read the section for
the operation before you act. This skill is the map, plus the traps the readme warns about most.
Changing GlueKube's code is the `code-gluekube` skill. Reaching a cluster and starting actions
is `ops-gluekube-ssh`.

## How the pieces fit

```
opentofu-module-GlueKube-{AWS,HetznerCloud,Proxmox}   provisions VMs + bastion, registers them in AutoGlue
        │
AutoGlue ──ssh──> bastion ──docker run gluekube image──> make <target>
                                    │
             platform.json ──parser.py──> ansible/inventory/hosts.yaml + .env
                                    │
                         ansible/playbooks/*.yaml
```

- Playbooks reach nodes on **private** addresses, so they only work from the bastion (or a host
  inside that network). A `ping` failure from a workstation usually means "wrong network", not a
  broken node.
- In the container everything is under `/opt/gluekube`. On a checkout, `make .env` sets
  `GLUEKUBE_BASE_PATH` itself.
- Kubeconfig after setup: `ansible/playbooks/.kube/config`; on masters `/opt/kubernetes/.kube/config`.

## Invariants

- **Odd number of masters.** etcd quorum; `preflight.yaml` refuses an even count.
- **`ctrp.<domain>` is a multi-value DNS A record, not a load balancer.** It lists every master's
  private IP with a 60s TTL, updated through the AutoGlue API only by `sync` and
  `rotate-master-nodes`. A dead master stays in it until one of those runs.
- **`hosts.yaml` is the desired state.** `sync` diffs inventory host keys against
  `kubectl get nodes` names, exactly.
- **No etcd backup/restore path exists in the repo.** Before an upgrade, tell the user to take
  their own snapshot. `defrag-etcd` snapshots only for its own run.

## Before running an operation, check

| Target | Check first |
|---|---|
| any live-cluster target | `.env` regenerated from `platform.json` (`make .env`). Hand-written `.env` files may fail preflight or carry stale values. |
| `sync` | Run `/sync-precheck` (this skill's `scripts/sync_precheck.py`, from the GlueKube root) and show the user its output. Inventory names must match node names **character for character**, or `sync` drains, deletes and removes the etcd member of a healthy node. Exit 2 means stop; exit 1 means removals the user must confirm. |
| `upgrade-cluster` | Versions bumped in `.env` (a same-version `kubeadm upgrade apply` does nothing useful). No PDB that blocks drains, since the drain has no timeout and a failed drain leaves the node cordoned. An etcd snapshot exists. |
| `upgrade-control-plane` | Masters are still drained. Workers are replaced, not upgraded: add new ones, `sync`, cordon the old ones, remove them only once they are empty. |
| `rotate-certs-with-config` | Re-uploads `kubeadm-config` from the **current `.env` in full**, with the drift guard off. Read the "Report the configuration difference" output. Use `-e allow_config_change=false` to keep the guard on. It skips preflight. |
| `defrag-etcd` | Quiet period. Runs one member at a time, leader last. |
| `migrate-*` | One-off per pre-existing cluster; the target recreates components. Confirm the cluster actually needs it. |

The same checks apply when the target runs as an AutoGlue action (`gluekube-ssh action run`).
The IaC guard hook asks before each of these. Use the confirmation to show the user the checks,
not just the command.

## Node pool rotation

Replacing a pool's nodes with new ones goes through `/rotate-workers` and `/rotate-masters`.
The difference between the two:

- **Workers:** add the new pools (`<name>-N`) with `attached = false` on the old ones, then
  `sync`, then delete the old pools. The sync drain has no timeout. Pods blocked by a PDB, or
  pinned to a local volume on an old node, keep it waiting until someone force-deletes them.
  `scripts/rotation.py watch` names those pods. Only the platform's prometheus, loki and vault
  PVCs (`glueops-core*`) may be deleted, never a customer PVC.
- **Masters:** add the new pool and keep the old one **attached** (rotate-master-nodes runs from
  an old joined master). Then `rotate-master-nodes`, then detach the old pool in its own apply,
  then delete it. Detaching and deleting in one apply can fail with `nodepool_not_found` after
  the VMs are gone.
- Node hostnames are `<role>-<pool>-<index>`. Pool `x` doesn't own the nodes of `x-1`
  (`worker-x-1` belongs to `x`, `worker-x-1-0` to `x-1`).

## Debugging quick map

- Node won't come up → `playbooks/wait-for-cloud-init.yaml` state (`failed` means replace the
  node; inspect `/var/lib/cloud/instance/first-boot.json` and `/var/log/cloud-init-output.log`).
- API unreachable → resolve `ctrp.<domain>`; are all IPs live masters? Is the TTL elapsed?
- Cluster read-only / `NOSPACE` alarm → etcd hit `quota-backend-bytes`; see the readme's
  "defragmenting etcd" section.
- `sync` failed removing a master → usually etcd health; fix it and rerun. The node is kept
  until its etcd member is gone.
- A drain hung or failed during an upgrade → the node stays cordoned: `kubectl uncordon <node>`
  once the cause (usually a PDB) is fixed.
