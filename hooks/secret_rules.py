"""Which files and commands expose secrets, shared by iac_guard.py (Bash) and secret_guard.py
(Read/Grep).

Whatever Claude reads goes into the conversation transcript. These rules make reading a
credential file a deliberate step: the hooks return "ask", never "deny". GlueKube work
legitimately touches `.env` and `platform.json`, and the user may well want to approve that.

Not covered: the content of arbitrary files (a token pasted into notes.txt) and secrets that
reach the transcript some other way. This is a seatbelt, not a security boundary.
"""

import os
import re

HOME = os.path.expanduser("~")

# (pattern on the normalised absolute or relative path, what it holds)
SECRET_PATHS = [
    (r"(^|/)\.ssh/(?!.*\.pub$)(?!known_hosts)(?!config$)(?!authorized_keys$)[^/]+$", "an SSH private key"),
    (r"(^|/)id_(rsa|ecdsa|ed25519|dsa)$", "an SSH private key"),
    (r"\.key$", "a private key"),
    (r"(^|/)\.kube/config$", "a kubeconfig with cluster-admin credentials"),
    (r"(^|/)[^/]*\.kubeconfig$|(^|/)kubeconfig(\.ya?ml)?$", "a kubeconfig"),
    (r"^/etc/kubernetes/(admin|super-admin|kubelet|controller-manager|scheduler)\.conf$", "a kubeconfig with cluster credentials"),
    (r"(^|/)\.config/autoglue-ssh/config\.json$", "gluekube-ssh profiles with AutoGlue API keys"),
    (r"(^|/)\.aws/credentials$", "AWS credentials"),
    (r"(^|/)\.config/gcloud/", "Google Cloud credentials"),
    (r"(^|/)\.azure/", "Azure credentials"),
    (r"(^|/)\.docker/config\.json$", "registry credentials"),
    (r"(^|/)\.config/gh/hosts\.ya?ml$", "a GitHub token"),
    (r"(^|/)\.git-credentials$|(^|/)\.netrc$", "stored passwords/tokens"),
    (r"(^|/)\.vault-token$", "a Vault/OpenBao token"),
    (r"(^|/)\.env$", "environment secrets (.env)"),
    (r"(^|/)\.env\.(?!example$|sample$|template$|dist$)[^/]+$", "environment secrets (.env.*)"),
    (r"(^|/)platform\.json$", "the AutoGlue platform payload (cluster credentials)"),
    (r"(^|/)payload\.json$", "the AutoGlue run payload (cluster credentials)"),
    (r"\.tfstate(\.backup)?$", "OpenTofu state (secrets in clear text)"),
]
_COMPILED = [(re.compile(p), what) for p, what in SECRET_PATHS]

# Commands that print, copy or send a file's content.
READERS = {
    "cat", "tac", "less", "more", "head", "tail", "bat", "batcat", "nl", "grep", "egrep", "fgrep", "rg", "ag",
    "awk", "gawk", "sed", "cut", "sort", "uniq", "jq", "yq", "base64", "xxd", "od", "hexdump", "strings",
    "cp", "scp", "rsync", "tar", "zip", "curl", "diff", "vimdiff", "python", "python3", "openssl",
}

SECRET_ENV_NAME = re.compile(r"\$\{?[A-Za-z0-9_]*(SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|ORG_KEY|CREDENTIAL)[A-Za-z0-9_]*\}?", re.I)


def normalise(path):
    if path.startswith("~/") or path == "~":
        path = HOME + path[1:]
    for var in ("$HOME", "${HOME}"):
        if path.startswith(var):
            path = HOME + path[len(var):]
    return path


def secret_path(path):
    """Return what the file holds if it is a known credential file, else None."""
    if not path:
        return None
    p = normalise(path.strip().strip("'\""))
    for rx, what in _COMPILED:
        if rx.search(p):
            return what
    return None


def bash_reason(prog, args):
    """Reason string if this simple command would print a secret, else None."""
    if prog in READERS:
        for a in args:
            target = a[1:] if a.startswith("@") else a  # curl -d @file
            if a.startswith("-") and "=" in a:
                target = a.split("=", 1)[1]
            what = secret_path(target)
            if what:
                return f"`{prog}` would read {what} ({target}) into the conversation"
    if prog == "gh" and args[:2] == ["auth", "token"]:
        return "`gh auth token` prints your GitHub token"
    if prog == "kubectl" and args[:2] == ["config", "view"] and ("--raw" in args or "--flatten" in args):
        return "`kubectl config view --raw` prints cluster credentials"
    if prog in {"env", "printenv"} and not [a for a in args if not a.startswith("-")]:
        return f"`{prog}` dumps every environment variable, including AutoGlue/Waggle/cloud credentials"
    if prog == "printenv" and any(SECRET_ENV_NAME.search("$" + a) for a in args):
        return "`printenv` of a credential variable prints its value"
    if prog in {"echo", "printf"} and any(SECRET_ENV_NAME.search(a) for a in args):
        return f"`{prog}` of a credential variable prints its value"
    if prog in {"vault", "bao"} and args[:1] in (["read"], ["kv"]) and (args[:1] == ["read"] or args[1:2] == ["get"]):
        return f"`{prog} {' '.join(args[:2])}` prints secret values"
    if prog in {"tofu", "terraform"}:
        verb = next((a for a in args if not a.startswith("-")), None)
        if verb == "output" and any(a in ("-json", "-raw") or a.startswith(("-json=", "-raw=")) for a in args):
            return f"`{prog} output -json/-raw` prints sensitive outputs in clear text"
        if verb == "show" and "-json" in args:
            return f"`{prog} show -json` prints sensitive values from state or the plan in clear text"
        if verb == "state":
            sub = next((a for a in args[args.index("state") + 1:] if not a.startswith("-")), None)
            if sub == "pull":
                return f"`{prog} state pull` prints the whole state, secrets included"
            if sub == "show":
                return f"`{prog} state show` prints resource attributes, which can include secrets the provider does not mark sensitive"
    return None


def redirect_reason(segment):
    """`< .env` style input redirection."""
    for m in re.finditer(r"<\s*([^\s<>|&;]+)", segment):
        what = secret_path(m.group(1))
        if what:
            return f"input redirection would read {what} ({m.group(1)})"
    return None
