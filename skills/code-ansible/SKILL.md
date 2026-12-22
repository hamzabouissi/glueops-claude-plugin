---
name: code-ansible
description: "[code] Write, review, test and debug Ansible playbooks, roles, inventories and Molecule scenarios. Use when editing files under ansible/ (playbooks/, roles/, inventory/, molecule/), writing tasks or Jinja2 templates, fixing idempotency or lint problems, or running ansible-playbook/molecule."
---

# Ansible

## Before you change anything

1. Read `ansible.cfg`, the inventory, and the role's `defaults/main.yml` and `tasks/main.yml`.
2. Look for an existing task file or role that already does the job — reuse before adding.
3. Find the Molecule scenario that exercises the playbook you are touching (`molecule/<name>/`).
4. Never run a playbook against a real inventory without the user asking. Use `--check --diff`
   or Molecule first.

## Conventions

- **Fully qualified module names**: `ansible.builtin.copy`, `ansible.builtin.uri`, never `copy`.
- **Every task has a `name`** that reads as a sentence describing the outcome.
- **Idempotent by default**: prefer real modules over `command`/`shell`. When `command`/`shell`
  is unavoidable, add `creates:`/`removes:` or `changed_when:` and `failed_when:` so a second run
  reports `changed=0`.
- **File modes are quoted strings**: `mode: "0644"`. Unquoted `0644` is octal-in-disguise.
- **Booleans are `true`/`false`**, never `yes`/`no` (YAML 1.1 vs 1.2 disagree on them).
- **Secrets**: `no_log: true` on any task that touches tokens, keys or passwords, including
  `uri` calls with auth headers. Read them from env/vault, never hardcode.
- **Variables**: role defaults in `defaults/main.yml`, prefixed with the role name to avoid
  collisions. Required inputs: assert them at the top of the role with `ansible.builtin.assert`.
- **Comments explain why** — the failure mode a task prevents, or why an order matters.
- `serial:` and `throttle:` for anything that restarts control-plane or etcd nodes; never take
  quorum down.
- Handlers for restarts, not inline `systemd: state=restarted` after every change.

## Molecule

- One scenario per operational workflow (setup, upgrade, rotate, scale), not per role.
- `converge` builds, `verify` asserts on real state (`kubectl get nodes`, service status), not
  on Ansible's own output.
- Re-run converge to prove idempotency.
- Anything created outside the hosts (DNS, cloud resources) must be removed in `destroy`, and
  `create` should clean up leftovers from a cancelled earlier run.

## Verify loop

```sh
yamllint ansible/
ansible-playbook --syntax-check -i <inventory> <playbook>
ansible-lint            # if installed; say so if it is not
molecule test -s <scenario>   # only when the user wants a full run; it provisions infrastructure
```

## Debugging

- Re-run the failing play with `-vvv` and `--start-at-task "<name>"` or `--limit <host>`.
- Undefined variable: check precedence (extra-vars > play vars > host_vars > group_vars >
  role defaults) and `ansible-inventory --host <host>` to see what a host actually gets.
- Templating errors: render the expression with `ansible.builtin.debug` first.
