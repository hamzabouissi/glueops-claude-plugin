#!/usr/bin/env python3
"""PreToolUse guard for infrastructure commands run through the Bash tool.

When a command would change real infrastructure, it returns permissionDecision "ask", so the
user confirms it and sees which cluster or directory it targets. Everything else gets no output
and goes through as normal.

Two things are denied outright, because a quick "yes" to them cannot be undone or skips the
review the flow depends on:
  - deleting a PVC that is not one of the platform's prometheus/loki/vault PVCs (pvc_policy.py),
    or any PVC delete whose namespace and names cannot be checked (no -n, --all, -l, -f);
  - `tofu apply` / `terraform apply` without a saved plan file, which applies a plan nobody
    reviewed. Plan with -out, review it, apply that file.
The user can still run either themselves (`! <command>` in the prompt).

Each segment of a compound command (&&, ||, ;, |) is checked on its own, and the verb is
found by parsing the arguments rather than matching the whole string. Without that,
`kubectl get pods | grep apply` would trigger the prompt.

Set GLUEOPS_IAC_GUARD=off to turn the guard off.
"""

import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import secret_rules  # noqa: E402
from pvc_policy import pvc_deletable  # noqa: E402


class Deny(str):
    """A reason that denies the command instead of asking."""


def same_kind(reason, text):
    return Deny(text) if isinstance(reason, Deny) else text


# Set by main() from the hook payload: the directory the Bash command runs in.
CWD = None

TF_MUTATING = {"apply", "destroy", "import", "force-unlock", "taint", "untaint"}
TF_STATE_MUTATING = {"rm", "mv", "push", "replace-provider"}

KUBECTL_MUTATING = {
    "apply", "create", "delete", "edit", "patch", "replace", "scale", "autoscale",
    "drain", "cordon", "uncordon", "taint", "label", "annotate", "set", "expose", "run",
}
KUBECTL_ROLLOUT_MUTATING = {"restart", "undo", "pause", "resume"}
# Flags whose value is a separate token. Skipping their values lets the parser find the verb
# in `kubectl -n kube-system delete pod x`.
KUBECTL_VALUE_FLAGS = {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s", "--server"}
KUBECTL_DELETE_VALUE_FLAGS = KUBECTL_VALUE_FLAGS | {
    "-l", "--selector", "--field-selector", "-f", "--filename", "-k", "--kustomize", "-o", "--output",
    "--grace-period", "--timeout", "--cascade", "--wait", "--raw"}
PVC_RESOURCES = {"pvc", "pvcs", "persistentvolumeclaim", "persistentvolumeclaims"}

TF_VALUE_FLAGS = {"-var", "-var-file", "-target", "-replace", "-lock-timeout", "-parallelism",
                  "-state", "-state-out", "-backup", "-exclude"}

# Pushing to these branches, or merging a PR, can start a pipeline that applies the change.
PROTECTED_BRANCHES = {"main", "master"}
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
GIT_PUSH_VALUE_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}

HELM_MUTATING = {"install", "upgrade", "uninstall", "delete", "rollback"}
HELM_VALUE_FLAGS = {"-n", "--namespace", "--kube-context", "--kubeconfig"}

# The GlueKube Makefile targets that run playbooks against a live cluster (see GlueKube/Makefile).
GLUEKUBE_MAKE_TARGETS = re.compile(
    r"^(setup|sync|rotate-master-nodes|label-taint-nodes|rotate-certs-with-config|"
    r"upgrade-cluster|upgrade-control-plane|migrate-[\w-]+|defrag-etcd)$"
)

# Molecule scenarios here build and destroy real VMs on Proxmox.
MOLECULE_MUTATING = {"test", "create", "converge", "destroy", "prepare", "side-effect", "cleanup", "reset"}

ANSIBLE_SAFE_FLAGS = {"--check", "-C", "--syntax-check", "--list-hosts", "--list-tasks", "--list-tags"}

WRAPPERS = {"sudo", "env", "time", "nice", "nohup", "exec", "command"}

# captain-utils (GlueOps/captain-utils): the subcommands its README lists as changing the cluster.
# The `aws eks-addons|kubernetes|nodepools` commands only edit files in the captain repo, which
# the user reviews as a diff, so they are not here.
CAPTAIN_UTILS_MUTATING = {("crds", "apply"), ("platform", "upgrade"), ("argocd", "upgrade"), ("aws", "calico")}
CAPTAIN_UTILS_VALUE_FLAGS = {"--captain-dir", "--kube-context", "-o", "--output", "--version", "--chart-dir",
                             "--chart", "--wait-timeout", "--kubernetes-version", "--target"}

# gluekube-ssh (GlueOps/gluekube-ssh). `ssh ... -- cmd` and `ansible ... -- cmd` run a real
# command on a node, so the words after `--` are checked like any other command.
GLUEKUBE_SSH_VALUE_FLAGS = {"--profile", "--org", "-o", "--output", "--node", "--local-port", "--timeout",
                            "--dir", "--kubeconfig", "--github-org", "--endpoint"}

# POST /clusters/{id}/actions/{id}/runs on the AutoGlue API runs a GlueKube make target.
AUTOGLUE_RUN_URL = re.compile(r"/clusters/[^/\s]+/actions/[^/\s]+/runs\b")


def split_segments(command):
    """Split a shell command on && || ; | and newlines, outside quotes."""
    segments, buf, quote, i = [], [], None, 0
    while i < len(command):
        c = command[i]
        if quote:
            buf.append(c)
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < len(command):
                buf.append(command[i + 1])
                i += 1
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif c in ";|&\n":
            if c == "&" and command[i + 1:i + 2] != "&":
                buf.append(c)  # a lone & (background, or part of 2>&1), not a separator
            else:
                segments.append("".join(buf))
                buf = []
                if command[i + 1:i + 2] == c:
                    i += 1
        else:
            buf.append(c)
        i += 1
    segments.append("".join(buf))
    return [s.strip() for s in segments if s.strip()]


def tokens_of(segment):
    try:
        toks = shlex.split(segment)
    except ValueError:
        toks = segment.split()
    # Drop leading VAR=value assignments and wrappers like sudo/env.
    # A wrapper with nothing after it (a bare `env`) is the command itself.
    while toks and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]) or
                    (toks[0] in WRAPPERS and any(not t.startswith("-") for t in toks[1:]))):
        toks = toks[1:]
    return toks


def first_positional(args, value_flags):
    """Return (verb, rest) for the first argument that is not a flag or a flag's value."""
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            if a in value_flags:
                i += 1
            i += 1
            continue
        return a, args[i + 1:]
    return None, []


def positionals(args, value_flags):
    """Every argument that is not a flag or a flag's value, up to a bare `--`."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if a.startswith("-"):
            if a in value_flags:
                i += 1
        else:
            out.append(a)
        i += 1
    return out


def after_double_dash(args):
    return args[args.index("--") + 1:] if "--" in args else []


def has_dry_run(args):
    return any(a == "--dry-run" or a.startswith("--dry-run=") and a != "--dry-run=none" for a in args)


def classify(toks):
    """Return a reason string if the command mutates infrastructure, else None."""
    if not toks:
        return None
    prog = os.path.basename(toks[0])
    args = toks[1:]

    if os.environ.get("GLUEOPS_SECRET_GUARD", "").lower() != "off":
        secret = secret_rules.bash_reason(prog, args)
        if secret:
            return secret

    if prog in {"bash", "sh", "zsh"} and "-c" in args:
        idx = args.index("-c")
        if idx + 1 < len(args):
            return check_command(args[idx + 1])
        return None

    if prog in {"tofu", "terraform"}:
        verb, rest = first_positional(args, set())
        if verb == "apply":
            return tf_apply_reason(prog, args, rest)
        if verb in TF_MUTATING:
            return f"`{prog} {verb}` changes real infrastructure or state"
        if verb == "state":
            sub, _ = first_positional(rest, set())
            if sub in TF_STATE_MUTATING:
                return f"`{prog} state {sub}` rewrites state"
        return None

    if prog == "kubectl":
        verb, rest = first_positional(args, KUBECTL_VALUE_FLAGS)
        if verb == "rollout":
            sub, _ = first_positional(rest, KUBECTL_VALUE_FLAGS)
            if sub in KUBECTL_ROLLOUT_MUTATING:
                return f"`kubectl rollout {sub}` changes live workloads"
            return None
        if verb == "delete" and not has_dry_run(args):
            deny = pvc_delete_denial(args, rest)
            if deny:
                return deny
        if verb in KUBECTL_MUTATING and not has_dry_run(args):
            return f"`kubectl {verb}` changes the live cluster"
        if verb == "get" and re.search(r"\bsecrets?\b", " ".join(rest)) and re.search(r"(-o|--output)[ =]?(yaml|json|jsonpath|go-template)", " ".join(args)):
            return "this prints Secret data, which then lands in the conversation"
        return None

    if prog == "helm":
        verb, _ = first_positional(args, HELM_VALUE_FLAGS)
        if verb in HELM_MUTATING and not has_dry_run(args):
            return f"`helm {verb}` changes the live cluster"
        return None

    if prog == "ansible-playbook":
        if not any(a in ANSIBLE_SAFE_FLAGS for a in args):
            return "`ansible-playbook` without --check runs against real hosts"
        return None

    if prog == "make":
        targets = [a for a in args if not a.startswith("-") and "=" not in a]
        hit = [t for t in targets if GLUEKUBE_MAKE_TARGETS.match(t)]
        if hit:
            reason = f"`make {' '.join(hit)}` runs GlueKube playbooks against a live cluster"
            if "sync" in hit:
                reason += " (run /sync-precheck first: a name mismatch removes a healthy node)"
            return reason
        return None

    if prog == "molecule":
        verb, _ = first_positional(args, {"-s", "--scenario-name"})
        if verb in MOLECULE_MUTATING:
            return f"`molecule {verb}` provisions or destroys real VMs"
        return None

    if prog in {"captain-utils", "captain_utils"}:
        pos = positionals(args, CAPTAIN_UTILS_VALUE_FLAGS)
        if tuple(pos[:2]) in CAPTAIN_UTILS_MUTATING:
            what = "deletes aws-node and installs Calico" if pos[:2] == ["aws", "calico"] else "changes the captain"
            return f"`captain-utils {' '.join(pos[:3] if pos[0] == 'aws' else pos[:2])}` {what}"
        return None

    if prog in {"gluekube-ssh", "gluekube_ssh"}:
        pos = positionals(args, GLUEKUBE_SSH_VALUE_FLAGS)
        if pos[:2] == ["action", "run"]:
            return "`gluekube-ssh action run` runs a GlueKube make target on a live cluster"
        if pos[:2] == ["profile", "remove"]:
            return "`gluekube-ssh profile remove` deletes a saved AutoGlue profile"
        if pos and pos[0] in {"ssh", "ansible"}:
            inner = after_double_dash(args)
            if inner:
                reason = check_command(" ".join(inner))
                if reason:
                    return same_kind(reason, f"on the cluster via `gluekube-ssh {pos[0]}`: {reason}")
        if "--yes" in args or "-y" in args:
            return "`gluekube-ssh --yes` pre-approves a change (replacing a file or stopping a process)"
        return None

    if prog == "gh":
        pos = positionals(args, {"-R", "--repo", "-X", "--method", "-H", "--header", "-f", "-F",
                                 "--field", "--raw-field", "--jq", "-q", "--input"})
        if pos[:2] == ["pr", "merge"]:
            return "`gh pr merge` merges into the default branch, which may start a pipeline that applies it"
        if pos[:1] == ["api"] and len(pos) > 1 and re.search(r"/pulls/\d+/merge\b", pos[1]):
            return "merging a PR through `gh api` may start a pipeline that applies it"
        return None

    if prog == "git":
        return git_reason(args)

    if prog in {"curl", "wget", "http", "https", "xh"}:
        joined = " ".join(args)
        posts = re.search(r"(-X|--request)[ =]?POST|--data|-d\b|--json|\bPOST\b|--post", joined)
        if posts and AUTOGLUE_RUN_URL.search(joined):
            return "POSTing an AutoGlue action run executes a GlueKube make target on a live cluster"
        return None

    return None


def check_segment(seg):
    if os.environ.get("GLUEOPS_SECRET_GUARD", "").lower() != "off":
        r = secret_rules.redirect_reason(seg)
        if r:
            return r
    return classify(tokens_of(seg))


def check_command(command):
    reasons = [r for seg in split_segments(command) if (r := check_segment(seg))]
    denies = [r for r in reasons if isinstance(r, Deny)]
    if denies:
        return Deny("; ".join(dict.fromkeys(denies)))
    return "; ".join(dict.fromkeys(reasons)) or None


def tf_apply_reason(prog, args, rest):
    pos = positionals(rest, TF_VALUE_FLAGS)
    chdir = next((a.split("=", 1)[1] for a in args if a.startswith("-chdir=")), None)
    base = os.path.join(CWD or os.getcwd(), chdir) if chdir else (CWD or os.getcwd())
    plan = next((p for p in pos if not os.path.isdir(os.path.join(base, p))), None)
    if plan is None:
        return Deny(f"`{prog} apply` without a saved plan file applies a fresh plan that nobody reviewed. "
                    f"Run `{prog} plan -out=FILE`, review it with /plan-review, then `{prog} apply FILE`")
    return f"`{prog} apply {plan}` applies that saved plan: check it is the one that was reviewed"


def pvc_delete_denial(args, rest):
    pos = positionals(rest, KUBECTL_DELETE_VALUE_FLAGS)
    if not pos:
        return None
    if "/" in pos[0]:  # kubectl delete pvc/a pod/b
        pairs = [p.split("/", 1) for p in pos if "/" in p]
        names = [n for kind, n in pairs if kind.lower() in PVC_RESOURCES]
        if not names:
            return None
    else:
        if not set(pos[0].lower().split(",")) & PVC_RESOURCES:
            return None
        names = pos[1:]
    ns = None
    for i, a in enumerate(args):
        if a in ("-n", "--namespace") and i + 1 < len(args):
            ns = args[i + 1]
        elif a.startswith("--namespace="):
            ns = a.split("=", 1)[1]
        elif a.startswith("-n") and len(a) > 2 and not a.startswith("--"):
            ns = a[2:]
    bulk = [a for a in args if a in ("--all", "-A", "--all-namespaces", "-l", "--selector", "-f", "--filename",
                                     "-k", "--kustomize", "--field-selector")
            or a.startswith(("--selector=", "--filename=", "--field-selector=", "-l="))]
    if bulk:
        return Deny(f"deleting PVCs with `{bulk[0]}` can't be checked against the PVC policy; "
                    "delete platform PVCs one by one by name with -n")
    if not ns:
        return Deny("deleting a PVC without -n: pass the namespace explicitly so the PVC policy can be checked")
    if not names:
        return Deny("deleting PVCs without names can't be checked against the PVC policy")
    blocked = [n for n in names if not pvc_deletable(ns, n)]
    if blocked:
        return Deny(f"PVC {', '.join(blocked)} in namespace {ns} is not a platform prometheus/loki/vault PVC "
                    "(namespace glueops-core*). Treat it as customer data: it is never deleted by the agent")
    return None


def git_run(args):
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=3, cwd=CWD or None)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def git_reason(args):
    sub, rest = first_positional(args, GIT_VALUE_FLAGS)
    if sub != "push":
        return None
    git_dir = []
    for i, a in enumerate(args):
        if a == "-C" and i + 1 < len(args):
            git_dir = ["-C", args[i + 1]]
    pos = positionals(rest, GIT_PUSH_VALUE_FLAGS)
    if any(a in ("-f", "--force", "--mirror") or a.startswith("--force-with-lease") or a.startswith("--force-if")
           for a in rest):
        return "`git push --force` rewrites the remote branch"
    protected = set(PROTECTED_BRANCHES)
    default = git_run([*git_dir, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    if default:
        protected.add(default.split("/", 1)[-1])
    current = git_run([*git_dir, "rev-parse", "--abbrev-ref", "HEAD"])
    refspecs = pos[1:]
    targets = []
    for r in refspecs:
        dst = r.lstrip("+").split(":", 1)[-1]
        dst = dst.removeprefix("refs/heads/")
        targets.append(current if dst == "HEAD" else dst)
    if not refspecs:
        targets = [current]
    hit = sorted({t for t in targets if t in protected})
    if hit:
        return f"`git push` to {', '.join(hit)} lands on the default branch, which may start a pipeline that applies it"
    return None


def kube_context():
    try:
        out = subprocess.run(
            ["kubectl", "config", "current-context"],
            capture_output=True, text=True, timeout=3,
        )
        return out.stdout.strip() or "(none set)"
    except Exception:
        return "(unknown: kubectl not available)"


def main():
    if os.environ.get("GLUEOPS_IAC_GUARD", "").lower() == "off":
        return 0
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command", "")
    global CWD
    CWD = payload.get("cwd") or None
    reason = check_command(command)
    if not reason:
        return 0

    target = [f"directory: {payload.get('cwd', os.getcwd())}"]
    if re.search(r"\b(kubectl|helm|make|ansible-playbook|captain-utils|captain_utils)\b", command):
        target.append(f"kube-context: {kube_context()}")
        if "KUBECONFIG=" in command or "--context" in command or "--kube-context" in command:
            target.append("(the command overrides the context or kubeconfig itself)")

    deny = isinstance(reason, Deny)
    tail = " Denied: if this is really intended, run it yourself with `! <command>`." if deny else ""
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny" if deny else "ask",
            "permissionDecisionReason": f"GlueOps guard: {reason}. Target: {', '.join(target)}.{tail}",
        }
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
