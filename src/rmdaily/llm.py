"""Headless Claude Code (`claude -p`) backend on the claude.ai subscription login.

Every call: explicit model, JSON schema, explicit tool allowlist, no session persistence (so pipeline
runs never appear as "your Claude activity"), permission prompts denied, usage recorded.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

GMAIL_READ = ["mcp__claude_ai_Gmail__search_threads", "mcp__claude_ai_Gmail__get_thread",
              "mcp__claude_ai_Gmail__get_message", "mcp__claude_ai_Gmail__list_labels"]
GMAIL_WRITE_DENY = ["mcp__claude_ai_Gmail__send_message", "mcp__claude_ai_Gmail__reply", "mcp__claude_ai_Gmail__forward",
                    "mcp__claude_ai_Gmail__create_draft", "mcp__claude_ai_Gmail__update_draft",
                    "mcp__claude_ai_Gmail__delete_draft", "mcp__claude_ai_Gmail__trash_message",
                    "mcp__claude_ai_Gmail__trash_thread", "mcp__claude_ai_Gmail__label_message",
                    "mcp__claude_ai_Gmail__label_thread", "mcp__claude_ai_Gmail__mark_message_spam",
                    "mcp__claude_ai_Gmail__mark_thread_spam", "mcp__claude_ai_Gmail__delete_label",
                    "mcp__claude_ai_Gmail__create_label", "mcp__claude_ai_Gmail__update_label",
                    "mcp__claude_ai_Gmail__unlabel_message", "mcp__claude_ai_Gmail__unlabel_thread",
                    "mcp__claude_ai_Gmail__update_message_labels", "mcp__claude_ai_Gmail__untrash_message",
                    "mcp__claude_ai_Gmail__untrash_thread", "mcp__claude_ai_Gmail__apply_sensitive_message_label",
                    "mcp__claude_ai_Gmail__apply_sensitive_thread_label", "mcp__claude_ai_Gmail__unmark_message_spam",
                    "mcp__claude_ai_Gmail__unmark_thread_spam", "mcp__claude_ai_Gmail__download_gmail_attachment"]


class LLMError(RuntimeError):
    pass


class LLMAuthError(LLMError):
    pass


@dataclass
class LLMResult:
    data: dict
    usage: dict = field(default_factory=dict)
    cost_usd_estimate: float | None = None
    model: str = ""
    credential_expires_at: str | None = None
    duration_s: float = 0.0
    mcp_status: dict = field(default_factory=dict)
    permission_denials: list = field(default_factory=list)


def run_claude(prompt: str, schema: dict, *, model: str, claude_bin: str, workdir: Path,
               tools: list[str] | None = None, allowed: list[str] | None = None,
               disallowed: list[str] | None = None, add_dirs: list[Path] | None = None,
               connectors: bool = False, max_turns: int = 8, timeout: int = 600,
               system_append: str | None = None) -> LLMResult:
    workdir.mkdir(parents=True, exist_ok=True)
    cmd = [os.path.expanduser(claude_bin), "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
           "--model", model, "--max-turns", str(max_turns), "--no-session-persistence",
           "--permission-prompts", "none", "--tools", ",".join(tools or [])]
    if allowed:
        cmd += ["--allowedTools", ",".join(allowed)]
    if disallowed:
        cmd += ["--disallowedTools", ",".join(disallowed)]
    for d in add_dirs or []:
        cmd += ["--add-dir", str(d)]
    if not connectors:
        cmd += ["--strict-mcp-config"]  # also removes claude.ai connectors (verified)
    if system_append:
        cmd += ["--append-system-prompt", system_append]
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # never silently bill an API key
    t0 = time.time()
    try:
        p = subprocess.run(cmd, input=prompt, cwd=workdir, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise LLMError(f"claude -p timed out after {timeout}s") from e
    dt = time.time() - t0
    out = p.stdout.strip()
    try:
        res = json.loads(out[out.find("{"):]) if out else {}
    except json.JSONDecodeError:
        res = {}
    text = (res.get("result") or "") + p.stderr
    if p.returncode != 0 or res.get("is_error"):
        low = text.lower()
        if "login" in low and ("expired" in low or "not logged" in low) or "/login" in low:
            raise LLMAuthError("Claude login expired or missing — run `claude` then /login")
        raise LLMError(f"claude -p failed rc={p.returncode} subtype={res.get('subtype')}: {text[-600:]}")
    data = res.get("structured_output")
    if data is None:
        raise LLMError(f"no structured_output (subtype={res.get('subtype')}): {str(res.get('result'))[:400]}")
    return LLMResult(data=data, usage=res.get("usage") or {}, cost_usd_estimate=res.get("total_cost_usd"),
                     model=",".join((res.get("modelUsage") or {}).keys()) or model,
                     credential_expires_at=res.get("credential_expires_at"), duration_s=round(dt, 1),
                     permission_denials=res.get("permission_denials") or [])


def auth_status(claude_bin: str = "~/.local/bin/claude") -> dict:
    try:
        p = subprocess.run([os.path.expanduser(claude_bin), "auth", "status"], capture_output=True, text=True, timeout=30)
        d = json.loads(p.stdout)
        return {"loggedIn": d.get("loggedIn"), "authMethod": d.get("authMethod"), "loginExpiresAt": d.get("loginExpiresAt")}
    except Exception as e:  # noqa: BLE001
        return {"loggedIn": None, "error": str(e)[:200]}
