#!/usr/bin/env python3
"""Read-only helpers for GlueKube node pool rotation. Changes nothing.

  names   Pick the replacement pool name for each pool being rotated.
  diff    Check what sync / rotate-master-nodes will add and remove: the AutoGlue cluster's
          attached nodes (`gluekube-ssh cluster show -o json`) against `kubectl get nodes`.
  watch   During the sync drain: list the pods still on the old nodes, why each is stuck,
          and the commands that would unstick it. Prints commands, never runs them.

Node hostnames are "<role>-<pool name>-<index>" in all three GlueKube modules, so the nodes of
a pool are matched by that exact pattern (pool "clusterwide" does not match the nodes of
"clusterwide-1").

Exit codes: 0 nothing to do / as expected, 1 review the listed items, 2 stop (or error).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

HOSTNAME_MAX = 63

# The PVC policy lives with the hooks, so the guard that denies other PVC deletes and this
# script agree on what may be deleted.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "hooks"))
from pvc_policy import pvc_deletable  # noqa: E402


# ---------------------------------------------------------------------------------- names


def next_name(name: str, taken: set[str]) -> str:
    m = re.fullmatch(r"(.+)-(\d+)", name)
    base, n = (m.group(1), int(m.group(2))) if m else (name, 0)
    n += 1
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def cmd_names(a) -> int:
    rotate = [p for p in a.pools.split(",") if p]
    taken = set(rotate) | {p for p in (a.existing or "").split(",") if p}
    out, code = [], 0
    for pool in rotate:
        new = next_name(pool, taken)
        taken.add(new)
        sample = f"{a.role}-{new}-0"
        item = {"pool": pool, "new_pool": new, "sample_hostname": sample}
        if len(sample) > HOSTNAME_MAX:
            item["stop"] = f"hostname {sample!r} is longer than {HOSTNAME_MAX} characters"
            code = 2
        out.append(item)
    if a.json:
        print(json.dumps({"pools": out}, indent=2))
    else:
        for i in out:
            line = f"{i['pool']} -> {i['new_pool']}   (nodes like {i['sample_hostname']})"
            print(("STOP  " + line + ": " + i["stop"]) if "stop" in i else line)
    return code


# ----------------------------------------------------------------------------------- diff


def pool_re(role: str, pools: list[str]) -> re.Pattern:
    alt = "|".join(re.escape(p) for p in pools) or r"(?!)"
    return re.compile(rf"{re.escape(role)}-(?:{alt})-\d+")


def load_json(path: str | None, kubectl_args: list[str] | None = None):
    if path:
        with open(path) as f:
            return json.load(f)
    r = subprocess.run(["kubectl", *kubectl_args, "-o", "json"], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"error: kubectl {' '.join(kubectl_args)}: {r.stderr.strip()}")
    return json.loads(r.stdout)


def k8s_nodes(doc) -> dict[str, dict]:
    out = {}
    for n in doc.get("items", []):
        labels = n["metadata"].get("labels", {})
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in n.get("status", {}).get("conditions", []))
        out[n["metadata"]["name"]] = {
            "control_plane": "node-role.kubernetes.io/control-plane" in labels,
            "ready": ready,
            "cordoned": bool(n.get("spec", {}).get("unschedulable")),
        }
    return out


def cmd_diff(a) -> int:
    with open(a.cluster_json) as f:
        cluster = json.load(f)
    if cluster.get("error"):
        print(f"error: cluster show failed: {cluster['error']}", file=sys.stderr)
        return 2
    attached = {s["hostname"]: s.get("role", "") for s in cluster.get("nodes") or [] if s.get("hostname")}
    nodes = k8s_nodes(load_json(a.nodes_json, ["get", "nodes"]))
    old = [p for p in a.old_pools.split(",") if p]
    new = [p for p in a.new_pools.split(",") if p]
    old_re, new_re = pool_re(a.role, old), pool_re(a.role, new)

    adds = sorted(set(attached) - set(nodes))
    removes = sorted(set(nodes) - set(attached))
    stops, reviews = [], []

    for h in adds:
        if not new_re.fullmatch(h):
            stops.append(f"{h} would be added but is not a node of the new pools {new}")
    if a.mode == "sync":
        for h in removes:
            if not old_re.fullmatch(h):
                stops.append(f"{h} would be REMOVED but is not a node of the old pools {old}")
            elif nodes[h]["control_plane"]:
                stops.append(f"{h} is a control-plane node: masters are rotated with rotate-master-nodes, not sync")
        for h in nodes:
            if old_re.fullmatch(h) and h in attached:
                stops.append(f"{h} is still attached: old pool not detached (attached = false) yet?")
    else:  # masters: old pool stays attached, rotate-master-nodes replaces every current master
        if removes:
            stops.append(f"nodes in the cluster but not attached in AutoGlue: {removes}. "
                         "The old master pool must stay attached until rotate-master-nodes finishes")
        olds = sorted(h for h in nodes if old_re.fullmatch(h))
        news = sorted(h for h in attached if new_re.fullmatch(h))
        if not news:
            stops.append(f"no attached nodes from the new pools {new}: apply step 0 first")
        if len(news) % 2 == 0 and news:
            stops.append(f"new master count {len(news)} is even: etcd needs an odd count")
        if olds and news and len(news) != len(olds):
            reviews.append(f"{len(olds)} old masters, {len(news)} new: the control plane changes size")
        cp = sorted(h for h, n in nodes.items() if n["control_plane"])
        stray = [h for h in cp if not old_re.fullmatch(h)]
        if stray:
            reviews.append(f"control-plane nodes outside the old pools {old} will be rotated out too: {stray}")

    for h, n in nodes.items():
        if not n["ready"] and h not in removes:
            reviews.append(f"{h} is NotReady and stays in the cluster")

    result = {"cluster": cluster.get("name"), "mode": a.mode, "add": adds, "remove": removes,
              "stop": stops, "review": reviews}
    if a.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"cluster {result['cluster']} ({a.mode})")
        print(f"  add    ({len(adds)}): {', '.join(adds) or '-'}")
        print(f"  remove ({len(removes)}): {', '.join(removes) or '-'}")
        for s in stops:
            print(f"STOP    {s}")
        for r in reviews:
            print(f"Review  {r}")
    return 2 if stops else 1 if reviews else 0


# ---------------------------------------------------------------------------------- watch


def parse_ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def selector_matches(sel: dict | None, labels: dict) -> bool:
    if sel is None:
        return False
    if not sel:  # {} selects every pod in the namespace
        return True
    for k, v in (sel.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for e in sel.get("matchExpressions") or []:
        k, op, vals = e["key"], e["operator"], e.get("values") or []
        if op == "In" and labels.get(k) not in vals:
            return False
        if op == "NotIn" and k in labels and labels[k] in vals:
            return False
        if op == "Exists" and k not in labels:
            return False
        if op == "DoesNotExist" and k in labels:
            return False
    return True


def pv_node(pv: dict) -> str | None:
    """The node a local / local-path PV is pinned to, if any."""
    for term in (pv.get("spec", {}).get("nodeAffinity", {}).get("required", {})
                 .get("nodeSelectorTerms") or []):
        for e in term.get("matchExpressions") or []:
            if e.get("key") == "kubernetes.io/hostname" and e.get("operator") == "In" and e.get("values"):
                return e["values"][0]
    return None


def owner_of(pod: dict) -> tuple[str, str]:
    refs = pod["metadata"].get("ownerReferences") or []
    return (refs[0]["kind"], refs[0]["name"]) if refs else ("", "")


def cmd_watch(a) -> int:
    nodes = k8s_nodes(load_json(a.nodes_json, ["get", "nodes"]))
    if a.old_pools:
        old_re = pool_re(a.role, [p for p in a.old_pools.split(",") if p])
        old = {h for h in nodes if old_re.fullmatch(h)}
    else:
        old = {h for h, n in nodes.items() if n["cordoned"]}
    pods = load_json(a.pods_json, ["get", "pods", "-A"]).get("items", [])
    pdbs = load_json(a.pdbs_json, ["get", "pdb", "-A"]).get("items", [])
    pvcs = {(p["metadata"]["namespace"], p["metadata"]["name"]): p
            for p in load_json(a.pvcs_json, ["get", "pvc", "-A"]).get("items", [])}
    pvs = {p["metadata"]["name"]: p for p in load_json(a.pvs_json, ["get", "pv"]).get("items", [])}
    now = parse_ts(a.now) if a.now else dt.datetime.now(dt.timezone.utc)

    items = []
    for pod in pods:
        md, spec, st = pod["metadata"], pod.get("spec", {}), pod.get("status", {})
        ns, name, node = md["namespace"], md["name"], spec.get("nodeName", "")
        kind, owner = owner_of(pod)
        if kind == "DaemonSet" or "kubernetes.io/config.mirror" in (md.get("annotations") or {}):
            continue
        if st.get("phase") in ("Succeeded", "Failed"):
            continue
        # local volumes of this pod pinned to an old node
        pinned = []
        for v in spec.get("volumes") or []:
            claim = (v.get("persistentVolumeClaim") or {}).get("claimName")
            if not claim:
                continue
            pvc = pvcs.get((ns, claim))
            pv = pvs.get((pvc or {}).get("spec", {}).get("volumeName", ""))
            pn = pv_node(pv) if pv else None
            if pn and (pn in old or pn not in nodes):
                pinned.append({"pvc": claim, "node": pn, "deletable": pvc_deletable(ns, claim, owner)})

        on_old = node in old
        pending_pinned = not node and st.get("phase") == "Pending" and pinned
        if not on_old and not pending_pinned:
            if not node and st.get("phase") == "Pending":
                items.append({"pod": f"{ns}/{name}", "node": "-", "owner": f"{kind}/{owner}" if kind else "-",
                              "pvcs": [], "commands": [], "level": "check",
                              "reason": "Pending and not scheduled: capacity, taints or a node selector on the new pools?"})
            continue

        it = {"pod": f"{ns}/{name}", "node": node or "-", "owner": f"{kind}/{owner}" if kind else "-",
              "pvcs": pinned, "commands": []}
        force = f"kubectl delete pod {name} -n {ns} --force"
        customer = [p for p in pinned if not p["deletable"]]

        if customer:
            it["level"] = "stop"
            it["reason"] = (f"customer data on a local volume of {customer[0]['node']} "
                            f"({', '.join(p['pvc'] for p in customer)}): do not delete the pod or PVC, "
                            "and do not delete the old VMs until the data is moved")
        elif pending_pinned:
            it["level"] = "act"
            it["reason"] = "Pending: its local PV is on an old node; delete the PVC so it is recreated on a new node"
            it["commands"] = [f"kubectl delete pvc {p['pvc']} -n {ns} --wait=false" for p in pinned] + [force]
        elif md.get("deletionTimestamp"):
            age = int((now - parse_ts(md["deletionTimestamp"])).total_seconds())
            grace = spec.get("terminationGracePeriodSeconds", 30)
            it["level"] = "act" if age > max(grace, a.stuck_after) else "wait"
            it["reason"] = f"terminating for {age}s (grace {grace}s)"
            if it["level"] == "act":
                it["commands"] = [force]
        else:
            labels = md.get("labels") or {}
            blocking = [p["metadata"]["name"] for p in pdbs if p["metadata"]["namespace"] == ns
                        and selector_matches(p.get("spec", {}).get("selector"), labels)
                        and p.get("status", {}).get("disruptionsAllowed", 0) == 0]
            if blocking:
                it["level"] = "act"
                it["reason"] = f"eviction blocked by PDB {', '.join(blocking)} (0 disruptions allowed)"
                it["commands"] = [force]
            else:
                it["level"] = "wait"
                it["reason"] = "not evicted yet; the drain has not reached it or it is shutting down"
        if it["level"] == "act" and pinned and not pending_pinned:
            # its PV stays on the old node: after the pod is gone the PVC has to go too
            it["commands"] = [f"kubectl delete pvc {p['pvc']} -n {ns} --wait=false" for p in pinned] + it["commands"]
            it["reason"] += "; its local PV is on this node, so the PVC goes too"
        if any("vault" in p["pvc"] or "vault" in ns for p in pinned) and it["commands"]:
            it["note"] = "vault: one pod at a time; wait for it to be Ready, unsealed and back in the raft peers"
        items.append(it)

    order = {"stop": 0, "act": 1, "check": 2, "wait": 3}
    items.sort(key=lambda i: (order[i["level"]], i["pod"]))
    result = {"old_nodes": sorted(old), "items": items}
    if a.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"old nodes ({len(old)}): {', '.join(sorted(old)) or '-'}")
        if not items:
            print("no pods left on the old nodes")
        for i in items:
            print(f"{i['level'].upper():5} {i['pod']} on {i['node']} ({i['owner']}): {i['reason']}")
            for c in i["commands"]:
                print(f"        {c}")
            if "note" in i:
                print(f"        note: {i['note']}")
    levels = {i["level"] for i in items}
    return 2 if "stop" in levels else 1 if levels & {"act", "check"} else 0


# ----------------------------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("names", help="replacement pool names")
    n.add_argument("--pools", required=True, help="comma-separated pools to rotate")
    n.add_argument("--existing", help="comma-separated names of every pool in the config")
    n.add_argument("--role", default="worker")
    n.add_argument("--json", action="store_true")

    d = sub.add_parser("diff", help="what sync / rotate-master-nodes will add and remove")
    d.add_argument("--mode", choices=["sync", "masters"], default="sync")
    d.add_argument("--cluster-json", required=True, help="output of gluekube-ssh cluster show -o json")
    d.add_argument("--nodes-json", help="kubectl get nodes -o json (default: run kubectl)")
    d.add_argument("--old-pools", required=True)
    d.add_argument("--new-pools", required=True)
    d.add_argument("--role", default=None, help="default: worker for sync, master for masters")
    d.add_argument("--json", action="store_true")

    w = sub.add_parser("watch", help="stuck pods and PVCs on the old nodes")
    w.add_argument("--old-pools", help="comma-separated old pools (default: every cordoned node)")
    w.add_argument("--role", default="worker")
    w.add_argument("--stuck-after", type=int, default=120, help="seconds terminating before force delete")
    for k in ("nodes", "pods", "pdbs", "pvcs", "pvs"):
        w.add_argument(f"--{k}-json", help=f"kubectl get {k} -o json (default: run kubectl)")
    w.add_argument("--now", help=argparse.SUPPRESS)
    w.add_argument("--json", action="store_true")

    a = ap.parse_args(argv)
    if a.cmd == "names":
        return cmd_names(a)
    if a.cmd == "diff":
        a.role = a.role or ("master" if a.mode == "masters" else "worker")
        return cmd_diff(a)
    return cmd_watch(a)


if __name__ == "__main__":
    sys.exit(main())
