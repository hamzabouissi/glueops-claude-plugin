---
description: Read-only review of an OpenTofu/Terraform plan: flags deletes, replacements and GlueOps-specific risks (waggle_pools replaced, AutoGlue SSH keys or clusters deleted, node VMs destroyed, pools shrinking).
argument-hint: "[plan.json | plan file | module dir]"
allowed-tools: Bash(python3:*), Bash(tofu plan:*), Bash(tofu show:*), Bash(tofu init:*), Bash(mktemp:*), Bash(rm -f:*), Read
---

Review an OpenTofu plan before it is applied. Never run `apply`.

1. Get a plan:
   - If `$ARGUMENTS` is a `.json` file or a binary plan file, use it as is.
   - Otherwise treat `$ARGUMENTS` (default: the current directory) as the module root. Write
     the plan to a temp file outside the repo, because plan files contain secrets in clear text:
     `P=$(mktemp -d)/plan.out && tofu plan -input=false -out="$P"`. If init is missing, run
     `tofu init -input=false` first. If the plan needs credentials that aren't set, stop and say
     which ones. Don't guess them.
2. Run the review:
   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/skills/code-terraform/scripts/plan_review.py" "$P"
   ```
3. Report according to the exit code:
   - **0**: nothing is deleted or replaced. Give the create/update counts.
   - **1**: list each "Review" item with its address and explain in one line what it means for
     this module (e.g. which cluster node a VM is).
   - **2**: lead with the STOP items. Do not suggest applying until the user decides on each
     one explicitly. For a replaced `waggle_pools`, name the attribute that forced it.
4. If the plan is going into a PR, build the description section with
   `python3 "${CLAUDE_PLUGIN_ROOT}/skills/code-terraform/scripts/pr_plan.py" "$P" --out "$(dirname "$P")/plan.md"`
   (redacted plan output plus this summary). Show it to the user before it is posted.
5. Keep the plan file only as long as it is going to be applied (`tofu apply "$P"`), then
   delete it (`rm -f "$P"`). The guard denies `tofu apply` without a plan file.
