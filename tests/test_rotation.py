"""Run with: python3 -m unittest discover -s tests"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "ops-gluekube", "scripts"))
import rotation as r  # noqa: E402

NOW = "2026-12-22T12:00:00Z"


def run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = r.main(argv + ["--json"])
    return code, json.loads(buf.getvalue())


class Files:
    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()

    def put(self, name, obj):
        p = os.path.join(self.dir.name, name)
        with open(p, "w") as f:
            json.dump(obj, f)
        return p


def knode(name, cp=False, ready=True, cordoned=False):
    labels = {"node-role.kubernetes.io/control-plane": ""} if cp else {}
    return {"metadata": {"name": name, "labels": labels},
            "spec": {"unschedulable": cordoned} if cordoned else {},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def kpod(ns, name, node="", labels=None, owner=("ReplicaSet", "x"), phase="Running",
         deleting=None, claims=(), grace=30):
    md = {"namespace": ns, "name": name, "labels": labels or {},
          "ownerReferences": [{"kind": owner[0], "name": owner[1]}] if owner else []}
    if deleting:
        md["deletionTimestamp"] = deleting
    spec = {"terminationGracePeriodSeconds": grace,
            "volumes": [{"name": c, "persistentVolumeClaim": {"claimName": c}} for c in claims]}
    if node:
        spec["nodeName"] = node
    return {"metadata": md, "spec": spec, "status": {"phase": phase}}


def kpvc(ns, name, pv):
    return {"metadata": {"namespace": ns, "name": name}, "spec": {"volumeName": pv}}


def kpv(name, node):
    return {"metadata": {"name": name}, "spec": {"nodeAffinity": {"required": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": [node]}]}]}}}}


def kpdb(ns, name, match, allowed=0):
    return {"metadata": {"namespace": ns, "name": name}, "spec": {"selector": {"matchLabels": match}},
            "status": {"disruptionsAllowed": allowed}}


def lst(items):
    return {"items": items}


class Names(unittest.TestCase):
    def test_suffix_added_or_bumped(self):
        self.assertEqual(r.next_name("clusterwide", set()), "clusterwide-1")
        self.assertEqual(r.next_name("clusterwide-1", set()), "clusterwide-2")
        self.assertEqual(r.next_name("pool-9", set()), "pool-10")

    def test_skips_names_in_use(self):
        self.assertEqual(r.next_name("pool", {"pool-1", "pool-2"}), "pool-3")

    def test_two_pools_do_not_collide(self):
        code, out = run(["names", "--pools", "a,a-1"])
        self.assertEqual(code, 0)
        news = [p["new_pool"] for p in out["pools"]]
        self.assertEqual(len(set(news) | {"a", "a-1"}), 4)

    def test_long_hostname_stops(self):
        code, out = run(["names", "--pools", "x" * 60])
        self.assertEqual(code, 2)
        self.assertIn("stop", out["pools"][0])


class Diff(unittest.TestCase):
    def setUp(self):
        self.f = Files()
        self.addCleanup(self.f.dir.cleanup)

    def diff(self, attached, nodes, mode="sync", old="clusterwide", new="clusterwide-1"):
        cluster = self.f.put("c.json", {"name": "c.example", "nodes": [
            {"hostname": h, "role": role} for h, role in attached]})
        kn = self.f.put("n.json", lst(nodes))
        return run(["diff", "--mode", mode, "--cluster-json", cluster, "--nodes-json", kn,
                    "--old-pools", old, "--new-pools", new])

    def masters(self, prefix="master-node-pool"):
        return [knode(f"{prefix}-{i}", cp=True) for i in range(3)]

    def test_worker_rotation_as_expected(self):
        attached = [(f"master-node-pool-{i}", "master") for i in range(3)] + \
                   [(f"worker-clusterwide-1-{i}", "worker") for i in range(2)]
        nodes = self.masters() + [knode(f"worker-clusterwide-{i}") for i in range(2)]
        code, out = self.diff(attached, nodes)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["remove"], ["worker-clusterwide-0", "worker-clusterwide-1"])
        self.assertEqual(len(out["add"]), 2)

    def test_old_pool_node_index_not_confused_with_new_pool(self):
        # worker-clusterwide-1 (old pool, index 1) vs worker-clusterwide-1-0 (new pool)
        self.assertTrue(r.pool_re("worker", ["clusterwide"]).fullmatch("worker-clusterwide-1"))
        self.assertFalse(r.pool_re("worker", ["clusterwide"]).fullmatch("worker-clusterwide-1-0"))

    def test_unrelated_removal_stops(self):
        attached = [(f"master-node-pool-{i}", "master") for i in range(3)] + [("worker-clusterwide-1-0", "worker")]
        nodes = self.masters() + [knode("worker-clusterwide-0"), knode("worker-customer-0")]
        code, out = self.diff(attached, nodes)
        self.assertEqual(code, 2)
        self.assertTrue(any("worker-customer-0" in s for s in out["stop"]))

    def test_old_pool_still_attached_stops(self):
        attached = [(f"master-node-pool-{i}", "master") for i in range(3)] + \
                   [("worker-clusterwide-0", "worker"), ("worker-clusterwide-1-0", "worker")]
        nodes = self.masters() + [knode("worker-clusterwide-0")]
        code, out = self.diff(attached, nodes)
        self.assertEqual(code, 2)
        self.assertTrue(any("still attached" in s for s in out["stop"]))

    def test_master_rotation_as_expected(self):
        attached = [(f"master-node-pool-{i}", "master") for i in range(3)] + \
                   [(f"master-node-pool-1-{i}", "master") for i in range(3)]
        code, out = self.diff(attached, self.masters(), mode="masters",
                              old="node-pool", new="node-pool-1")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["remove"], [])

    def test_master_old_pool_detached_too_early_stops(self):
        attached = [(f"master-node-pool-1-{i}", "master") for i in range(3)]
        code, out = self.diff(attached, self.masters(), mode="masters", old="node-pool", new="node-pool-1")
        self.assertEqual(code, 2)

    def test_even_new_master_count_stops(self):
        attached = [(f"master-node-pool-{i}", "master") for i in range(3)] + \
                   [(f"master-node-pool-1-{i}", "master") for i in range(2)]
        code, out = self.diff(attached, self.masters(), mode="masters", old="node-pool", new="node-pool-1")
        self.assertEqual(code, 2)
        self.assertTrue(any("even" in s for s in out["stop"]))


class Watch(unittest.TestCase):
    def setUp(self):
        self.f = Files()
        self.addCleanup(self.f.dir.cleanup)

    def watch(self, pods, pdbs=(), pvcs=(), pvs=(), nodes=None):
        nodes = nodes or [knode("worker-clusterwide-0", cordoned=True), knode("worker-clusterwide-1-0")]
        args = ["watch", "--old-pools", "clusterwide", "--now", NOW]
        for k, v in (("nodes", nodes), ("pods", pods), ("pdbs", pdbs), ("pvcs", pvcs), ("pvs", pvs)):
            args += [f"--{k}-json", self.f.put(f"{k}.json", lst(list(v)))]
        return run(args)

    def test_nothing_left(self):
        code, out = self.watch([kpod("default", "web", "worker-clusterwide-1-0")])
        self.assertEqual(code, 0)
        self.assertEqual(out["items"], [])

    def test_daemonset_ignored(self):
        code, _ = self.watch([kpod("kube-system", "calico", "worker-clusterwide-0", owner=("DaemonSet", "c"))])
        self.assertEqual(code, 0)

    def test_pdb_blocked_pod_gets_force_delete(self):
        code, out = self.watch([kpod("app", "api-1", "worker-clusterwide-0", labels={"app": "api"})],
                               pdbs=[kpdb("app", "api", {"app": "api"})])
        self.assertEqual(code, 1)
        self.assertEqual(out["items"][0]["commands"], ["kubectl delete pod api-1 -n app --force"])

    def test_pdb_with_disruptions_left_is_wait(self):
        code, out = self.watch([kpod("app", "api-1", "worker-clusterwide-0", labels={"app": "api"})],
                               pdbs=[kpdb("app", "api", {"app": "api"}, allowed=1)])
        self.assertEqual(code, 0)
        self.assertEqual(out["items"][0]["level"], "wait")

    def test_stuck_terminating(self):
        code, out = self.watch([kpod("app", "w", "worker-clusterwide-0", deleting="2026-12-22T11:50:00Z")])
        self.assertEqual(code, 1)
        self.assertIn("--force", out["items"][0]["commands"][0])

    def test_recently_terminating_is_wait(self):
        code, out = self.watch([kpod("app", "w", "worker-clusterwide-0", deleting="2026-12-22T11:59:30Z")])
        self.assertEqual(code, 0)

    def test_platform_pvc_pending_on_old_node(self):
        ns = "glueops-core-loki"
        code, out = self.watch(
            [kpod(ns, "loki-0", phase="Pending", owner=("StatefulSet", "loki"), claims=["storage-loki-0"])],
            pvcs=[kpvc(ns, "storage-loki-0", "pv-1")], pvs=[kpv("pv-1", "worker-clusterwide-0")])
        self.assertEqual(code, 1)
        self.assertEqual(out["items"][0]["commands"], [
            "kubectl delete pvc storage-loki-0 -n glueops-core-loki --wait=false",
            "kubectl delete pod loki-0 -n glueops-core-loki --force"])

    def test_customer_pvc_never_deleted(self):
        code, out = self.watch(
            [kpod("customer-db", "pg-0", "worker-clusterwide-0", owner=("StatefulSet", "pg"),
                  labels={"app": "pg"}, claims=["data-pg-0"])],
            pdbs=[kpdb("customer-db", "pg", {"app": "pg"})],
            pvcs=[kpvc("customer-db", "data-pg-0", "pv-2")], pvs=[kpv("pv-2", "worker-clusterwide-0")])
        self.assertEqual(code, 2)
        self.assertEqual(out["items"][0]["level"], "stop")
        self.assertEqual(out["items"][0]["commands"], [])

    def test_prometheus_name_outside_platform_namespace_is_customer(self):
        self.assertFalse(r.pvc_deletable("customer", "prometheus-data", "prometheus"))
        self.assertTrue(r.pvc_deletable("glueops-core-kube-prometheus-stack", "prometheus-db-0", "prometheus"))
        self.assertTrue(r.pvc_deletable("glueops-core-vault", "data-vault-0", "vault"))
        self.assertFalse(r.pvc_deletable("glueops-core-argocd", "redis-data", "redis"))

    def test_vault_gets_one_at_a_time_note(self):
        ns = "glueops-core-vault"
        code, out = self.watch(
            [kpod(ns, "vault-0", "worker-clusterwide-0", owner=("StatefulSet", "vault"),
                  labels={"app": "vault"}, claims=["data-vault-0"])],
            pdbs=[kpdb(ns, "vault", {"app": "vault"})],
            pvcs=[kpvc(ns, "data-vault-0", "pv-3")], pvs=[kpv("pv-3", "worker-clusterwide-0")])
        self.assertEqual(code, 1)
        item = out["items"][0]
        self.assertEqual(item["commands"][0], "kubectl delete pvc data-vault-0 -n glueops-core-vault --wait=false")
        self.assertIn("one pod at a time", item["note"])

    def test_unscheduled_pending_is_check(self):
        code, out = self.watch([kpod("app", "web-x", phase="Pending")])
        self.assertEqual(code, 1)
        self.assertEqual(out["items"][0]["level"], "check")

    def test_selector_expressions(self):
        sel = {"matchExpressions": [{"key": "tier", "operator": "In", "values": ["db"]},
                                    {"key": "canary", "operator": "DoesNotExist"}]}
        self.assertTrue(r.selector_matches(sel, {"tier": "db"}))
        self.assertFalse(r.selector_matches(sel, {"tier": "db", "canary": "1"}))
        self.assertTrue(r.selector_matches({}, {"a": "b"}))


if __name__ == "__main__":
    unittest.main()
