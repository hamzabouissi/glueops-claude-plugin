---
name: ops-gluekube-ssh
description: "[ops] Reach GlueKube clusters through AutoGlue with the gluekube-ssh CLI: list orgs/clusters, ssh to the bastion or a node, get a kubeconfig and port-forward, the Ansible shell, trigger AutoGlue cluster actions and follow their runs, clone the captain repo. Also debugging an AutoGlue run on the bastion. Use for any task that needs access to a GlueKube cluster or an AutoGlue action/run."
---

# gluekube-ssh and AutoGlue runs

`gluekube-ssh` (GlueOps/gluekube-ssh, installed in the codespace image) is how you reach a
GlueKube cluster: it fetches keys from AutoGlue and goes through the bastion. Its README in that
repo is the reference. The bash `gluekube_ssh` and the old flags
(`--profile P --cluster FQDN --kubectl`) still work, but use the subcommands.

## Rules for agents

- **Always pass `-o json`.** stdout is one JSON object (status goes to stderr). Lists are `[]`,
  never `null`. A failure still prints the object with `error` set.
- **Exit codes:** 0 done, 1 failed, 2 usage error (also: a change without `--yes` and no
  terminal), 3 declined, 130 interrupted.
- **Always pass `--profile`** (`prod` / `nonprod`). With several profiles the tool refuses to
  guess, and you should not guess either. Say which profile and cluster you are using.
- **`--yes` only after the person approved that exact change on that exact cluster** (an
  action, replacing a kubeconfig they own, stopping a process on a port). No env var approves.
- Never read or print `~/.config/autoglue-ssh/config.json` (it holds API keys). Use
  `profile list`, which shows names and endpoints only.

## Read (safe)

```sh
gluekube-ssh profile list -o json
gluekube-ssh org list --profile nonprod -o json
gluekube-ssh cluster list --profile nonprod -o json
gluekube-ssh cluster show <fqdn> --profile nonprod -o json      # bastion, nodes: role, hostname, IPs
gluekube-ssh action list <fqdn> --profile nonprod -o json
gluekube-ssh run list <fqdn> --profile nonprod -o json
gluekube-ssh run show <fqdn> <run-id> --profile nonprod -o json
```

## Reach the cluster

```sh
# API access for kubectl: writes ~/.kube/config (0600) pointing at 127.0.0.1:6443, forward in background
gluekube-ssh kubectl <fqdn> --profile nonprod --detach -o json
gluekube-ssh port-forward stop                                    # when done

# Run a command on a node (first master by default; --node <hostname> exact, or --bastion)
gluekube-ssh ssh <fqdn> --profile nonprod -o json -- 'kubectl get nodes -o wide'

# One Ansible command in a container with the cluster's inventory (bastions, masters, workers)
gluekube-ssh ansible <fqdn> --profile nonprod -o json -- "ansible workers -m raw -a 'df -h /'"
```

- The words after `--` are joined and parsed again by the remote shell. Quote a command with
  pipes or globs as one argument.
- What you run through `ssh -- ...` or `ansible -- ...` is a real command on a real node. The
  same read/mutate rules as `ops-kubernetes` apply, and the IaC guard checks the inner command.
- `kubectl --kubeconfig <path>` writes elsewhere. `$KUBECONFIG` is **not** read by this tool.
- Replacing a `~/.kube/config` it did not write asks first and keeps a `config.bak-<time>`.

## Cluster actions (mutate the cluster)

An AutoGlue action runs one GlueKube make target on the cluster (after `make ping-servers`).

```sh
gluekube-ssh action run <fqdn> "<action label or id>" --profile nonprod --yes --wait -o json
```

1. Do the `ops-gluekube` pre-run checks for that target first (for `sync`: `/sync-precheck`).
2. Get the person's approval for this action on this cluster, then pass `--yes`.
3. With `--wait`, exit 0 means the run **succeeded**. Anything else is exit 1 with the last run
   and the reason in `error`. The default `--timeout` is 30m; a GlueKube upgrade can take longer,
   so then follow up with `run show <fqdn> <run-id> --wait -o json`.

Runs are **not retried** by AutoGlue (`MaxAttempts: 1`): they are not safely repeatable. A
failed run needs a human to read the logs and decide; don't re-run it on your own. A run stuck
in `queued` usually means no AutoGlue worker is consuming the `clusters` queue.

## Debugging a run on the bastion

```sh
gluekube-ssh ssh <fqdn> --bastion --profile nonprod -o json -- \
  'docker ps -a --filter label=autoglue.cluster=<clusterID> --format "{{.ID}} {{.Status}} {{.Label \"autoglue.run\"}}"'
gluekube-ssh ssh <fqdn> --bastion --profile nonprod -o json -- 'docker logs --tail 200 <container>'
```

The run's input is `$HOME/autoglue/clusters/<clusterID>/payload.json` (mounted as
`/opt/gluekube/platform.json`). It contains credentials: inspect its shape (`jq 'keys'`), never
print it.

## Captain repository

`gluekube-ssh clone <fqdn> --profile <p> -o json` clones the cluster's captain repo with `gh`
(`production-captains` org for the hosted `.com` API, `development-captains` otherwise). On an
existing checkout it only fetches and reports `clean`, `ahead`, `behind`. Then use
`ops-captain-utils` from that directory.

## AutoGlue-cli

`AutoGlue-cli` is an older interactive menu with no JSON output. Its default endpoint is
**production**. Prefer `gluekube-ssh` for anything an agent does.
