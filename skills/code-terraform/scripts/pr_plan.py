#!/usr/bin/env python3
"""Build the "Plan" section of a PR description from a saved OpenTofu/Terraform plan.

  pr_plan.py PLANFILE [--title TEXT] [--out body.md]

Writes markdown: the plan-review summary (counts, STOP and Review items) and the plan text
(`tofu show -no-color`) in a collapsed block. Run it from the directory the plan was made in.

The plan text is redacted before it is written, because a PR is read by more people than the
plan was. OpenTofu already prints "(sensitive value)" for sensitive attributes; on top of that
this replaces the values of secret-looking keys, PEM blocks, heredocs of cloud-init / user data /
file content, and token-shaped strings. It is best effort: read the result before posting it.

Exit codes: like plan_review.py (0 no deletes/replaces, 1 review items, 2 STOP items or error).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan_review  # noqa: E402

GITHUB_BODY_LIMIT = 65536
PLAN_TEXT_BUDGET = 55000  # leaves room for the summary and the rest of the description

SECRET_KEY = re.compile(
    r"(password|passwd|secret|token|api_?key|private_?key|access_?key|credential|auth(?!or)|"
    r"kubeconfig|client_key|client_certificate|certificate_key|ssh_key|cert_pem|key_pem|"
    r"org_secret|bearer|session)", re.I)
HEREDOC_KEY = re.compile(r"(user_data|cloud_init|cloud_config|content|kubeconfig|script|payload|"
                         r"cert|key|secret|token|template)", re.I)
ATTR = re.compile(r'^(\s*[-+~]?\s*)("?[\w.\-/]+"?)(\s*=\s*)(.*)$')
HEREDOC_START = re.compile(r"<<-?(\w+)\s*$")
TOKEN_SHAPES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bwgl_[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),  # JWT
    re.compile(r"\b[A-Za-z0-9+/]{60,}={0,2}"),  # long base64
]
SAFE_VALUES = re.compile(r'^("?\(sensitive value\)"?|\(known after apply\)|null|true|false|-?\d+|\[\]|\{\}|"")(\s*->.*)?$')


def redact(text: str) -> tuple[str, int]:
    out, n, skip_until = [], 0, None
    for line in text.splitlines():
        if skip_until:
            if line.strip() == skip_until:
                out.append(line)
                skip_until = None
            continue
        m = ATTR.match(line)
        if m:
            key, value = m.group(2).strip('"'), m.group(4)
            h = HEREDOC_START.search(value)
            if h and (HEREDOC_KEY.search(key) or SECRET_KEY.search(key)):
                out.append(f"{m.group(1)}{m.group(2)}{m.group(3)}(redacted multi-line value)")
                skip_until, n = h.group(1), n + 1
                continue
            if SECRET_KEY.search(key) and not SAFE_VALUES.match(value.strip()) and not value.strip().endswith(("{", "[", "(")):
                out.append(f"{m.group(1)}{m.group(2)}{m.group(3)}(redacted)")
                n += 1
                continue
        if any(p.search(line) for p in TOKEN_SHAPES):
            indent = re.match(r"\s*", line).group(0)
            out.append(f"{indent}(redacted line)")
            n += 1
            continue
        out.append(line)
    return "\n".join(out), n


def plan_text(path: str) -> str:
    tool = shutil.which("tofu") or shutil.which("terraform")
    if not tool:
        plan_review.fail("neither tofu nor terraform is installed")
    r = subprocess.run([tool, "show", "-no-color", path], capture_output=True, text=True)
    if r.returncode != 0:
        plan_review.fail(f"{tool} show failed (run it from the directory the plan was made in):\n{r.stderr.strip()}")
    return r.stdout


def summary_md(r: dict) -> str:
    c = r["counts"]
    order = ["create", "update", "replace", "delete", "forget"]
    lines = [f"**Plan review:** {', '.join(f'{c[k]} {k}' for k in order if k in c) or 'no changes'}"]
    if r["errored"]:
        lines.append("\n:x: **The plan errored. It is incomplete.**")
    for sev, title in (("stop", ":stop_sign: **STOP**: needs an explicit decision"), ("review", ":warning: **Review**")):
        items = [f for f in r["findings"] if f["severity"] == sev]
        if items:
            lines.append(f"\n{title}\n")
            lines += [f"- `{f['address']}` [{f['action']}]: {f['message']}" for f in items]
    if r["drift"]:
        lines.append(f"\n**Drift** (changed outside OpenTofu): {', '.join(f'`{d}`' for d in r['drift'])}")
    return "\n".join(lines)


def build(plan_json: dict, text: str, title: str) -> tuple[str, int, bool]:
    r = plan_review.analyse(plan_json)
    body, n = redact(text)
    body = body.replace("```", "'''")
    truncated = len(body) > PLAN_TEXT_BUDGET
    if truncated:
        body = body[:PLAN_TEXT_BUDGET].rsplit("\n", 1)[0] + "\n\n... (truncated: run `tofu plan` for the rest)"
    md = (f"## {title}\n\n{summary_md(r)}\n\n<details><summary>tofu plan output"
          f"{' (redacted: ' + str(n) + ' values)' if n else ''}</summary>\n\n```\n{body}\n```\n\n</details>\n")
    assert len(md) < GITHUB_BODY_LIMIT
    code = 2 if r["errored"] or any(f["severity"] == "stop" for f in r["findings"]) else 1 if r["findings"] else 0
    return md, code, truncated


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("plan", help="binary plan file from `tofu plan -out`")
    p.add_argument("--title", default="Plan")
    p.add_argument("--out", help="write the markdown here (default: stdout)")
    a = p.parse_args(argv)
    md, code, truncated = build(plan_review.load_plan(a.plan), plan_text(a.plan), a.title)
    if a.out:
        with open(a.out, "w") as f:
            f.write(md)
        print(f"wrote {a.out} ({len(md)} chars{', plan text truncated' if truncated else ''})", file=sys.stderr)
    else:
        sys.stdout.write(md)
    return code


if __name__ == "__main__":
    sys.exit(main())
