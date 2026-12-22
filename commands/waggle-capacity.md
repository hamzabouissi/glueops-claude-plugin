---
description: Read-only check of whether more VMs of a Waggle slot fit a datacenter, where each would be placed, and which resource runs out. Use before raising a pool's desired_count or adding a pool.
argument-hint: "--datacenter ID --slot NAME --count N | --pool ID --desired M"
allowed-tools: Bash(python3:*), Read
---

Check Waggle capacity. It only sends GET requests.

1. If `$ARGUMENTS` is empty, work out what to check from context: the `waggle_pools` change
   in the current diff or plan (pool id + new `desired_count`), or the datacenter, slot name and
   count the user mentioned. Ask if it is still unclear.
2. Check that `WAGGLE_ENDPOINT` and either `WAGGLE_API_KEY` or `WAGGLE_TOKEN` are set (or their
   `TF_VAR_waggle_*` forms) without printing their values. If they are missing, tell the user
   which ones to export, and stop.
3. Run:
   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/skills/code-waggle/scripts/capacity.py" $ARGUMENTS
   ```
4. Report:
   - **0 (fits)**: how the new VMs spread across hypervisors, and the headroom left (the max
     additional count).
   - **1 (does not fit)**: Waggle places nothing when one VM doesn't fit. Say how many would fit,
     which resource is short on which hypervisor, and the options: a smaller count or slot,
     discovery if `used` is stale, a hypervisor back to `schedulable`, or more hardware. Don't
     change `reserved` or overcommit ratios yourself.
   - **2**: the error, and what input or credential is wrong.
