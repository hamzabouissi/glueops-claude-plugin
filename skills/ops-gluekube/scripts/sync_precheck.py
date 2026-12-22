#!/usr/bin/env python3
"""Read-only pre-check for GlueKube's `make sync`.

`sync` computes nodes to add and remove as an exact set difference between the inventory's
host keys (masters + workers) and `kubectl get nodes` names. A key that differs from the
kubelet's node name by one character puts a healthy node on the removal list, and sync
cordons, drains, deletes it and removes its etcd member. This script shows that diff before
sync runs, and flags the cases that are almost always a mistake.

It changes nothing. Exit codes:
  0  nothing will be removed and no problems were found
  1  nodes will be removed: review the list before running sync
  2  stop: a likely name mismatch, inventory problem, or the check itself failed

Usage (from the GlueKube checkout, or the container's /opt/gluekube):
  gluekube_sync_precheck.py [--inventory ansible/inventory/hosts.yaml] [--kubeconfig PATH]
  gluekube_sync_precheck.py --inventory-json inv.json --nodes-json nodes.json   # offline
"""

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys

CONTROL_PLANE_LABEL = "node-role.kubernetes.io/control-plane"


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


# ---------- inventory ----------

def inventory_from_ansible(path):
    out = subprocess.run(["ansible-inventory", "-i", path, "--list"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        fail(f"ansible-inventory failed:\n{out.stderr.strip()}")
    return json.loads(out.stdout)


def inventory_from_yaml(path):
    """Fallback when ansible is not installed. Handles the plain hosts.yaml layout parser.py
    writes (all.children.{masters,workers}.hosts); ansible-inventory is the real parser."""
    try:
        import yaml
    except ImportError:
        fail("neither ansible-inventory nor PyYAML is available; run this on the bastion or in "
             "the GlueKube container, or pass --inventory-json")
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    children = (data.get("all") or {}).get("children") or data
    inv = {"_meta": {"hostvars": {}}}
    for group in ("masters", "workers"):
        hosts = ((children.get(group) or {}).get("hosts")) or {}
        inv[group] = {"hosts": list(hosts)}
        for name, hv in hosts.items():
            inv["_meta"]["hostvars"][name] = hv or {}
    return inv


def load_inventory(args):
    if args.inventory_json:
        with open(args.inventory_json) as f:
            return json.load(f)
    if not os.path.exists(args.inventory):
        fail(f"inventory not found: {args.inventory} (run `make .env` to generate it)")
    if shutil.which("ansible-inventory"):
        return inventory_from_ansible(args.inventory)
    return inventory_from_yaml(args.inventory)


# ---------- cluster ----------

def load_nodes(args):
    if args.nodes_json:
        with open(args.nodes_json) as f:
            data = json.load(f)
    else:
        cmd = ["kubectl", "get", "nodes", "-o", "json", "--request-timeout=20s"]
        if args.kubeconfig:
            cmd[1:1] = ["--kubeconfig", args.kubeconfig]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        except FileNotFoundError:
            fail("kubectl not found")
        if out.returncode != 0:
            fail(f"kubectl get nodes failed:\n{out.stderr.strip()}")
        data = json.loads(out.stdout)

    nodes = {}
    for item in data.get("items", []):
        name = item["metadata"]["name"]
        labels = item["metadata"].get("labels") or {}
        conditions = {c["type"]: c["status"] for c in item.get("status", {}).get("conditions", [])}
        nodes[name] = {
            "control_plane": CONTROL_PLANE_LABEL in labels,
            "ready": conditions.get("Ready") == "True",
            "unschedulable": bool(item.get("spec", {}).get("unschedulable")),
        }
    return nodes


# ---------- checks ----------

def _normalise(name):
    return re.sub(r"[_.]", "-", name.split(".")[0].lower())


def near_matches(name, candidates):
    """Inventory keys that are probably the same machine under a different spelling.

    Same name ignoring case, domain suffix and `_`/`-`/`.`, or a near-identical spelling with
    the same numbers in it. Names whose numbers differ (worker-node-3 vs worker-node-4) are
    different machines: replacing one with the other in a single sync is normal.
    """
    hits = []
    for c in candidates:
        if _normalise(name) == _normalise(c):
            hits.append(c)
        elif (re.findall(r"\d+", name) == re.findall(r"\d+", c)
              and difflib.SequenceMatcher(None, _normalise(name), _normalise(c)).ratio() >= 0.85):
            hits.append(c)
    return hits


def analyse(inv, nodes):
    masters = list((inv.get("masters") or {}).get("hosts") or [])
    workers = list((inv.get("workers") or {}).get("hosts") or [])
    hostvars = (inv.get("_meta") or {}).get("hostvars") or {}
    desired = set(masters) | set(workers)
    current = set(nodes)

    stops, warnings = [], []

    if not current:
        stops.append("kubectl returned no nodes; refusing to diff (sync's own guard does the same)")
    if not masters:
        stops.append("inventory has no masters")
    elif len(masters) % 2 == 0:
        stops.append(f"inventory has {len(masters)} masters; the count must be odd (preflight rejects it)")
    both = set(masters) & set(workers)
    if both:
        stops.append(f"in both masters and workers: {', '.join(sorted(both))}")

    ips = {}
    for h in desired:
        ip = (hostvars.get(h) or {}).get("ip")
        if not ip:
            stops.append(f"{h} has no `ip` in the inventory")
        else:
            ips.setdefault(ip, []).append(h)
    for ip, hs in ips.items():
        if len(hs) > 1:
            stops.append(f"duplicate ip {ip}: {', '.join(sorted(hs))}")

    to_add = sorted(desired - current)
    to_remove = sorted(current - desired)
    matched = sorted(desired & current)

    removals = []
    for n in to_remove:
        info = nodes[n]
        similar = near_matches(n, to_add)
        removals.append({"name": n, **info, "similar_inventory_keys": similar})
        if similar:
            stops.append(f"cluster node `{n}` would be REMOVED, but inventory key(s) "
                         f"{', '.join(f'`{s}`' for s in similar)} look like the same machine: "
                         "fix the inventory name, or sync drains and deletes a live node")
        elif info["ready"] and not info["unschedulable"]:
            warnings.append(f"`{n}` is Ready and schedulable; sync will drain it (evicting its pods) and delete it")

    for n in matched:
        inv_cp = n in masters
        if inv_cp != nodes[n]["control_plane"]:
            stops.append(f"`{n}` is a {'master' if inv_cp else 'worker'} in the inventory but "
                         f"{'control-plane' if nodes[n]['control_plane'] else 'a worker'} in the cluster; "
                         "sync does not change a node's role")

    cp_current = [n for n in current if nodes[n]["control_plane"]]
    cp_removed = [r["name"] for r in removals if r["control_plane"]]
    if cp_removed:
        warnings.append(f"removes {len(cp_removed)} of {len(cp_current)} control-plane node(s): "
                        f"{', '.join(cp_removed)}. etcd members go one at a time after a health check; "
                        "take an etcd snapshot first")
        if len(cp_removed) * 2 >= len(cp_current):
            warnings.append("that is half or more of the current control plane")
    if to_add and to_remove:
        warnings.append("adds and removes in one run: sync scales up first, then down")

    return {
        "matched": matched,
        "to_add": [{"name": n, "group": "masters" if n in masters else "workers"} for n in to_add],
        "to_remove": removals,
        "stops": stops,
        "warnings": warnings,
    }


def report(r):
    print("GlueKube sync pre-check (read-only)\n")
    print(f"unchanged : {len(r['matched'])} node(s)")
    print(f"to add    : {len(r['to_add'])}")
    for a in r["to_add"]:
        print(f"  + {a['name']}  ({a['group']})")
    print(f"to remove : {len(r['to_remove'])}")
    for x in r["to_remove"]:
        state = "Ready" if x["ready"] else "NotReady"
        if x["unschedulable"]:
            state += ",cordoned"
        role = "control-plane" if x["control_plane"] else "worker"
        print(f"  - {x['name']}  ({role}, {state})")
    if r["stops"]:
        print("\nSTOP, fix before running sync:")
        for s in r["stops"]:
            print(f"  ✘ {s}")
    if r["warnings"]:
        print("\nReview:")
        for w in r["warnings"]:
            print(f"  ! {w}")
    if not r["stops"] and not r["to_remove"]:
        print("\nOK: sync will not remove any node.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--inventory", default="ansible/inventory/hosts.yaml")
    p.add_argument("--kubeconfig", default=None,
                   help="defaults to $KUBECONFIG, then ansible/playbooks/.kube/config if present")
    p.add_argument("--inventory-json", help="ansible-inventory --list output, instead of --inventory")
    p.add_argument("--nodes-json", help="kubectl get nodes -o json output, instead of a live cluster")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    args = p.parse_args()

    if not args.kubeconfig and not os.environ.get("KUBECONFIG") and os.path.exists("ansible/playbooks/.kube/config"):
        args.kubeconfig = "ansible/playbooks/.kube/config"

    r = analyse(load_inventory(args), load_nodes(args))
    if args.json:
        print(json.dumps(r, indent=2))
    else:
        report(r)
    return 2 if r["stops"] else 1 if r["to_remove"] else 0


if __name__ == "__main__":
    sys.exit(main())
