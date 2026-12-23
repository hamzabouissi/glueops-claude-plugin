---
description: Rotate GlueKube worker node pools onto new nodes. Adds replacement pools and detaches the old ones (PR 1), runs sync and unsticks its drain, then deletes the old pools (PR 2). Asks before every PR, apply, action and delete.
argument-hint: "<cluster fqdn> --profile prod|nonprod [pool,pool...]"
allowed-tools: Bash(python3:*), Bash(gluekube-ssh cluster show:*), Bash(gluekube-ssh action list:*), Bash(gluekube-ssh run list:*), Bash(gluekube-ssh run show:*), Bash(kubectl get:*), Bash(kubectl config current-context), Bash(git status:*), Bash(git diff:*), Bash(git log:*), Bash(mktemp:*), Bash(tofu plan:*), Bash(tofu init:*), Read, Grep, Glob
---

Rotate worker node pools. The flow is: new pools in, old pools detached, `sync` moves the
workloads, old pools deleted. Every step that changes something (PR, apply, action, kubectl
delete) needs the user's go-ahead for that exact step. Never skip a gate because an earlier
one was approved.

`R="${CLAUDE_PLUGIN_ROOT}/skills/ops-gluekube/scripts/rotation.py"`. Keep scratch files in
`T=$(mktemp -d)`, outside every repo. Use the `ops-gluekube-ssh` rules: `-o json`, an explicit
`--profile`, and `--yes` only after approval.

## Plans, PRs and applies (every step below that says "PR")

- **Plan to a file**: `tofu plan -input=false -out="$T/plan.out"` in the module root, then
  `/plan-review` on that file. The guard **denies** `tofu apply` without a plan file.
- **PR body**: `python3 "${CLAUDE_PLUGIN_ROOT}/skills/code-terraform/scripts/pr_plan.py" "$T/plan.out" --title "Plan" --out "$T/plan.md"`.
  It holds the plan-review summary and the redacted plan output. Put the step's own notes above
  it in `$T/pr.md`, show the user the whole body, then **ask** and run
  `git push -u origin <branch>` and `gh pr create --body-file "$T/pr.md"`. Redaction is best
  effort: if the body shows anything that looks like a secret, stop and tell the user. Never
  post it as is.
- **Merge**: the user merges, or approves `gh pr merge` (the guard asks, since a merge may
  apply through the pipeline).
- **Apply**: ask whether the pipeline applies on merge. If it does, wait for the user to say
  it's applied. If it's applied from here, pull the default branch and plan again to a new
  `$T/plan.out`. Run `/plan-review`, and check that its summary matches the PR's. Then **ask**
  and run `tofu apply "$T/plan.out"`.

## 0. Scope

1. Get from `$ARGUMENTS` or ask: the cluster FQDN, the profile, and which worker pools to
   rotate (default: every worker pool). Masters are never rotated here; that's `/rotate-masters`.
2. Find the repo and file that define this cluster's `node_pools` (`grep -rn node_pools`).
   Check `git status` is clean and the default branch is up to date. Say which module it uses
   (Proxmox, AWS, Hetzner).
3. Connect read-only: `gluekube-ssh kubectl <fqdn> --profile <p> --detach -o json`, then
   `kubectl config current-context`. Save `gluekube-ssh cluster show <fqdn> --profile <p> -o json`
   to `$T/cluster.json`. Every node must be Ready with none cordoned. If not, stop and report.

## 1. PR 1: add the new pools, detach the old

1. Names: `python3 "$R" names --role worker --pools <pools> --existing <every pool name>`.
   Show the mapping (`clusterwide -> clusterwide-1`, `x-1 -> x-2`).
2. Edit `node_pools`:
   - For each old pool, add a copy under the new name with the same role, count, slot or
     instance type, labels, annotations and taints.
   - Add `attached = false` to each old pool. Leave everything else on it unchanged.
   - Proxmox: do **not** copy `public_mac_addresses`. The old VMs still hold those MACs. Ask
     the user for the new pool's MACs or leave the list empty.
3. Proxmox: the old and new VMs run side by side until PR 2. Run `/waggle-capacity` for each
   new pool's slot and count. Stop if it doesn't fit.
4. Plan to `$T/plan.out` and run `/plan-review`. The only changes allowed are creates for the
   new pools, plus the attachment update that detaches the old ones. Anything else replaced or
   deleted is a stop.
5. Show the diff and the plan summary. **Ask:** open PR 1? Then create a branch
   `rotate-workers/<cluster>-add-pools` and commit. The body is the name mapping and the
   capacity result, then the plan section. Push and open the PR as described above.
6. Merge and apply as described above.

## 2. Check what sync will do

1. Refresh `$T/cluster.json`, then run:
   `python3 "$R" diff --mode sync --cluster-json "$T/cluster.json" --old-pools <old> --new-pools <new>`.
2. Exit 0 means: add exactly the new nodes, remove exactly the old ones. Exit 2: quote each
   STOP and don't run sync. Typical causes are an old pool still attached, or a node outside
   the rotated pools that would be removed.

## 3. Run sync and unstick the drain

1. `gluekube-ssh action list <fqdn> --profile <p> -o json` and find the action for `sync`.
   **Ask:** run sync on `<fqdn>`? Then start it in the background (Bash `run_in_background`):
   `gluekube-ssh action run <fqdn> "<sync action>" --profile <p> --yes --wait --timeout 4h -o json`.
2. While it runs, every 2 to 3 minutes, run
   `python3 "$R" watch --old-pools <old pools> --role worker` and report what changed:
   - **wait**: not evicted yet, or shutting down within its grace period. Do nothing.
   - **act**: eviction blocked by a PDB, terminating past its grace period, or Pending on a
     local volume of an old node. Show the exact commands it printed and **ask**, then run them.
     The commands are `kubectl delete pod <pod> -n <ns> --force`, with
     `kubectl delete pvc <pvc> -n <ns> --wait=false` first when the pod's local PV is on an old
     node.
   - **check**: Pending and unscheduled. Look at its events (`kubectl describe`), usually
     capacity, taints or a node selector the new pools lack.
   - **stop**: customer data on a local volume of an old node. Don't delete that pod or PVC,
     tell the user, and don't go on to PR 2 until the data is dealt with.
3. PVCs: only the platform's prometheus, loki and vault PVCs (namespace `glueops-core*`) may be
   deleted. Their data on that node is lost, and they rebuild from their other replicas.
   **Vault**: one pod at a time. Wait until the new pod is Ready, unsealed and back in the raft
   peers before the next one. Never delete a customer PVC, whatever the user's namespace or
   label conventions look like.
4. When the background run finishes, report its status. A failed run is not retried
   automatically (`MaxAttempts: 1`). Read `run show` and the bastion logs, then let the user
   decide.

## 4. Check the cluster

All nodes Ready, none cordoned. `diff --mode sync` shows nothing to add or remove. No old pool
node is left in `kubectl get nodes`. No pods are Pending. Run the `watch` once more; it should
come back empty. Stop here if anything is off.

## 5. PR 2: delete the old pools

1. Remove the old pools from `node_pools`.
2. Plan to `$T/plan.out` and run `/plan-review`. Deletes are expected only for the old pools' resources (VMs,
   AutoGlue servers and node pools, and on Proxmox their `waggle_pools`, which plan-review lists
   as STOP). Confirm each STOP and delete names an old pool. Anything of a new pool is a stop.
3. **Ask:** open PR 2? Use branch `rotate-workers/<cluster>-delete-old-pools`. The body lists
   the pods force-deleted and the PVCs deleted, then the plan section. Then merge and apply.
4. Final check as in step 4. Report the pools rotated, the force-deleted pods and the PVCs
   deleted, and both PR links.
