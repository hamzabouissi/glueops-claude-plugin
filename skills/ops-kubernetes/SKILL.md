---
name: ops-kubernetes
description: "[ops] Work on a live Kubernetes cluster safely: kubectl/helm against a cluster, troubleshooting pods, nodes, networking (Calico), DNS, certificates and the control plane. Use when inspecting or debugging a running cluster, or before any command that changes one."
---

# Kubernetes operations

Writing manifests and Helm values is `code-kubernetes`. GlueKube-specific operations are
`ops-gluekube`. Captain (platform) upgrades are `ops-captain-utils`.

## Safety first

- Before any `kubectl`/`helm` command, run `kubectl config current-context` and tell the user
  which cluster you are on. GlueKube kubeconfigs from `gluekube-ssh` point at
  `https://127.0.0.1:<port>` through a forward, so the context name is what tells clusters apart.
- Read-only is free: `get`, `describe`, `logs`, `events`, `top`, `helm list/status/get/history`,
  `helm template`, `kubectl diff`.
- Ask before anything that mutates: `apply`, `delete`, `edit`, `patch`, `scale`, `rollout
  restart`, `drain`, `cordon`, `helm install/upgrade/uninstall/rollback`. Show the `kubectl diff`
  or `helm template` output first.
- Never print Secret data (`-o yaml` on a Secret, `base64 -d`). Show key names only.

## Debugging playbook

Work top-down and stop when you find the cause:

1. `kubectl get events -A --sort-by=.lastTimestamp | tail -30`
2. Pod not running → `kubectl describe pod` (scheduling, image pull, volume mounts), then
   `kubectl logs --previous` for CrashLoopBackOff.
3. Node problems → `kubectl describe node` (pressure, taints), then kubelet/containerd logs on
   the node (`journalctl -u kubelet`, reachable with `gluekube-ssh ssh <fqdn> --node <host>`).
4. Networking → is the Service selecting endpoints (`kubectl get endpointslices`)? Then CNI
   (Calico: `calico-node` pods, `kubectl get ippools`), then NetworkPolicies, then DNS
   (`kubectl run -it --rm dnstest --image=busybox:1.36 -- nslookup <svc>`).
5. Control plane → etcd health and certificate expiry (`kubeadm certs check-expiration`).

Report the cause with the evidence (the event or log line), then propose the fix.

## Helm release stuck

`pending-install` / `pending-upgrade` is a lock and every re-run fails on it. First confirm it
is a dead run, not someone else's upgrade still going (`helm history <release> -n <ns>`). Then
ask the user before clearing it. The recipes are in `ops-captain-utils`.
