---
name: code-gluekube
description: "[code] Change the GlueKube repo: Ansible playbooks/roles under ansible/, parser.py, the Makefile, the Dockerfile, Molecule scenarios and readme.md. Use when editing GlueKube code or the outputs of opentofu-module-GlueKube-* that feed its inventory."
---

# Changing GlueKube

General Ansible conventions are in `code-ansible`. Running GlueKube against a cluster is
`ops-gluekube`. This skill covers what is specific to GlueKube's code.

## Contracts with other systems

- **Make targets are an API.** AutoGlue runs them inside the container (`make <target>`, each
  AutoGlue action names one target). Renaming or removing a target, or changing what it does
  by default, is a breaking change for AutoGlue. Call it out in the PR.
- **`parser.py` output is an API.** It turns AutoGlue's `platform.json` into
  `ansible/inventory/hosts.yaml` and `.env`. The OpenTofu modules shape what lands in
  `platform.json`, so a changed module output name or shape is a cross-repo change.
- `/opt/gluekube` is the container `WORKDIR` and `parser.py`'s default `BASE_PATH`. Keep them
  in step.

## Rules for playbooks and roles

- Control-plane and etcd plays need `serial: 1` and a health check between members.
- Join/prepare tasks must stay gated on the node **not** already being in `kubectl get nodes`
  (`nodes_to_add`). An existing node must never be re-joined or reset.
- Decide control-plane membership from the node's `node-role.kubernetes.io/control-plane`
  label, never from the hostname (#506: `cp-1` was skipped and `master-of-puppets` drained).
- Node diffs must refuse to run against an empty `kubectl get nodes` result.
- Scratch state on the orchestrator goes in `/opt/kubernetes`; create the directory yourself
  rather than assuming `prepare-nodes` ran.
- Every playbook that changes the cluster ends with `record-versions.yaml`, which updates the
  `gluekube-versions` ConfigMap.
- Comments explain the failure a task prevents, often with the issue number. Keep that style.

## Adding a variable

An env-driven variable has to be added in every place, or it silently becomes an empty string
and fails much later:

1. `parser.py` (written from `platform.json`)
2. the `Dockerfile` `ENV` defaults, if it is a version pin
3. `playbooks/preflight.yaml`'s empty-check list
4. the readme's `.env` block

## Tests

- Molecule scenarios on Proxmox (`ansible/molecule/<scenario>`), one per workflow
  (`test-cluster`, `scale-cluster`, `rotate-master-nodes`, `upgrade-control-plane`, ...), each
  with its own bastion. They provision real VMs, so ask before running one.
- Local checks that are safe to run: `yamllint ansible/`, `ansible-playbook --syntax-check`.

## PR checklist

The repo's PRCHECKLIST asks: README up to date, tested end to end, AI feedback reviewed.
Update `readme.md` in the same change whenever a target, variable or behavior changes.
