#!/usr/bin/env python3
"""Read-only review of an OpenTofu/Terraform plan, with GlueOps-specific risk rules.

Input is a plan in JSON (`tofu show -json plan.out > plan.json`) or a binary plan file, which
is converted with `tofu show -json` (or `terraform` if tofu is missing). It never runs plan or
apply.

Exit codes:
  0  nothing is deleted or replaced
  1  deletes, replacements or risky updates: review them before applying
  2  stop: a change that loses data, keys or a whole cluster, or the input could not be read
"""

import argparse
import json
import shutil
import subprocess
import sys

NODE_VM_TYPES = {
    "proxmox_virtual_environment_vm": "Proxmox VM",
    "aws_instance": "EC2 instance",
    "hcloud_server": "Hetzner server",
}


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


def load_plan(path):
    try:
        with open(path, "rb") as f:
            head = f.read(1)
    except OSError as e:
        fail(str(e))
    if head == b"{":
        with open(path) as f:
            return json.load(f)
    tool = shutil.which("tofu") or shutil.which("terraform")
    if not tool:
        fail("binary plan file given but neither tofu nor terraform is installed")
    out = subprocess.run([tool, "show", "-json", path], capture_output=True, text=True)
    if out.returncode != 0:
        fail(f"{tool} show -json failed (run it from the directory the plan was made in):\n{out.stderr.strip()}")
    return json.loads(out.stdout)


def kind(actions):
    a = set(actions)
    if a == {"no-op"} or a == {"read"}:
        return None
    if "delete" in a and "create" in a:
        return "replace"
    if a == {"delete"}:
        return "delete"
    if a == {"create"}:
        return "create"
    if a == {"update"}:
        return "update"
    if a == {"forget"}:
        return "forget"
    return "+".join(sorted(a))


def replace_attrs(rc):
    paths = rc["change"].get("replace_paths") or []
    return [".".join(str(p) for p in path) for path in paths]


def id_set(v):
    if isinstance(v, list):
        return {x for x in v if isinstance(x, str)}
    return set()


def rules(rc, k):
    """Return (severity, message) findings for one resource change. Severity: stop | review."""
    t = rc["type"]
    before = rc["change"].get("before") or {}
    after = rc["change"].get("after") or {}
    out = []

    if t == "waggle_pools":
        if k in ("replace", "delete"):
            why = f" (forced by: {', '.join(replace_attrs(rc))})" if replace_attrs(rc) else ""
            out.append(("stop", f"releases every placement of this pool{why}; the VMs on them are "
                                "re-placed and replaced. Only desired_count can change in place"))
        elif k == "update":
            b, a = before.get("desired_count"), after.get("desired_count")
            if isinstance(b, int) and isinstance(a, int) and a < b:
                out.append(("review", f"desired_count {b} → {a}: releases {b - a} placement(s) newest first; "
                                      "the VMs on them are destroyed. Run `make sync` / drain first so the nodes "
                                      "leave the cluster cleanly"))
            elif isinstance(b, int) and isinstance(a, int) and a > b:
                out.append(("review", f"desired_count {b} → {a}: run /waggle-capacity first; placement is all-or-nothing"))

    elif t == "autoglue_ssh_key" and k in ("replace", "delete"):
        out.append(("stop", "deletes the SSH key in AutoGlue and its local downloaded files; nodes "
                            "built with it can no longer be reached with it"))

    elif t == "autoglue_cluster" and k in ("replace", "delete"):
        out.append(("stop", "deletes the AutoGlue cluster record: its actions, runs and attachments go with it"))

    elif t in ("autoglue_server", "autoglue_node_pool") and k in ("replace", "delete"):
        out.append(("review", "removes it from AutoGlue: the next run's platform.json, and so the GlueKube "
                              "inventory, no longer has it, and `sync` removes the node"))

    elif t.startswith("autoglue_cluster_") or t.startswith("autoglue_node_pool_"):
        if k == "delete":
            out.append(("review", "detaches everything this attachment holds (the objects are not deleted)"))
        elif k == "update":
            removed = set()
            for key in set(before) | set(after):
                removed |= id_set(before.get(key)) - id_set(after.get(key))
            if removed:
                out.append(("review", f"detaches {len(removed)} id(s): {', '.join(sorted(removed))}"))

    elif t in ("autoglue_record_set", "aws_route53_record") and k in ("replace", "delete"):
        out.append(("review", "DNS record removed or recreated: if this is the ctrp (control-plane) record, "
                              "the API is unreachable until it is back"))

    elif t in NODE_VM_TYPES and k in ("replace", "delete"):
        why = f" (forced by: {', '.join(replace_attrs(rc))})" if k == "replace" and replace_attrs(rc) else ""
        out.append(("review", f"{NODE_VM_TYPES[t]} destroyed{why}. If it is a cluster node, take it out of the "
                              "cluster first (`make sync` / rotate-master-nodes); a master destroyed before its "
                              "etcd member is removed costs quorum"))

    elif t == "waggle_placements" and k in ("replace", "delete"):
        out.append(("review", "the placement's recorded vmid is cleared or rewritten"))

    if k in ("delete", "replace") and not out:
        why = f" (forced by: {', '.join(replace_attrs(rc))})" if k == "replace" and replace_attrs(rc) else ""
        out.append(("review", f"{k}{why}"))
    return out


def analyse(plan):
    counts, findings = {}, []
    for rc in plan.get("resource_changes", []):
        if rc.get("mode") == "data":
            continue
        k = kind(rc["change"]["actions"])
        if not k:
            continue
        counts[k] = counts.get(k, 0) + 1
        for sev, msg in rules(rc, k):
            findings.append({"severity": sev, "address": rc["address"], "action": k, "message": msg})
    drift = [d["address"] for d in plan.get("resource_drift", []) or []
             if kind(d["change"]["actions"]) not in (None,)]
    return {
        "counts": counts,
        "findings": sorted(findings, key=lambda f: (f["severity"] != "stop", f["address"])),
        "drift": drift,
        "errored": bool(plan.get("errored")),
    }


def report(r):
    c = r["counts"]
    order = ["create", "update", "replace", "delete", "forget"]
    summary = ", ".join(f"{c[k]} {k}" for k in order if k in c) or "no changes"
    print(f"Plan review (read-only): {summary}")
    if r["errored"]:
        print("\n✘ the plan errored: it is incomplete, do not apply it")
    stops = [f for f in r["findings"] if f["severity"] == "stop"]
    reviews = [f for f in r["findings"] if f["severity"] == "review"]
    if stops:
        print("\nSTOP, do not apply without an explicit decision:")
        for f in stops:
            print(f"  ✘ {f['address']} [{f['action']}]\n      {f['message']}")
    if reviews:
        print("\nReview:")
        for f in reviews:
            print(f"  ! {f['address']} [{f['action']}]\n      {f['message']}")
    if r["drift"]:
        print(f"\nDrift (changed outside OpenTofu since the last apply): {', '.join(r['drift'])}")
    if not stops and not reviews and not r["errored"]:
        print("\nOK: nothing is deleted or replaced.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("plan", help="plan JSON (tofu show -json) or a binary plan file")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    args = p.parse_args()
    r = analyse(load_plan(args.plan))
    if args.json:
        print(json.dumps(r, indent=2))
    else:
        report(r)
    if r["errored"] or any(f["severity"] == "stop" for f in r["findings"]):
        return 2
    return 1 if r["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
