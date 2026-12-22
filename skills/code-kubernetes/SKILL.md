---
name: code-kubernetes
description: "[code] Write and review Kubernetes manifests and Helm charts/values: workloads, securityContext, probes, resources, labels, PDBs, per-environment values files, and validating them offline or with a server dry-run. Use when creating or editing Kubernetes YAML or Helm values."
---

# Kubernetes manifests and Helm

Running anything against a live cluster is `ops-kubernetes`.

## Writing manifests

- Pin images by tag **and** preferably digest; never `latest`.
- Every container: `resources.requests` (and memory `limits`), `readinessProbe`,
  `livenessProbe` only if restart actually helps.
- `securityContext`: `runAsNonRoot: true`, `allowPrivilegeEscalation: false`,
  `readOnlyRootFilesystem: true`, drop `ALL` capabilities — relax only with a comment saying why.
- Labels: `app.kubernetes.io/name`, `instance`, `part-of`, `managed-by`.
- PodDisruptionBudget for anything with more than one replica; topology spread for HA. A PDB
  that allows zero disruptions blocks GlueKube upgrades (the drain has no timeout), so set
  `maxUnavailable` or a `minAvailable` below the replica count.
- Prefer Helm values over forking a chart. Keep a values file per environment and comment
  each override with why it differs from the chart default.
- No secrets in manifests or values files. Reference a Secret or an external secret store.
- YAML: quote strings that look like numbers, booleans or octal (`"0644"`, `"yes"`, `"1.20"`).

## Validate

```sh
helm lint <chart> && helm template <release> <chart> -f values.yaml
kubeconform -strict -summary <file>        # if installed; offline schema check
kubectl apply --dry-run=server -f <file>   # needs a cluster (read-only); catches admission/CRD errors
kubectl diff -f <file>
```

Say which of these you ran and which you could not (tool missing, no cluster).
