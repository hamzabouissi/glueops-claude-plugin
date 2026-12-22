---
description: Rotate a GlueKube control plane onto new masters. Adds a new master pool (PR 1), runs rotate-master-nodes, detaches the old pool (PR 2), then deletes it (PR 3). Asks before every PR, apply and action.
argument-hint: "<cluster fqdn> --profile prod|nonprod"
allowed-tools: Bash(python3:*), Bash(gluekube-ssh cluster show:*), Bash(gluekube-ssh action list:*), Bash(gluekube-ssh run list:*), Bash(gluekube-ssh run show:*), Bash(kubectl get:*), Bash(kubectl config current-context), Bash(git status:*), Bash(git diff:*), Bash(git log:*), Bash(dig:*), Bash(mktemp:*), Bash(tofu plan:*), Bash(tofu init:*), Read, Grep, Glob
---

Rotate the master pool. The order matters and comes from GlueKube's own e2e test:

1. Add the new pool and **keep the old one attached**. `rotate-master-nodes` runs on the
   `masters` group and needs an old, joined master to run from. Detached too early, the
   inventory holds only new masters that haven't joined yet.
2. Run `rotate-master-nodes`. It swaps masters in one at a time (3-4-3) and updates ctrp DNS.
3. Detach the old pool in an apply of its own.
4. Delete the old pool. If 3 and 4 share one apply, OpenTofu can delete the pool before it
   detaches it. AutoGlue then answers `404 nodepool_not_found` after the VMs are already gone.

Every step that changes something needs the user's go-ahead for that exact step.
`R="${CLAUDE_PLUGIN_ROOT}/skills/ops-gluekube/scripts/rotation.py"`, scratch files in
`T=$(mktemp -d)`. Use the `ops-gluekube-ssh` rules.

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

1. Get from `$ARGUMENTS` or ask: the cluster FQDN and the profile. Find the repo and file that
   define `node_pools`. Check `git status` is clean and the default branch is up to date.
2. Connect read-only: `gluekube-ssh kubectl <fqdn> --profile <p> --detach -o json`, then
   `kubectl config current-context`. All nodes must be Ready.
3. Check etcd on a master (read-only):
   `gluekube-ssh ssh <fqdn> --node <master> --profile <p> -o json -- 'sudo ETCDCTL_API=3 etcdctl --cacert=/etc/kubernetes/pki/etcd/ca.crt --cert=/etc/kubernetes/pki/etcd/server.crt --key=/etc/kubernetes/pki/etcd/server.key endpoint health --cluster'`.
   Every member must be healthy. The member count must equal the master count and be odd.
   Otherwise stop.

## 1. PR 1: add the new master pool

1. Name: `python3 "$R" names --role master --pools <old pool> --existing <every pool name>`.
2. Add the new pool: role `master`, the **same odd count** as the old one, the same slot or
   instance type, labels, annotations and taints. Don't add `attached` to either pool.
   Proxmox: don't copy `public_mac_addresses`.
3. Proxmox: run `/waggle-capacity` for the new pool's slot and count.
4. Plan to `$T/plan.out` and run `/plan-review`. Only creates are allowed, plus the in-place update of the ctrp
   record set, which gains the new masters' IPs. Any delete or replace is a stop.
5. **Ask:** open PR 1? Use branch `rotate-masters/<cluster>-add-pool`, with the etcd health
   result and the plan section in the body. Then merge and apply as described above.
6. Until step 2 has run, **don't run `sync`**. The cluster now has an even number of masters in
   its inventory.

## 2. Run rotate-master-nodes

1. Refresh `$T/cluster.json` (`gluekube-ssh cluster show ... -o json`), then run:
   `python3 "$R" diff --mode masters --cluster-json "$T/cluster.json" --old-pools <old> --new-pools <new>`.
   Exit 2: quote the STOPs and don't continue.
2. **Ask:** run rotate-master-nodes on `<fqdn>`? Then start it in the background:
   `gluekube-ssh action run <fqdn> "<rotate-master-nodes action>" --profile <p> --yes --wait --timeout 3h -o json`.
3. While it runs, check about every 3 minutes with
   `kubectl get nodes -l node-role.kubernetes.io/control-plane` and report each master that
   joins or leaves. Don't touch etcd or the nodes while it runs.
4. A failed run is not retried (`MaxAttempts: 1`). Read `run show` and the bastion logs, check
   etcd health on a **new** master, and let the user decide. Never re-run it on your own: a
   half-finished 3-4-3 needs a human to look at the etcd member list first.

## 3. Check the control plane

- The control-plane nodes are exactly the new pool's (`master-<new pool>-N`).
- etcd: run the step 0.3 command with `--node <new master>` (the default "first master" can
  still be an old, removed one). Expect healthy members, as many as new masters, and no old one.
- ctrp DNS: `dig +short <ctrp record>` resolves to the new masters. DNS is rewritten by the run
  with a 60 s TTL.

Stop here if anything is off. The old VMs are still there.

## 4. PR 2: detach the old master pool

1. Add `attached = false` to the old master pool and change nothing else.
2. Plan to `$T/plan.out` and run `/plan-review`. Expected: one in-place update of `autoglue_cluster_node_pools`
   (plan-review lists it as a detach), and nothing else. Any VM, server or pool change is a stop.
3. **Ask:** open PR 2? Use branch `rotate-masters/<cluster>-detach-old-pool`, with the step 3
   check results and the plan section in the body. Then merge and apply.

## 5. PR 3: delete the old master pool

1. Remove the old master pool from `node_pools`.
2. Plan to `$T/plan.out` and run `/plan-review`. Expected: deletes of the old pool's VMs, servers, node pool (and
   on Proxmox its `waggle_pools`, listed as STOP), plus the ctrp record set narrowing to the
   new IPs. There must be **no** change to `autoglue_cluster_node_pools`. If there is one, PR 2
   isn't applied; stop.
3. **Ask:** open PR 3? Use branch `rotate-masters/<cluster>-delete-old-pool`, with the plan
   section in the body. Then merge and apply.
4. Final check: step 3 again, all nodes Ready. Report the old and new masters and the three PR
   links.
