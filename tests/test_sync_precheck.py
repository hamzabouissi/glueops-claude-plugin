"""Run with: python3 -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT_DIR = os.path.join(HERE, "..", "skills", "ops-gluekube", "scripts")
sys.path.insert(0, SCRIPT_DIR)
import sync_precheck as sp  # noqa: E402


def inv(masters, workers, ips=None):
    names = masters + workers
    ips = ips or {n: f"10.0.0.{i + 10}" for i, n in enumerate(names)}
    return {
        "masters": {"hosts": masters},
        "workers": {"hosts": workers},
        "_meta": {"hostvars": {n: {"ip": ips[n]} for n in names}},
    }


def node(cp=False, ready=True, cordoned=False):
    return {"control_plane": cp, "ready": ready, "unschedulable": cordoned}


M3 = ["master-node-1", "master-node-2", "master-node-3"]
CLUSTER = {**{m: node(cp=True) for m in M3}, "worker-node-1": node(), "worker-node-2": node()}


class Analyse(unittest.TestCase):
    def test_in_sync(self):
        r = sp.analyse(inv(M3, ["worker-node-1", "worker-node-2"]), CLUSTER)
        self.assertEqual((r["to_add"], r["to_remove"], r["stops"]), ([], [], []))

    def test_scale_up_is_clean(self):
        r = sp.analyse(inv(M3, ["worker-node-1", "worker-node-2", "worker-node-3"]), CLUSTER)
        self.assertEqual([a["name"] for a in r["to_add"]], ["worker-node-3"])
        self.assertEqual(r["stops"], [])

    def test_scale_down_warns_on_ready_node(self):
        r = sp.analyse(inv(M3, ["worker-node-1"]), CLUSTER)
        self.assertEqual([x["name"] for x in r["to_remove"]], ["worker-node-2"])
        self.assertEqual(r["stops"], [])
        self.assertTrue(any("Ready and schedulable" in w for w in r["warnings"]))

    def test_typo_in_inventory_stops(self):
        r = sp.analyse(inv(M3, ["worker-node-1", "worker_node-2"]), CLUSTER)
        self.assertTrue(any("worker-node-2" in s and "same machine" in s for s in r["stops"]))

    def test_misspelling_stops(self):
        r = sp.analyse(inv(M3, ["worker-node-1", "wroker-node-2"]), CLUSTER)
        self.assertTrue(any("same machine" in s for s in r["stops"]))

    def test_replacing_a_worker_is_not_a_mismatch(self):
        r = sp.analyse(inv(M3, ["worker-node-1", "worker-node-3"]), CLUSTER)
        self.assertEqual(r["stops"], [])
        self.assertEqual([x["name"] for x in r["to_remove"]], ["worker-node-2"])

    def test_fqdn_vs_short_name_stops(self):
        r = sp.analyse(inv(M3, ["worker-node-1", "worker-node-2.example.com"]), CLUSTER)
        self.assertTrue(any("same machine" in s for s in r["stops"]))

    def test_even_masters_stops(self):
        r = sp.analyse(inv(M3[:2], ["worker-node-1", "worker-node-2"]), CLUSTER)
        self.assertTrue(any("must be odd" in s for s in r["stops"]))

    def test_role_from_label_not_hostname(self):
        cluster = {**CLUSTER, "cp-4": node(cp=True), "cp-5": node(cp=True)}
        r = sp.analyse(inv(M3, ["worker-node-1", "worker-node-2"]), cluster)
        self.assertTrue(any("control-plane node(s)" in w for w in r["warnings"]))

    def test_role_mismatch_stops(self):
        r = sp.analyse(inv(M3[:1] + ["worker-node-1", "master-node-2"], ["master-node-3", "worker-node-2"]), CLUSTER)
        self.assertTrue(any("sync does not change a node's role" in s for s in r["stops"]))

    def test_duplicate_ip_stops(self):
        names = M3 + ["worker-node-1", "worker-node-2"]
        ips = {n: "10.0.0.1" if n.startswith("worker") else f"10.0.1.{i}" for i, n in enumerate(names)}
        r = sp.analyse(inv(M3, ["worker-node-1", "worker-node-2"], ips), CLUSTER)
        self.assertTrue(any("duplicate ip" in s for s in r["stops"]))

    def test_empty_cluster_stops(self):
        r = sp.analyse(inv(M3, []), {})
        self.assertTrue(any("no nodes" in s for s in r["stops"]))


class Cli(unittest.TestCase):
    def run_cli(self, inventory, nodes_items):
        with tempfile.TemporaryDirectory() as d:
            ip, np_ = os.path.join(d, "inv.json"), os.path.join(d, "nodes.json")
            with open(ip, "w") as f:
                json.dump(inventory, f)
            with open(np_, "w") as f:
                json.dump({"items": nodes_items}, f)
            return subprocess.run([sys.executable, os.path.join(SCRIPT_DIR, "sync_precheck.py"),
                                   "--inventory-json", ip, "--nodes-json", np_],
                                  capture_output=True, text=True)

    @staticmethod
    def k8s_node(name, cp=False):
        labels = {sp.CONTROL_PLANE_LABEL: ""} if cp else {}
        return {"metadata": {"name": name, "labels": labels},
                "status": {"conditions": [{"type": "Ready", "status": "True"}]}, "spec": {}}

    def test_exit_codes(self):
        items = [self.k8s_node("m1", cp=True), self.k8s_node("w1"), self.k8s_node("w2")]
        self.assertEqual(self.run_cli(inv(["m1"], ["w1", "w2"]), items).returncode, 0)
        self.assertEqual(self.run_cli(inv(["m1"], ["w1"]), items).returncode, 1)
        out = self.run_cli(inv(["m1"], ["w1", "W2"]), items)
        self.assertEqual(out.returncode, 2)
        self.assertIn("STOP", out.stdout)


if __name__ == "__main__":
    unittest.main()
