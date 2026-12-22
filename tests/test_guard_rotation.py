"""Run with: python3 -m unittest discover -s tests

The guard rules added for node pool rotation: PVC deletes, plan-file applies, merges and pushes.
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import iac_guard as g  # noqa: E402


def decide(cmd):
    r = g.check_command(cmd)
    if r is None:
        return "pass"
    return "deny" if isinstance(r, g.Deny) else "ask"


class PvcDelete(unittest.TestCase):
    def test_platform_pvcs_only_ask(self):
        for c in ["kubectl delete pvc storage-loki-0 -n glueops-core-loki --wait=false",
                  "kubectl delete pvc prometheus-db-0 -n glueops-core-kube-prometheus-stack",
                  "kubectl -n glueops-core-vault delete pvc data-vault-0",
                  "kubectl delete pvc/data-vault-0 --namespace=glueops-core-vault",
                  "kubectl delete persistentvolumeclaim data-vault-1 -nglueops-core-vault"]:
            self.assertEqual(decide(c), "ask", c)

    def test_customer_and_unverifiable_denied(self):
        for c in ["kubectl delete pvc data-pg-0 -n customer-db",
                  "kubectl delete pvc prometheus-data -n customer",           # name alone is not enough
                  "kubectl delete pvc redis-data -n glueops-core-argocd",     # platform, but not allowed
                  "kubectl delete pvc storage-loki-0",                         # no namespace
                  "kubectl delete pvc --all -n glueops-core-loki",
                  "kubectl delete pvc -l app=loki -n glueops-core-loki",
                  "kubectl delete pvc -A",
                  "kubectl delete pvc,pod data-pg-0 -n customer-db",
                  "kubectl delete pod/x pvc/data-pg-0 -n customer-db",
                  "kubectl delete pvc data-vault-0 redis-data -n glueops-core-argocd && echo",  # one blocked name
                  "bash -c 'kubectl delete pvc data-pg-0 -n customer-db'",
                  "gluekube-ssh ssh c.example --profile nonprod -- 'kubectl delete pvc data-pg-0 -n app'"]:
            self.assertEqual(decide(c), "deny", c)

    def test_deny_wins_in_a_chain(self):
        self.assertEqual(decide("kubectl get pvc -A; kubectl delete pvc d -n app"), "deny")

    def test_dry_run_and_other_deletes_unchanged(self):
        self.assertEqual(decide("kubectl delete pvc data-pg-0 -n customer-db --dry-run=client"), "pass")
        self.assertEqual(decide("kubectl delete pod pg-0 -n customer-db --force"), "ask")
        self.assertEqual(decide("kubectl get pvc -A"), "pass")


class TofuApply(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        os.mkdir(os.path.join(self.d.name, "module"))
        g.CWD = self.d.name
        self.addCleanup(setattr, g, "CWD", None)

    def test_without_plan_file_denied(self):
        for c in ["tofu apply", "tofu apply -auto-approve", "terraform apply -var-file=prod.tfvars",
                  "tofu apply -var foo=bar -target module.x", "tofu -chdir=module apply -auto-approve",
                  "tofu apply module"]:  # old style: a directory, not a plan
            self.assertEqual(decide(c), "deny", c)

    def test_with_plan_file_asks(self):
        for c in ["tofu apply plan.out", "tofu apply /tmp/x/plan.out", "tofu -chdir=module apply plan.out",
                  'tofu apply "$T/plan.out"']:
            self.assertEqual(decide(c), "ask", c)

    def test_plan_still_passes(self):
        self.assertEqual(decide("tofu plan -out=plan.out"), "pass")


class MergeAndPush(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        run = lambda *a: subprocess.run(["git", *a], cwd=self.d.name, capture_output=True, check=True)
        run("init", "-q", "-b", "main")
        run("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
        self.run_git = run
        g.CWD = self.d.name
        self.addCleanup(setattr, g, "CWD", None)

    def test_merge_asks(self):
        self.assertEqual(decide("gh pr merge 12 --squash"), "ask")
        self.assertEqual(decide("gh api -X PUT repos/o/r/pulls/12/merge"), "ask")
        self.assertEqual(decide("gh pr create --title x --body-file b.md"), "pass")
        self.assertEqual(decide("gh pr view 12"), "pass")

    def test_push_to_default_branch_asks(self):
        self.assertEqual(decide("git push"), "ask")                  # on main
        self.assertEqual(decide("git push origin main"), "ask")
        self.assertEqual(decide("git push origin HEAD:refs/heads/master"), "ask")

    def test_push_feature_branch_passes(self):
        self.run_git("checkout", "-q", "-b", "rotate-workers/c-add-pools")
        self.assertEqual(decide("git push -u origin rotate-workers/c-add-pools"), "pass")
        self.assertEqual(decide("git push"), "pass")
        self.assertEqual(decide("git push origin HEAD"), "pass")
        self.assertEqual(decide("git push origin feature:main"), "ask")

    def test_force_push_asks(self):
        self.run_git("checkout", "-q", "-b", "f")
        self.assertEqual(decide("git push --force-with-lease origin f"), "ask")
        self.assertEqual(decide("git push -f"), "ask")


if __name__ == "__main__":
    unittest.main()
