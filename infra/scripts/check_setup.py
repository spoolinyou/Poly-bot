#!/usr/bin/env python3
"""TickLock "0 · Check my setup".

Confirms that every secret and setting TickLock needs is present and works,
using read-only calls only. It never prints a secret value: results say
OK / MISSING / INVALID plus a plain-English next step.

Runs in GitHub Actions (button 0) or locally:

    python infra/scripts/check_setup.py               # all checks
    python infra/scripts/check_setup.py --only aws    # one group
    python infra/scripts/check_setup.py --env-file .env

Exit code is 0 when every required check passes (optional items may be
SKIPPED), 1 otherwise.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import smtplib
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

OK, MISSING, INVALID, SKIPPED, WARN = "OK", "MISSING", "INVALID", "SKIPPED", "WARN"
ICONS = {OK: "✅", MISSING: "❌", INVALID: "❌", SKIPPED: "⚪", WARN: "⚠️"}
REPO_DOCS = "README.md#secrets-the-buttons-need"
USER_AGENT = "TickLock-check-setup/1.0"

# Models the AI buttons use (Section 10 of the build prompt).
AI_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5")


@dataclass
class Result:
    group: str
    item: str
    status: str
    detail: str
    fix: str = ""
    required: bool = True


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)

    def add(self, *args, **kwargs) -> None:
        self.results.append(Result(*args, **kwargs))

    @property
    def failed(self) -> list[Result]:
        return [r for r in self.results if r.required and r.status in (MISSING, INVALID)]


# ---------------------------------------------------------------- helpers


def env(name: str) -> str:
    return os.environ.get(name, "").strip()


def saved_as_variable(name: str) -> bool:
    """True when the workflow saw this name on the Variables tab (only a true/false is passed in)."""
    return os.environ.get(f"SAVED_AS_VARIABLE_{name}", "").lower() == "true"


def add_missing(rep: Report, group: str, name: str, why: str, fix: str, required: bool = True) -> None:
    if saved_as_variable(name):
        rep.add(group, name, INVALID,
                "It's saved as a Variable, not a Secret, so it isn't encrypted and the buttons can't use it.",
                f"Settings → Secrets and variables → Actions: delete the variable {name}, then add it again on "
                "the Secrets tab (green 'New repository secret' button).", required=required)
    elif os.environ.get(f"NAME_HINT_{group.split()[0].upper()}", "").lower() == "true":  # e.g. CLOUDFARE_
        rep.add(group, name, MISSING,
                f"Not found under this exact name, but there is a {group} secret with a different name.",
                f"Check the spelling: the name must be exactly {name}. Delete the misspelled one and add it again.",
                required=required)
    else:
        rep.add(group, name, MISSING, why, fix, required=required)


def http_json(method: str, url: str, headers: dict[str, str] | None = None,
              body: dict | None = None, timeout: float = 20.0) -> tuple[int, dict | list | None]:
    """Make an HTTPS request; return (status, parsed JSON or None). Never raises on HTTP errors."""
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"_network_error": type(exc).__name__}
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


def mask_tail(value: str, keep: int = 4) -> str:
    return "…" + value[-keep:] if len(value) > keep else "…"


# ---------------------------------------------------------------- GitHub


def check_github(rep: Report) -> None:
    repo = env("GITHUB_REPOSITORY")
    if repo:
        rep.add("GitHub", "Repository", OK, f"Running in {repo}.")
    else:
        rep.add("GitHub", "Repository", WARN, "Not running inside GitHub Actions; repository checks skipped.",
                required=False)
    token = env("TICKLOCK_GH_TOKEN")
    if not token:
        add_missing(rep, "GitHub", "TICKLOCK_GH_TOKEN",
                "The dashboard's Setup & Ops buttons and 'Fix with Claude' need a GitHub token.",
                "Create a fine-grained token (Actions: read & write, Issues: read & write, Contents: read, "
                "Pull requests: read) for this repo and save it as the secret TICKLOCK_GH_TOKEN.")
        return
    if not repo:
        rep.add("GitHub", "TICKLOCK_GH_TOKEN", WARN, "Token set; can't test it outside GitHub Actions.", required=False)
        return
    hdrs = {"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}
    status, _ = http_json("GET", f"https://api.github.com/repos/{repo}/actions/workflows?per_page=1", hdrs)
    if status == 200:
        status_i, _ = http_json("GET", f"https://api.github.com/repos/{repo}/issues?per_page=1", hdrs)
        if status_i == 200:
            rep.add("GitHub", "TICKLOCK_GH_TOKEN", OK, "Token works: it can read workflows and issues in this repo.")
        else:
            rep.add("GitHub", "TICKLOCK_GH_TOKEN", INVALID, "Token can read workflows but not issues.",
                    "Edit the token and give it Issues: read & write on this repo.")
    elif status in (401, 403, 404):
        rep.add("GitHub", "TICKLOCK_GH_TOKEN", INVALID,
                f"GitHub refused the token (HTTP {status}). It's expired, revoked, or not allowed on this repo.",
                "Create a new fine-grained token for this repo and save it again as TICKLOCK_GH_TOKEN.")
    else:
        rep.add("GitHub", "TICKLOCK_GH_TOKEN", WARN, f"Couldn't reach GitHub to test the token (HTTP {status}).",
                "Run this check again in a minute.", required=False)


# ---------------------------------------------------------------- Cloudflare


def check_cloudflare(rep: Report) -> None:
    token, account = env("CLOUDFLARE_API_TOKEN"), env("CLOUDFLARE_ACCOUNT_ID")
    missing = [n for n, v in (("CLOUDFLARE_API_TOKEN", token), ("CLOUDFLARE_ACCOUNT_ID", account)) if not v]
    for name in missing:
        add_missing(rep, "Cloudflare", name, "Needed to publish the TickLock web app.",
                f"Save it as the GitHub secret {name} (see README: Cloudflare).")
    if missing:
        return
    if not re.fullmatch(r"[0-9a-f]{32}", account):
        rep.add("Cloudflare", "CLOUDFLARE_ACCOUNT_ID", INVALID,
                "That doesn't look like a Cloudflare account ID (it should be 32 letters/digits, 0-9 and a-f).",
                "Copy the Account ID from the Cloudflare dashboard (Workers & Pages → right-hand side).")
        return
    hdrs = {"Authorization": f"Bearer {token}"}
    base = "https://api.cloudflare.com/client/v4"
    st, body = http_json("GET", f"{base}/accounts/{account}/tokens/verify", hdrs)
    kind = "account"
    if st != 200:
        st, body = http_json("GET", f"{base}/user/tokens/verify", hdrs)
        kind = "user"
    active = isinstance(body, dict) and body.get("success") and (body.get("result") or {}).get("status") == "active"
    if not active:
        rep.add("Cloudflare", "CLOUDFLARE_API_TOKEN", INVALID,
                f"Cloudflare didn't accept the token (HTTP {st}). It may be mistyped, expired, or disabled.",
                "Create a new API token (README: Cloudflare token) and save it again.")
        return
    rep.add("Cloudflare", "CLOUDFLARE_API_TOKEN", OK, f"Token is active ({kind} token).")
    if env("CLOUDFLARE_USES_MISSPELLED_NAMES").lower() == "true":
        rep.add("Cloudflare", "Secret names", WARN,
                "Working, but saved as CLOUDFARE_… (missing an L). TickLock accepts that spelling.",
                "Optional tidy-up: add CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID with the same values, "
                "then delete the CLOUDFARE_ ones.", required=False)
    st, body = http_json("GET", f"{base}/accounts/{account}", hdrs)
    if st == 200 and isinstance(body, dict) and body.get("success"):
        rep.add("Cloudflare", "CLOUDFLARE_ACCOUNT_ID", OK, "The token can read this account.")
    else:
        rep.add("Cloudflare", "CLOUDFLARE_ACCOUNT_ID", INVALID,
                f"The token can't read account {mask_tail(account)} (HTTP {st}).",
                "Check the account ID, and that the token includes 'Account Settings: Read' for this account.")
        return
    st, body = http_json("GET", f"{base}/accounts/{account}/workers/subdomain", hdrs)
    if st == 200 and isinstance(body, dict) and body.get("success"):
        sub = (body.get("result") or {}).get("subdomain")
        if sub:
            rep.add("Cloudflare", "Workers access", OK, f"Workers access works. Your free address ends in {sub}.workers.dev.")
        else:
            rep.add("Cloudflare", "Workers access", OK,
                    "Workers access works. No workers.dev name yet; 'Deploy frontend' will register one.")
    elif st == 404 or (isinstance(body, dict) and any(e.get("code") == 10007 for e in body.get("errors") or [])):
        rep.add("Cloudflare", "Workers access", OK,
                "Workers access works. No workers.dev name yet; 'Deploy frontend' will register one.")
    else:
        rep.add("Cloudflare", "Workers access", INVALID,
                f"The token can't read Workers settings (HTTP {st}).",
                "Edit the token: add 'Account → Workers Scripts → Edit'.")


# ---------------------------------------------------------------- AWS

AWS_REQUIRED_ACTIONS = [
    # (action, resource) pairs the deploy really performs; simulated read-only.
    ("cloudformation:CreateStack", "*"),
    ("cloudformation:UpdateStack", "*"),
    ("ec2:RunInstances", "*"),
    ("ec2:CreateSecurityGroup", "*"),
    ("ec2:AllocateAddress", "*"),
    ("ec2:CreateSnapshot", "*"),
    ("ssm:SendCommand", "*"),
    ("ssm:PutParameter", "*"),
    ("cloudfront:CreateDistribution", "*"),
    ("cloudfront:CreateVpcOrigin", "*"),
    ("dlm:CreateLifecyclePolicy", "*"),
    ("iam:CreateRole", "arn:aws:iam::{acct}:role/ticklock-instance-role"),
    ("iam:PassRole", "arn:aws:iam::{acct}:role/ticklock-instance-role"),
    ("iam:CreateInstanceProfile", "arn:aws:iam::{acct}:instance-profile/ticklock-instance-profile"),
]


def aws_cli(args: list[str], region: str) -> tuple[int, dict | None, str]:
    exe = shutil.which("aws")
    if not exe:
        return 127, None, "aws-cli-missing"
    proc = subprocess.run([exe, *args, "--region", region, "--output", "json"],
                          capture_output=True, text=True, timeout=60, env=os.environ.copy())
    out = None
    if proc.stdout.strip():
        try:
            out = json.loads(proc.stdout)
        except ValueError:
            out = None
    # Keep only the AWS error code, never the full message (it can echo identifiers).
    code = ""
    m = re.search(r"\(([A-Za-z]+)\)", proc.stderr or "")
    if m:
        code = m.group(1)
    return proc.returncode, out, code


def check_aws(rep: Report) -> None:
    key_id, secret = env("AWS_ACCESS_KEY_ID"), env("AWS_SECRET_ACCESS_KEY")
    region = env("AWS_REGION") or "us-east-1"
    missing = [n for n, v in (("AWS_ACCESS_KEY_ID", key_id), ("AWS_SECRET_ACCESS_KEY", secret)) if not v]
    for name in missing:
        add_missing(rep, "AWS", name, "Needed to create and manage the TickLock server.",
                f"Save it as the GitHub secret {name} (README: AWS access key).")
    if missing:
        return
    if not re.fullmatch(r"(AKIA|ASIA)[A-Z0-9]{16}", key_id):
        rep.add("AWS", "AWS_ACCESS_KEY_ID", INVALID,
                "That doesn't look like an AWS access key ID (20 characters starting with AKIA).",
                "Copy the Access key ID again from the IAM user's 'Security credentials' tab.")
        return
    if not re.fullmatch(r"[a-z]{2}(-gov)?-[a-z]+-\d", region):
        rep.add("AWS", "AWS_REGION", INVALID, "That doesn't look like an AWS region (example: us-east-1).",
                "Set the repository variable AWS_REGION to a region such as us-east-1.")
        return
    rc, ident, code = aws_cli(["sts", "get-caller-identity"], region)
    if rc == 127:
        rep.add("AWS", "AWS CLI", INVALID, "The AWS command-line tool isn't installed on this machine.",
                "Install AWS CLI v2 (GitHub's runners already have it).")
        return
    if rc != 0 or not ident:
        rep.add("AWS", "AWS keys", INVALID,
                f"AWS rejected the keys ({code or 'unknown error'}). They're mistyped, deleted, or inactive.",
                "Create a new access key for the ticklock-deploy user and save both secrets again.")
        return
    acct, arn = ident.get("Account", ""), ident.get("Arn", "")
    user = arn.rsplit("/", 1)[-1] if arn else "?"
    rep.add("AWS", "AWS keys", OK, f"Keys work: IAM user '{user}' in account {mask_tail(acct)}, region {region}.")
    if ":root" in arn:
        rep.add("AWS", "Key owner", INVALID, "These are root-account keys. TickLock must not use the root account.",
                "Delete the root access key, then create the ticklock-deploy IAM user (README: AWS).")
        return
    for label, args in (
        ("EC2 (servers)", ["ec2", "describe-regions", "--region-names", region]),
        ("Systems Manager", ["ssm", "describe-instance-information", "--max-results", "5"]),
        ("CloudFront", ["cloudfront", "list-distributions", "--max-items", "1"]),
        ("CloudFormation", ["cloudformation", "list-stacks", "--max-items", "1"]),
    ):
        rc, _, code = aws_cli(args, region)
        if rc == 0:
            rep.add("AWS", label, OK, "Read access works.")
        else:
            rep.add("AWS", label, INVALID, f"Read call was refused ({code or 'error'}).",
                    "Attach the TickLockDeploy policy from infra/aws/deploy-user-policy.json to the IAM user.")
    if not arn or ":user/" not in arn:
        rep.add("AWS", "Deploy permissions", WARN, "Not an IAM user; can't simulate deploy permissions.",
                required=False)
        return
    # One simulation per resource: IAM rejects a call that mixes "*" with specific ARNs (InvalidInput).
    by_resource: dict[str, list[str]] = {}
    for action, res in AWS_REQUIRED_ACTIONS:
        by_resource.setdefault(res.format(acct=acct), []).append(action)
    denied_set: set[str] = set()
    for res, actions_for_res in by_resource.items():
        args = ["iam", "simulate-principal-policy", "--policy-source-arn", arn, "--action-names", *actions_for_res]
        if res != "*":
            args += ["--resource-arns", res]
        rc, sim, code = aws_cli(args, region)
        if rc != 0 or not sim:
            rep.add("AWS", "Deploy permissions", WARN,
                    f"Couldn't simulate deploy permissions ({code or 'error'}); 'Set up server' will test them "
                    "for real.", "Make sure the TickLockDeploy policy is attached (it allows this check).",
                    required=False)
            return
        denied_set |= {r["EvalActionName"] for r in sim.get("EvaluationResults", [])
                       if r.get("EvalDecision") != "allowed"}
    actions = [a for a, _ in AWS_REQUIRED_ACTIONS]
    denied = sorted(denied_set)
    if denied:
        rep.add("AWS", "Deploy permissions", INVALID,
                "The IAM user is missing permissions the deploy needs: " + ", ".join(denied) + ".",
                "Replace the user's policy with infra/aws/deploy-user-policy.json (README: AWS step 4).")
    else:
        rep.add("AWS", "Deploy permissions", OK,
                f"All {len(actions)} deploy permissions are allowed (checked by simulation; nothing was created).")


# ---------------------------------------------------------------- Polymarket US


def polymarket_headers(key_id: str, secret_b64: str, method: str, path: str) -> dict[str, str]:
    from cryptography.hazmat.primitives.asymmetric import ed25519  # hash-pinned dependency

    raw = base64.b64decode(secret_b64)
    private_key = ed25519.Ed25519PrivateKey.from_private_bytes(raw[:32])
    ts = str(int(time.time() * 1000))
    signature = base64.b64encode(private_key.sign(f"{ts}{method}{path}".encode())).decode()
    return {"X-PM-Access-Key": key_id, "X-PM-Timestamp": ts, "X-PM-Signature": signature}


def check_polymarket(rep: Report) -> None:
    key_id, secret = env("POLYMARKET_KEY_ID"), env("POLYMARKET_SECRET_KEY")
    missing = [n for n, v in (("POLYMARKET_KEY_ID", key_id), ("POLYMARKET_SECRET_KEY", secret)) if not v]
    for name in missing:
        add_missing(rep, "Polymarket US", name, "Needed to read your balance and, later, trade.",
                f"Create an API key at polymarket.us/developer and save it as {name}.")
    if missing:
        return
    try:
        raw = base64.b64decode(secret, validate=True)
        if len(raw) < 32:
            raise ValueError
    except ValueError:
        rep.add("Polymarket US", "POLYMARKET_SECRET_KEY", INVALID,
                "The secret key isn't in the expected format (base64 text from the developer portal).",
                "Copy the Secret Key exactly as shown when you created the API key, or create a new key.")
        return
    path = "/v1/account/balances"
    try:
        hdrs = polymarket_headers(key_id, secret, "GET", path)
    except ImportError:
        rep.add("Polymarket US", "Signing library", INVALID, "The 'cryptography' package isn't installed.",
                "Run: pip install --require-hashes -r infra/scripts/requirements-check.txt")
        return
    st, body = http_json("GET", f"https://api.polymarket.us{path}", hdrs)
    if st == 200 and isinstance(body, dict):
        balances = body.get("balances") or []
        usd = next((b for b in balances if (b.get("currency") or "").upper() == "USD"), None)
        funded = bool(usd and float(usd.get("buyingPower") or 0) > 0)
        rep.add("Polymarket US", "API key", OK,
                "Read-only balance call worked. " + ("Buying power is above $0." if funded else
                                                     "Buying power is $0 — fund the account before going live."))
    elif st in (401, 403):
        rep.add("Polymarket US", "API key", INVALID,
                f"Polymarket US refused the key (HTTP {st}). It may be revoked, mistyped, or your clock is off.",
                "Create a new key at polymarket.us/developer (sign in the same way as in the app) and save both "
                "secrets again.")
    elif st == 0:
        rep.add("Polymarket US", "API key", WARN, "Couldn't reach api.polymarket.us from this machine.",
                "Run the check again; if it keeps failing, check status.polymarketexchange.com.", required=False)
    else:
        rep.add("Polymarket US", "API key", INVALID, f"Unexpected answer from Polymarket US (HTTP {st}).",
                "Run the check again in a minute; if it repeats, use 'Ask Claude'.")


# ---------------------------------------------------------------- Anthropic


def check_anthropic(rep: Report) -> None:
    key = env("ANTHROPIC_API_KEY")
    if not key:
        add_missing(rep, "Anthropic", "ANTHROPIC_API_KEY", "Needed for the 'Analyze / Fix with Claude' buttons.",
                "Create a key at console.anthropic.com and save it as ANTHROPIC_API_KEY.")
        return
    hdrs = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    st, body = http_json("GET", "https://api.anthropic.com/v1/models?limit=100", hdrs)
    if st != 200 or not isinstance(body, dict):
        rep.add("Anthropic", "ANTHROPIC_API_KEY", INVALID,
                f"Anthropic refused the key (HTTP {st}).", "Create a new key in the Anthropic Console and save it again.")
        return
    ids = {m.get("id") for m in body.get("data") or []}
    missing_models = [m for m in AI_MODELS if m not in ids]
    st, msg = http_json("POST", "https://api.anthropic.com/v1/messages", hdrs,
                        {"model": AI_MODELS[0], "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]})
    if st == 200:
        rep.add("Anthropic", "ANTHROPIC_API_KEY", OK, "Key works: one tiny test message succeeded.")
    elif st in (400, 402) and isinstance(msg, dict) and "credit" in json.dumps(msg).lower():
        rep.add("Anthropic", "ANTHROPIC_API_KEY", INVALID, "Key is valid but the account has no credit.",
                "Add credit in the Anthropic Console → Billing, then run this check again.")
        return
    else:
        rep.add("Anthropic", "ANTHROPIC_API_KEY", INVALID, f"Key is valid but a test message failed (HTTP {st}).",
                "Check Anthropic Console → Billing and rate limits, then run again.")
        return
    if missing_models:
        rep.add("Anthropic", "Models", WARN, "These models aren't available to your key: " + ", ".join(missing_models)
                + ". The AI buttons will fall back to the newest available model.", required=False)
    else:
        rep.add("Anthropic", "Models", OK, "Both AI-button models are available: " + ", ".join(AI_MODELS) + ".")


# ---------------------------------------------------------------- SMTP (optional)


def check_smtp(rep: Report) -> None:
    host, user, pwd = env("SMTP_HOST"), env("SMTP_USERNAME"), env("SMTP_PASSWORD")
    if not host:
        rep.add("Email (SMTP)", "SMTP settings", SKIPPED,
                "Not set up (optional). Sign-ups use invite links; no emails are sent.", required=False)
        return
    port = int(env("SMTP_PORT") or "587")
    try:
        ctx = ssl.create_default_context()
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.ehlo()
            server.starttls(context=ctx)
            server.ehlo()
        with server:
            if user:
                server.login(user, pwd)
        rep.add("Email (SMTP)", "SMTP settings", OK, f"Logged in to {host}:{port} (no email was sent).",
                required=False)
    except smtplib.SMTPAuthenticationError:
        rep.add("Email (SMTP)", "SMTP settings", INVALID, f"{host} rejected the username or password.",
                "Check SMTP_USERNAME and SMTP_PASSWORD with your email provider.", required=False)
    except (OSError, smtplib.SMTPException) as exc:
        rep.add("Email (SMTP)", "SMTP settings", INVALID, f"Couldn't connect to {host}:{port} ({type(exc).__name__}).",
                "Check SMTP_HOST and SMTP_PORT (usually 587).", required=False)


# ---------------------------------------------------------------- Stripe (optional)


def check_stripe(rep: Report) -> None:
    key = env("STRIPE_SECRET_KEY")
    if not key:
        rep.add("Stripe", "STRIPE_SECRET_KEY", SKIPPED,
                "Not set up (optional). Paid plans stay off until you add Stripe keys.", required=False)
        return
    mode = "test" if "_test_" in key else "live" if "_live_" in key else "unknown"
    auth = base64.b64encode(f"{key}:".encode()).decode()
    st, _ = http_json("GET", "https://api.stripe.com/v1/balance", {"Authorization": f"Basic {auth}"})
    if st == 200:
        rep.add("Stripe", "STRIPE_SECRET_KEY", OK, f"Key works ({mode} mode).", required=False)
    else:
        rep.add("Stripe", "STRIPE_SECRET_KEY", INVALID, f"Stripe refused the key (HTTP {st}).",
                "Copy the secret key again from Stripe → Developers → API keys.", required=False)
    pub = env("STRIPE_PUBLISHABLE_KEY")
    if not pub:
        rep.add("Stripe", "STRIPE_PUBLISHABLE_KEY", MISSING, "Needed for the checkout page.",
                "Save Stripe's publishable key (pk_...) as STRIPE_PUBLISHABLE_KEY.", required=False)
    elif not pub.startswith("pk_"):
        rep.add("Stripe", "STRIPE_PUBLISHABLE_KEY", INVALID, "Publishable keys start with pk_.",
                "Copy the publishable key again.", required=False)
    else:
        rep.add("Stripe", "STRIPE_PUBLISHABLE_KEY", OK, "Looks right.", required=False)


# ---------------------------------------------------------------- Owner


def check_owner(rep: Report) -> None:
    email = env("OWNER_EMAIL")
    if not email:
        rep.add("Owner", "OWNER_EMAIL", MISSING, "Your owner account is created for this email on first deploy.",
                "Set the repository variable OWNER_EMAIL (Settings → Secrets and variables → Actions → Variables).")
    elif re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", email):
        rep.add("Owner", "OWNER_EMAIL", OK, "Owner email is set.")
    else:
        rep.add("Owner", "OWNER_EMAIL", INVALID, "That doesn't look like an email address.",
                "Fix the repository variable OWNER_EMAIL.")


CHECKS = {
    "github": check_github,
    "cloudflare": check_cloudflare,
    "aws": check_aws,
    "polymarket": check_polymarket,
    "anthropic": check_anthropic,
    "smtp": check_smtp,
    "stripe": check_stripe,
    "owner": check_owner,
}


def load_env_file(path: str) -> None:
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, value = line.partition("=")
            os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


def render(rep: Report) -> str:
    lines = ["## TickLock — Check my setup", "",
             "| | Group | Item | Result | What to do |", "|---|---|---|---|---|"]
    for r in rep.results:
        fix = r.fix if r.status in (MISSING, INVALID, WARN) else ""
        lines.append(f"| {ICONS[r.status]} | {r.group} | {r.item} | {r.detail} | {fix} |")
    lines.append("")
    if rep.failed:
        lines.append(f"**{len(rep.failed)} required item(s) need attention.** Fix them, then click "
                     "'Run workflow' on this button again. Stuck? Use 'Ask Claude' on the dashboard's Setup & Ops page.")
    else:
        lines.append("**Everything required is set and working.** Next: run '1 · Set up server'.")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="all", help="all or a comma list of: " + ", ".join(CHECKS))
    parser.add_argument("--env-file", help="load settings from a .env file (local use)")
    parser.add_argument("--json", help="also write results to this JSON file")
    args = parser.parse_args()
    if args.env_file:
        load_env_file(args.env_file)
    wanted = list(CHECKS) if args.only in ("", "all") else [x.strip() for x in args.only.split(",")]
    unknown = [w for w in wanted if w not in CHECKS]
    if unknown:
        parser.error("unknown check(s): " + ", ".join(unknown))
    rep = Report()
    for name in wanted:
        try:
            CHECKS[name](rep)
        except Exception as exc:  # a broken check must never print secrets or stop the others
            rep.add(name, "check", INVALID, f"The check itself crashed ({type(exc).__name__}).",
                    "Use 'Ask Claude' on this run; the log has no secret values.")
    text = render(rep)
    print(text)
    summary = env("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump([r.__dict__ for r in rep.results], fh, indent=2)
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
