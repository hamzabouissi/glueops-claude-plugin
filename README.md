# glueops-devops — Claude Code plugin

Skills, commands, a safety hook and a review agent for GlueOps infrastructure work.

Skills come in two lanes. Each one's name and description start with its lane, so Claude (and you)
can tell them apart:

- **`ops-*` — managing and upgrading clusters.** Running things against live clusters.
- **`code-*` — creating and updating code.** Changing repos, modules, playbooks and manifests.

## Ops: managing and upgrading clusters

| Skill | Covers |
|---|---|
| `ops-gluekube` | Running GlueKube make targets/actions safely: invariants (odd masters, ctrp DNS, no etcd backup), pre-run checks per target, debugging cloud-init/etcd/DNS |
| `ops-gluekube-ssh` | `gluekube-ssh`: profiles, clusters, ssh to bastion/nodes, kubeconfig + port-forward, the Ansible shell, AutoGlue actions and runs, debugging a run on the bastion, cloning the captain repo |
| `ops-captain-utils` | `captain-utils`: versions diff, the `crds → argocd → crds → platform` upgrade order, AWS EKS/Calico, app chart preflight, stuck Helm releases |
| `ops-kubernetes` | kubectl/helm safety rules and top-down live-cluster debugging (Calico) |

| Command | Does (read-only) |
|---|---|
| `/sync-precheck` | Diffs inventory vs `kubectl get nodes` the way `make sync` does; stops on name mismatches that would delete a healthy node, even master counts, role mismatches, duplicate IPs |

| Command | Does (changes things, asks at every step) |
|---|---|
| `/rotate-workers` | Worker pool rotation: PR 1 adds `<pool>-N` and sets `attached = false` on the old pools, `sync` runs while `rotation.py watch` finds stuck drains (force-deletes pods, deletes only prometheus/loki/vault PVCs), then PR 2 deletes the old pools |
| `/rotate-masters` | Master pool rotation: PR 1 adds the new pool (old stays attached), `rotate-master-nodes`, an etcd/ctrp check, then PR 2 detaches and PR 3 deletes the old pool |

## Code: creating and updating code

| Skill | Covers |
|---|---|
| `code-terraform` | OpenTofu-first modules: pinning, variables/validation, `tofu test` with mock providers, terraform-docs |
| `code-ansible` | Playbooks, roles, Molecule; idempotency, FQCN, quoted modes, `no_log`, rolling control-plane changes |
| `code-gluekube` | Changing the GlueKube repo: make targets and `parser.py` as APIs to AutoGlue, playbook rules, adding a variable everywhere it must go |
| `code-kubernetes` | Manifests and Helm values: images, probes, securityContext, PDBs, validation |
| `code-autoglue` | The `GlueOps/autoglue` provider and API auth: resources, attachments, secrets in state |
| `code-waggle` | The `glueops/waggle` provider: placement rules, bookable capacity, pool → placements → VM → vmid write-back |

| Command | Does (read-only) |
|---|---|
| `/plan-review` | Reviews a `tofu` plan: deletes/replacements with the attribute that forced them, plus GlueOps rules (replaced `waggle_pools`, deleted AutoGlue SSH keys/clusters, destroyed node VMs, shrinking pools, detached attachments) |
| `/waggle-capacity` | Replays Waggle's scheduler on live bookable capacity: where new VMs land, whether the pool fits (all-or-nothing), which resource runs out |

## Shared

| Component | What it does |
|---|---|
| command `/iac-review` | Opt-in multi-agent review (4 agents): three reviewers in parallel, then a verifier tries to disprove every finding that only one reviewer reported. Reports confirmed findings, edge cases (FYI) and rejected ones |
| agent `iac-reviewer` | Conventions and correctness lens, checked against the `code-*` skills. Also usable alone |
| agent `iac-security-reviewer` | Security lens: secrets, customer data, secrets reaching state/logs, supply-chain pinning, over-broad access |
| agent `iac-ops-reviewer` | Operational-safety lens (SRE/etcd): quorum, drains, VM/pool replacement, AutoGlue contracts, upgrade order |
| agent `iac-verifier` | Adversarial: returns CONFIRMED / EDGE CASE / REJECTED with evidence for each finding |
| hook `iac_guard` | Before a Bash call, asks for confirmation on infra-changing or secret-printing commands, and shows the kube-context and directory |
| hook `secret_guard` | Before Read/Grep, asks before opening a credential file |

### Models for the review agents

Each agent sets `model:` in its frontmatter: the three reviewers use `sonnet` (they're cheap
and run in parallel) and the verifier uses `opus`, so the work is checked by a different, stronger
model. To change them:

- edit `model:` in `agents/<name>.md` (`sonnet`, `opus`, `haiku`, `fable`, a full model ID, or
  `inherit` to use your session's model);
- or ask for it per run ("run /iac-review with the verifier on fable"): an explicit model on
  the Agent call overrides the frontmatter;
- or force one model for every subagent with `CLAUDE_CODE_SUBAGENT_MODEL=<model>` plus
  `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1`.

### What the guard asks about

- `tofu`/`terraform` apply, destroy, import, taint, force-unlock, state rm/mv/push
- mutating `kubectl` verbs (apply, delete, patch, drain, cordon, rollout restart, ...) unless `--dry-run`, and `kubectl get secret -o yaml|json`
- `helm` install/upgrade/uninstall/rollback unless `--dry-run`
- `ansible-playbook` without `--check`/`--syntax-check`; `molecule` create/converge/test/destroy
- GlueKube make targets (setup, sync, upgrade-*, rotate-*, migrate-*, defrag-etcd); `make sync` points to `/sync-precheck`
- `captain-utils` crds apply, platform/argocd upgrade, aws calico upgrade
- `gluekube-ssh` action run, profile remove, any `--yes`, and the command after `--` in `ssh`/`ansible`
- `curl`/`wget` POSTs to an AutoGlue `/clusters/{id}/actions/{id}/runs`
- `gh pr merge` (and a merge through `gh api`), `git push` to the default branch, and any force push, since a merge may trigger a pipeline apply
- `tofu apply <planfile>`: check that it's the plan that was reviewed

### What the guard denies

Denied, not asked, because a quick "yes" would lose data or skip the review. You can still run
them yourself with `! <command>`.

- `tofu`/`terraform apply` **without a saved plan file**. Run `tofu plan -out=FILE`, review it
  (`/plan-review`), then apply that file.
- `kubectl delete pvc` unless every PVC named is a platform prometheus, loki or vault PVC (namespace
  `glueops-core*`, policy in `hooks/pvc_policy.py`). Also denied: a PVC delete with no `-n`, or
  one using `--all`, `-A`, `-l`, `-f`, since the names can't be checked. Customer PVCs are never
  deleted by the agent.

### What the secret guard asks about

Reading these, with Read, Grep, or `cat`/`grep`/`jq`/`cp`/`curl -d @`/`< file` in Bash:
SSH private keys and `*.key` · kubeconfigs (`~/.kube/config`, `*.kubeconfig`,
`/etc/kubernetes/admin.conf`) · `~/.config/autoglue-ssh/config.json` · cloud credentials (AWS,
gcloud, Azure) · `~/.docker/config.json`, `gh` hosts, `.git-credentials`, `.netrc`,
`.vault-token` · `.env`, `.env.*` (not `.example`/`.sample`/`.template`) · `platform.json`,
`payload.json` · `*.tfstate`.

Also these commands: `gh auth token` · `kubectl config view --raw` · bare `env`/`printenv`
· `echo`/`printenv` of `*SECRET*`/`*TOKEN*`/`*API_KEY*`/`*PASSWORD*` variables · `vault`/`bao` reads ·
`tofu output -json/-raw` · `tofu show -json` · `tofu state pull/show`.

It asks, never denies: GlueKube work sometimes needs `.env` or `platform.json`, and you decide.
`source .env`, `make .env` and `*.pub` files pass without a prompt. Turn it off with
`GLUEOPS_SECRET_GUARD=off`. It is a seatbelt, not a security boundary: it can't see secrets in
arbitrary files.

### How the guards parse commands

It parses each segment of a compound command, so `kubectl get pods | grep apply` and
`git commit -m "tofu apply"` don't trigger it. Turn it off with `GLUEOPS_IAC_GUARD=off`.

## Install

Installed manually by each user:

```sh
claude plugin marketplace add /workspaces/glueops/glueops-claude-plugin
claude plugin install glueops-devops@glueops
```

Skills are namespaced by the plugin, e.g. `glueops-devops:ops-gluekube`.

## Develop

```sh
claude plugin validate .
python3 -m unittest discover -s tests   # guards, sync pre-check, plan review, waggle capacity
```

## Layout

```
.claude-plugin/plugin.json             plugin manifest
.claude-plugin/marketplace.json        lets this repo act as its own marketplace
skills/ops-*/ , skills/code-*/         one skill per folder (SKILL.md)
skills/ops-gluekube/scripts/           sync_precheck.py, rotation.py (names / diff / watch)
skills/code-terraform/scripts/         plan_review.py, pr_plan.py (PR description: summary + redacted plan)
skills/code-waggle/scripts/            capacity.py
commands/                              slash commands
agents/                                iac-reviewer, iac-security-reviewer, iac-ops-reviewer, iac-verifier
hooks/hooks.json                       PreToolUse hooks: iac_guard.py (Bash), secret_guard.py (Read/Grep)
hooks/secret_rules.py                  credential-file and secret-printing rules shared by both
hooks/pvc_policy.py                    which PVCs may be deleted (guard + rotation.py)
tests/                                 unit tests for the hook and scripts
```
