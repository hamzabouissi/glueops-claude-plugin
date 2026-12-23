"""Run with: python3 -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import iac_guard  # noqa: E402

GUARD = os.path.join(HERE, "..", "hooks", "iac_guard.py")

ASKS = [
    "tofu apply",
    "terraform destroy -auto-approve",
    "cd mod && tofu state rm aws_instance.x",
    "tofu -chdir=examples/test apply",
    "kubectl delete pod foo",
    "kubectl -n kube-system delete pod foo",
    "kubectl --context prod apply -f x.yaml",
    "kubectl rollout restart deploy/x",
    "KUBECONFIG=/tmp/k kubectl drain node-1",
    "sudo kubectl cordon node-1",
    "kubectl get secret db -o yaml",
    "helm upgrade --install x ./chart",
    "helm -n monitoring uninstall prom",
    "ansible-playbook -i inventory/hosts.yaml playbooks/sync-resources.yaml",
    "make sync",
    "make -C GlueKube upgrade-control-plane",
    "make migrate-calico-registry",
    "molecule test -s test-cluster",
    "bash -c 'kubectl delete ns x'",
    "kubectl get pods; kubectl delete pod x",
    "captain-utils crds apply --version v0.1.6 --yes -o json",
    "captain-utils --kube-context prod platform upgrade --version v0.85.0 --yes",
    "captain-utils argocd upgrade --version 9.3.7 --yes",
    "captain-utils aws calico upgrade --yes",
    "gluekube-ssh action run nonprod.foo.onglueops.com 'Upgrade Kubernetes' --profile nonprod --yes --wait -o json",
    "gluekube-ssh ssh foo.onglueops.com --profile nonprod -o json -- 'kubectl delete pod x'",
    "gluekube-ssh ansible foo.onglueops.com --profile nonprod -- ansible-playbook site.yaml",
    "gluekube-ssh kubeconfig foo.onglueops.com --profile nonprod --yes",
    "gluekube-ssh profile remove nonprod",
    'curl -X POST -H "X-API-KEY: $K" "$AUTOGLUE_BASE_URL/clusters/abc/actions/def/runs"',
]

PASSES = [
    "tofu plan",
    "tofu init -backend=false && tofu validate && tofu test",
    "tofu state list",
    "kubectl get pods -A",
    "kubectl get pods | grep apply",
    "kubectl describe node node-1",
    "kubectl apply --dry-run=server -f x.yaml",
    "kubectl diff -f x.yaml",
    "kubectl rollout status deploy/x",
    "kubectl get secrets",
    "helm template x ./chart",
    "helm upgrade x ./chart --dry-run",
    "helm list -A",
    "ansible-playbook --check --diff -i inv site.yaml",
    "ansible-playbook --syntax-check site.yaml",
    "make .env",
    "make ping-servers",
    "molecule list",
    "echo 'kubectl delete pod x'",
    "grep -r 'tofu apply' docs/",
    "git commit -m 'fix: tofu apply ordering'",
    "captain-utils versions diff -o json",
    "captain-utils crds check --version v0.1.6 -o json",
    "captain-utils platform diff --version v0.85.0 -o json --no-diff",
    "captain-utils aws nodepools --dry-run -o json",
    "captain-utils pods list -o json",
    "gluekube-ssh cluster show foo.onglueops.com --profile nonprod -o json",
    "gluekube-ssh run show foo.onglueops.com r1 --profile nonprod --wait -o json",
    "gluekube-ssh ssh foo.onglueops.com --profile nonprod -o json -- 'kubectl get nodes'",
    "gluekube-ssh kubectl foo.onglueops.com --profile nonprod --detach -o json",
    "gluekube-ssh action list foo.onglueops.com --profile nonprod -o json",
    'curl -s -H "X-API-KEY: $K" "$AUTOGLUE_BASE_URL/clusters/abc/runs/r1/logs"',
]


class GuardRules(unittest.TestCase):
    def test_asks(self):
        for cmd in ASKS:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(iac_guard.check_command(cmd))

    def test_passes(self):
        for cmd in PASSES:
            with self.subTest(cmd=cmd):
                self.assertIsNone(iac_guard.check_command(cmd))


class GuardProtocol(unittest.TestCase):
    def run_guard(self, payload, env=None):
        return subprocess.run(
            [sys.executable, GUARD], input=json.dumps(payload),
            capture_output=True, text=True, env={**os.environ, **(env or {})},
        )

    def test_ask_output_shape(self):
        out = self.run_guard({"tool_name": "Bash", "tool_input": {"command": "tofu apply plan.out"}, "cwd": "/x"})
        decision = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "PreToolUse")
        self.assertEqual(decision["permissionDecision"], "ask")
        self.assertIn("/x", decision["permissionDecisionReason"])

    def test_deny_output_shape(self):
        out = self.run_guard({"tool_name": "Bash", "tool_input": {"command": "tofu apply -auto-approve"}, "cwd": "/x"})
        decision = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("plan -out", decision["permissionDecisionReason"])

    def test_silent_when_safe(self):
        out = self.run_guard({"tool_name": "Bash", "tool_input": {"command": "tofu plan"}})
        self.assertEqual(out.stdout, "")

    def test_off_switch(self):
        out = self.run_guard({"tool_name": "Bash", "tool_input": {"command": "tofu apply"}},
                             env={"GLUEOPS_IAC_GUARD": "off"})
        self.assertEqual(out.stdout, "")


if __name__ == "__main__":
    unittest.main()
