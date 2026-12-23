"""Run with: python3 -m unittest discover -s tests"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "code-terraform", "scripts"))
import pr_plan as pp  # noqa: E402

PLAN_TEXT = '''  # module.pool["clusterwide-1"].proxmox_vm.node["0"] will be created
  + resource "proxmox_vm" "node" {
      + name         = "worker-clusterwide-1-0"
      + private_ip   = "10.0.0.5"
      + password     = (sensitive value)
      + api_key      = "plaintext-key"
      + "AUTH_TOKEN" = "abc"
      + tags         = {
          + "role" = "worker"
        }
      + user_data    = <<-EOT
            #cloud-config
            chpasswd: {list: "root:hunter2"}
        EOT
      + description  = "wgl_abcdefghijklmnopqrstuvwxyz"
      + note         = "-----BEGIN OPENSSH PRIVATE KEY-----"
      + authored_by  = "ops"
    }
'''


def plan_json(actions):
    return {"resource_changes": [{"address": f"r.{i}", "type": "terraform_data", "mode": "managed",
                                  "change": {"actions": a}} for i, a in enumerate(actions)]}


class Redact(unittest.TestCase):
    def setUp(self):
        self.out, self.n = pp.redact(PLAN_TEXT)

    def test_secrets_gone(self):
        for s in ["plaintext-key", "hunter2", "wgl_abc", "BEGIN OPENSSH", '"abc"']:
            self.assertNotIn(s, self.out, s)

    def test_useful_values_kept(self):
        for s in ["worker-clusterwide-1-0", "10.0.0.5", "(sensitive value)", '"role" = "worker"', '"ops"']:
            self.assertIn(s, self.out, s)

    def test_heredoc_collapsed_and_closed(self):
        self.assertIn("user_data    = (redacted multi-line value)", self.out)
        self.assertIn("EOT", self.out)
        self.assertNotIn("#cloud-config", self.out)

    def test_counts(self):
        self.assertEqual(self.n, 5)


class Build(unittest.TestCase):
    def test_markdown_and_exit_code(self):
        md, code, truncated = pp.build(plan_json([["create"], ["delete"]]), PLAN_TEXT, "Plan: step 0")
        self.assertTrue(md.startswith("## Plan: step 0"))
        self.assertIn("1 create, 1 delete", md)
        self.assertIn("<details>", md)
        self.assertEqual(code, 1)
        self.assertFalse(truncated)

    def test_creates_only_is_zero(self):
        _, code, _ = pp.build(plan_json([["create"], ["update"]]), "x", "Plan")
        self.assertEqual(code, 0)

    def test_long_plan_truncated_under_github_limit(self):
        md, _, truncated = pp.build(plan_json([["create"]]), "  + x = 1\n" * 20000, "Plan")
        self.assertTrue(truncated)
        self.assertLess(len(md), pp.GITHUB_BODY_LIMIT)

    def test_backticks_cannot_break_the_code_block(self):
        md, _, _ = pp.build(plan_json([["create"]]), "a = \"```\"", "Plan")
        self.assertEqual(md.count("```"), 2)


if __name__ == "__main__":
    unittest.main()
