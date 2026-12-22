"""Run with: python3 -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT_DIR = os.path.join(HERE, "..", "skills", "code-terraform", "scripts")
sys.path.insert(0, SCRIPT_DIR)
import plan_review as pr  # noqa: E402


def rc(address, actions, before=None, after=None, replace_paths=None, mode="managed"):
    t = address.split(".")[-2] if address.count(".") >= 1 else address
    return {"address": address, "type": t, "mode": mode,
            "change": {"actions": actions, "before": before, "after": after,
                       **({"replace_paths": replace_paths} if replace_paths else {})}}


def findings(*changes):
    return pr.analyse({"resource_changes": list(changes)})["findings"]


class Rules(unittest.TestCase):
    def test_clean_plan(self):
        r = pr.analyse({"resource_changes": [rc("aws_vpc.this", ["create"]), rc("aws_vpc.x", ["no-op"])]})
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["counts"], {"create": 1})

    def test_waggle_pool_replace_stops(self):
        f = findings(rc("module.waggle.waggle_pools.nodes", ["delete", "create"], replace_paths=[["slot_id"]]))
        self.assertEqual(f[0]["severity"], "stop")
        self.assertIn("slot_id", f[0]["message"])

    def test_waggle_pool_shrink_reviews(self):
        f = findings(rc("waggle_pools.nodes", ["update"], {"desired_count": 5}, {"desired_count": 3}))
        self.assertEqual(f[0]["severity"], "review")
        self.assertIn("releases 2", f[0]["message"])

    def test_waggle_pool_grow_points_to_capacity(self):
        f = findings(rc("waggle_pools.nodes", ["update"], {"desired_count": 3}, {"desired_count": 5}))
        self.assertIn("/waggle-capacity", f[0]["message"])

    def test_ssh_key_delete_stops(self):
        f = findings(rc("autoglue_ssh_key.ssh_key", ["delete"]))
        self.assertEqual(f[0]["severity"], "stop")

    def test_cluster_delete_stops(self):
        self.assertEqual(findings(rc("autoglue_cluster.this", ["delete"]))[0]["severity"], "stop")

    def test_attachment_detach_lists_ids(self):
        f = findings(rc("autoglue_node_pool_servers.this", ["update"],
                        {"server_ids": ["a", "b", "c"]}, {"server_ids": ["a"]}))
        self.assertIn("detaches 2 id(s): b, c", f[0]["message"])

    def test_node_vm_replace_reviews_with_reason(self):
        f = findings(rc("module.nodes.proxmox_virtual_environment_vm.cluster_node[\"m1\"]",
                        ["create", "delete"], replace_paths=[["clone", 0, "vm_id"]]))
        self.assertEqual(f[0]["severity"], "review")
        self.assertIn("clone.0.vm_id", f[0]["message"])
        self.assertIn("etcd", f[0]["message"])

    def test_generic_delete_reviews(self):
        f = findings(rc("aws_s3_bucket.logs", ["delete"]))
        self.assertEqual((f[0]["severity"], f[0]["action"]), ("review", "delete"))

    def test_data_sources_ignored(self):
        self.assertEqual(findings(rc("data.waggle_slots.s", ["read"], mode="data")), [])

    def test_stops_sort_first(self):
        f = findings(rc("aws_s3_bucket.a", ["delete"]), rc("autoglue_ssh_key.k", ["delete"]))
        self.assertEqual(f[0]["severity"], "stop")


class Cli(unittest.TestCase):
    def run_cli(self, plan):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as f:
                json.dump(plan, f)
            return subprocess.run([sys.executable, os.path.join(SCRIPT_DIR, "plan_review.py"), p],
                                  capture_output=True, text=True)

    def test_exit_codes(self):
        self.assertEqual(self.run_cli({"resource_changes": [rc("aws_vpc.a", ["create"])]}).returncode, 0)
        self.assertEqual(self.run_cli({"resource_changes": [rc("aws_vpc.a", ["delete"])]}).returncode, 1)
        out = self.run_cli({"resource_changes": [rc("autoglue_ssh_key.k", ["delete"])]})
        self.assertEqual(out.returncode, 2)
        self.assertIn("STOP", out.stdout)
        self.assertEqual(self.run_cli({"errored": True, "resource_changes": []}).returncode, 2)


if __name__ == "__main__":
    unittest.main()
