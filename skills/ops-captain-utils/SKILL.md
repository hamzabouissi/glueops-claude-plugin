---
name: ops-captain-utils
description: "[ops] Upgrade and inspect a GlueOps captain (cluster) with the captain-utils CLI from its captain repo: versions diff, platform-crds check/apply, Argo CD upgrade, glueops-platform upgrade, AWS EKS addons/nodepools/kubernetes version, Calico on EKS, unhealthy pods, app chart preflight. Also stuck Helm releases (pending-install/pending-upgrade). Use for any captain upgrade or platform version task."
---

# captain-utils

`captain-utils` (GlueOps/captain-utils, installed in the codespace image) upgrades and inspects
a captain from the **root of its captain repo**, using the current kube context. Its README in
that repo is the reference. `captain-utils menu` is the human menu; agents use the subcommands.
The old name `captain_utils` still works.

Get the captain repo with `gluekube-ssh clone <fqdn>` (see `ops-gluekube-ssh`), and API access
with `gluekube-ssh kubectl <fqdn> --detach`.

## Rules for agents

- Run from the captain repo root, or pass `--captain-dir`. Pass `--kube-context` explicitly, and
  first say which context and captain you are on.
- **Use `-o json`.** stdout is one JSON object (or an array for `versions diff` / `pods list`),
  status and helm text go to stderr. A failure still prints the object with `error` set.
- **Exit codes:** 0 done or nothing to do · 1 failed (for `crds check`: drift) · 2 usage error,
  including a missing `--version` or `--yes` without a terminal (for `crds check`: any failure)
  · 3 declined, nothing changed · 130 interrupted.
- **`--yes` only after the person approved that exact change.** No env var approves.
- **Use `--no-diff` with `-o json` on upgrades whose output you keep.** helm-diff redacts only
  `kind: Secret`, so ConfigMap data and inline Argo CD Application values print in full. Never
  paste a full diff into a PR, issue or chat. Summarize it.
- In `versions diff -o json`, a row with `"current": "N/A"` and `ok: false` means the read
  failed (cluster unreachable or release absent), not drift.

## Read (safe)

```sh
captain-utils versions diff -o json             # current vs planned (VERSIONS/*.yaml)
captain-utils pods list -o json                 # unhealthy pods snapshot (--all for every pod)
captain-utils crds check --version V -o json    # exit 0 in sync, 1 drift, 2 failure
captain-utils platform diff --version V -o json --no-diff
captain-utils argocd diff --version V -o json --no-diff
app-chart-preflight --target X.Y.Z              # read-only; bump only ApplicationSets reported ok
```

Don't use `pods watch` without `--once`: it never returns.

## The upgrade order

`crds` → `argocd` → `crds` → `platform`. Argo CD's CRDs come from the platform-crds bundle and
the `argocd` step applies none, so CRDs go before and after it.

```sh
captain-utils crds check --version V -o json
captain-utils crds apply --version V --yes -o json          # mutates
captain-utils argocd diff --version A -o json --no-diff
captain-utils argocd upgrade --version A --yes -o json --no-diff   # mutates
captain-utils crds apply --version V --yes -o json          # mutates
captain-utils platform diff --version P -o json --no-diff
captain-utils platform upgrade --version P --yes -o json --no-diff # mutates
```

Show the person the check/diff result (`changed`, `diffLines`, the CRDs in `differs`,
`terminating`, `notOwned`) and get approval before each mutating step. Stop at the first
failure.

- CRDs are only ever **server-side applied**, never replaced: replace erases finalizers and
  orphans custom resources. Don't "fix" a CRD with `kubectl replace` or `kubectl delete`.
- `crds apply` is idempotent. After a partial failure or interrupt, fix the cause and re-run it.
  `crds check` says what is still out of sync.
- App chart bumps (`targetRevision` in `manifests/manifest.yaml`, one captain at a time) come
  after `app-chart-preflight` reports the ApplicationSet `ok`.

## AWS captains

- `captain-utils aws eks-addons|kubernetes|nodepools [--dry-run] -o json` **edit
  `terraform/kubernetes/main.tf` / `VERSIONS/aws.yaml` only**. Review the diff, commit, then run
  tofu as usual (`/plan-review` before apply). `nodepools` copies each pool at the new AMI,
  renaming `-N` → `-N+1`.
- `captain-utils aws calico upgrade --yes -o json` **deletes `aws-node` and installs Calico**.
  If it fails after the delete, the cluster has no CNI until Calico is installed: re-run it right
  away (it skips the delete when `aws-node` is already gone).

## A Helm upgrade failed or is stuck

Releases: `argocd` and `glueops-platform` in `glueops-core`, `calico` in `tigera-operator`.

- `"action": "failed"` → `helm status` / `helm history <release> -n <ns>`, fix, re-run the same
  command.
- `pending-install` / `pending-upgrade` is a lock and every re-run fails on it. captain-utils
  cannot clear it. First confirm from `helm history` that it is a dead run and not someone
  else's upgrade still going. Then, **with the person's approval**:
  - `pending-install`: `helm rollback <release> 1 -n <ns>`, then re-run.
  - `pending-upgrade`: `kubectl delete secret sh.helm.release.v1.<release>.v<N> -n <ns>` (N =
    the pending revision), then re-run.
