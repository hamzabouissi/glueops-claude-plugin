---
description: Read-only check of what GlueKube's `make sync` would add and remove, flagging inventory/node-name mismatches that would delete a healthy node.
argument-hint: "[--inventory PATH] [--kubeconfig PATH]"
allowed-tools: Bash(python3:*), Bash(kubectl config current-context), Bash(ls:*), Read
---

Run the GlueKube sync pre-check. It changes nothing.

1. Find the GlueKube root: the directory holding `Makefile` and `ansible/inventory/hosts.yaml`
   (the current directory, `/opt/gluekube` in the container, or ask the user).
2. Run `kubectl config current-context` and state which cluster is being checked.
3. From that root, run:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/skills/ops-gluekube/scripts/sync_precheck.py" $ARGUMENTS
   ```

4. Report the result according to the exit code:
   - **0**: sync removes nothing. Say so, and list any additions.
   - **1**: sync will remove nodes. List each one with its role and state, and repeat the
     "Review" warnings. Ask the user to confirm that every removal is intended.
   - **2**: stop. Quote each STOP line and explain the fix (usually renaming an inventory key to
     match the kubelet node name exactly). Do not suggest running sync until it is fixed.

If `ansible-inventory` and PyYAML are both missing, say that this has to run on the bastion or
in the GlueKube container. Do not try to install them.
