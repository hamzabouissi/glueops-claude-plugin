"""Run with: python3 -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT_DIR = os.path.join(HERE, "..", "skills", "code-waggle", "scripts")
sys.path.insert(0, SCRIPT_DIR)
import capacity as cap  # noqa: E402

SLOT = {"id": "s1", "name": "medium", "vcpu": 4, "ram_gb": 8, "disk_gb": 50}


def hv(i, cpu, ram, disk, sched=True, dc="dc1"):
    return {"id": f"h{i}", "name": f"pve{i}", "datacenter_id": dc, "cpu_bookable": cpu,
            "ram_gb_bookable": ram, "disk_gb_bookable": disk, "schedulable": sched,
            "last_synced_at": "2026-12-01T00:00:00Z"}


class Scheduler(unittest.TestCase):
    def test_spreads_then_balances_cpu(self):
        hvs = [hv(1, 16, 64, 500), hv(2, 32, 64, 500), hv(3, 16, 64, 500)]
        fit, ok, work = cap.plan(hvs, SLOT, 3, {})
        self.assertTrue(ok)
        self.assertEqual([w["new"] for w in work], [1, 1, 1])
        fit, ok, work = cap.plan(hvs, SLOT, 4, {})
        self.assertEqual({w["name"]: w["new"] for w in work}["pve2"], 2)  # 4th goes to most CPU left

    def test_existing_pool_biases_spread(self):
        hvs = [hv(1, 32, 64, 500), hv(2, 32, 64, 500)]
        _, _, work = cap.plan(hvs, SLOT, 1, {"h1": 2})
        self.assertEqual({w["name"]: w["new"] for w in work}, {"pve1": 0, "pve2": 1})

    def test_all_or_nothing_reports_fit(self):
        hvs = [hv(1, 8, 64, 500), hv(2, 4, 64, 500)]
        fit, ok, _ = cap.plan(hvs, SLOT, 4, {})
        self.assertEqual((fit, ok), (3, False))

    def test_every_resource_must_fit(self):
        fit, ok, _ = cap.plan([hv(1, 64, 7, 500)], SLOT, 1, {})  # RAM short
        self.assertFalse(ok)

    def test_max_fit(self):
        self.assertEqual(cap.max_fit([hv(1, 16, 64, 120), hv(2, 4, 8, 50)], SLOT, {}), 3)  # disk caps pve1 at 2


class Cli(unittest.TestCase):
    def run_cli(self, args, hvs, placements=None, pool=None):
        with tempfile.TemporaryDirectory() as d:
            files = {"hv": {"items": hvs}, "slots": {"items": [SLOT]},
                     "pl": {"items": placements or []}, "pool": pool or {}}
            paths = {}
            for k, v in files.items():
                paths[k] = os.path.join(d, k + ".json")
                with open(paths[k], "w") as f:
                    json.dump(v, f)
            return subprocess.run(
                [sys.executable, os.path.join(SCRIPT_DIR, "capacity.py"), *args,
                 "--hypervisors-json", paths["hv"], "--slots-json", paths["slots"],
                 "--placements-json", paths["pl"], "--pool-json", paths["pool"]],
                capture_output=True, text=True)

    def test_new_pool_fits(self):
        out = self.run_cli(["--datacenter", "dc1", "--slot", "medium", "--count", "2"], [hv(1, 16, 64, 500)])
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_new_pool_does_not_fit_and_names_resource(self):
        out = self.run_cli(["--datacenter", "dc1", "--slot", "s1", "--count", "3"],
                           [hv(1, 8, 64, 500), hv(2, 64, 64, 10, sched=True), hv(3, 64, 64, 500, sched=False)])
        self.assertEqual(out.returncode, 1)
        self.assertIn("only 2 of 3", out.stdout)
        self.assertIn("pve2: disk", out.stdout)
        self.assertIn("excluded (schedulable=false): pve3", out.stdout)

    def test_grow_pool(self):
        pool = {"id": "p1", "datacenter_id": "dc1", "slot_id": "s1", "desired_count": 2}
        pls = [{"hypervisor_id": "h1"}, {"hypervisor_id": "h1"}]
        out = self.run_cli(["--pool", "p1", "--desired", "3"], [hv(1, 32, 64, 500), hv(2, 8, 64, 500)], pls, pool)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout, r"pve2\s+1")

    def test_shrink_needs_nothing(self):
        pool = {"id": "p1", "datacenter_id": "dc1", "slot_id": "s1", "desired_count": 2}
        out = self.run_cli(["--pool", "p1", "--desired", "1"], [hv(1, 32, 64, 500)],
                           [{"hypervisor_id": "h1"}, {"hypervisor_id": "h1"}], pool)
        self.assertEqual(out.returncode, 0)
        self.assertIn("shrinking", out.stdout)

    def test_unknown_slot_errors(self):
        out = self.run_cli(["--datacenter", "dc1", "--slot", "huge", "--count", "1"], [hv(1, 32, 64, 500)])
        self.assertEqual(out.returncode, 2)


if __name__ == "__main__":
    unittest.main()
