"""Tool execution approval manager supporting conversation, project, and global scopes.

Supports:
- Tool-name approvals (conversation / project / global)
- Shell command prefix whitelist rules (project / global)
- File path prefix whitelist rules (project / global)
- Automatic approval of common read-only shell commands (e.g. ls, env, ps)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shlex
from typing import Any

from agent2.app.config import CONFIG_DIR

GLOBAL_APPROVALS_FILE = CONFIG_DIR / "approvals.json"

SHELL_TOOLS: frozenset[str] = frozenset({"shell_exec"})

# Strictly read-only inspection commands safe to auto-approve when no
# redirection, command substitution, or control chaining is present.
READONLY_SHELL_COMMANDS: frozenset[str] = frozenset(
    {
        "ls",
        "env",
        "ps",
        "printenv",
        "pwd",
        "whoami",
        "id",
        "date",
        "uname",
        "hostname",
        "uptime",
        "which",
        "whereis",
        "cat",
        "head",
        "tail",
        "wc",
        "stat",
        "file",
        "df",
        "du",
        "free",
        "echo",
        "printf",
        "grep",
        "rg",
        "sort",
        "uniq",
        "cut",
        "tr",
        "basename",
        "dirname",
        "realpath",
        "tree",
    }
)

_UNSAFE_CONTROL_TOKENS: frozenset[str] = frozenset(
    {";", "&", "&&", "||", ">", ">>", "<", "<<", "<>", ">&", "<&", "|&"}
)


@dataclass
class ApprovalRules:
    """Persisted approval rules stored in an approvals.json file."""

    approved_tools: set[str] = field(default_factory=set)
    shell_prefixes: list[str] = field(default_factory=list)
    path_prefixes: list[str] = field(default_factory=list)


def get_global_approvals_path() -> Path:
    """Return the global approvals file path (~/.config/agent2/approvals.json)."""
    return GLOBAL_APPROVALS_FILE


def find_project_root(start: Path | None = None) -> Path:
    """Find closest project root directory containing .git or .agent2, falling back to cwd."""
    cur = (start or Path.cwd()).resolve()
    for parent in [cur, *cur.parents]:
        if (parent / ".agent2").exists() or (parent / ".git").exists() or (parent / "pyproject.toml").exists():
            return parent
    return cur


def get_project_approvals_path(start: Path | None = None) -> Path:
    """Return the project approvals file path (<project_root>/.agent2/approvals.json)."""
    root = find_project_root(start)
    return root / ".agent2" / "approvals.json"


def _normalize_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in values:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
    return result


def load_approval_rules(path: Path) -> ApprovalRules:
    """Read full approval rules (tools, shell prefixes, path prefixes) from JSON."""
    if not path.exists():
        return ApprovalRules()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return ApprovalRules(
                approved_tools=set(_normalize_list(data.get("approved_tools", []))),
                shell_prefixes=_normalize_list(data.get("shell_prefixes", [])),
                path_prefixes=_normalize_list(data.get("path_prefixes", [])),
            )
        if isinstance(data, list):
            return ApprovalRules(approved_tools=set(_normalize_list(data)))
    except Exception:
        pass
    return ApprovalRules()


def save_approval_rules(path: Path, rules: ApprovalRules) -> None:
    """Write full approval rules to the specified JSON file."""
    payload: dict[str, Any] = {
        "approved_tools": sorted(rules.approved_tools),
    }
    shell_prefixes = _normalize_list(rules.shell_prefixes)
    path_prefixes = _normalize_list(rules.path_prefixes)
    if shell_prefixes:
        payload["shell_prefixes"] = shell_prefixes
    if path_prefixes:
        payload["path_prefixes"] = path_prefixes
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def load_approved_tools(path: Path) -> set[str]:
    """Read set of approved tool names from a JSON file."""
    return load_approval_rules(path).approved_tools


def save_approved_tool(path: Path, tool_name: str) -> None:
    """Add tool_name to the approved_tools list in the specified JSON file."""
    rules = load_approval_rules(path)
    if tool_name in rules.approved_tools:
        return
    rules.approved_tools.add(tool_name)
    save_approval_rules(path, rules)


def add_approval_rule(path: Path, kind: str, value: str) -> bool:
    """Add a rule to approvals.json. kind: 'tool' | 'shell_prefix' | 'path_prefix'."""
    cleaned = value.strip()
    if not cleaned:
        return False
    rules = load_approval_rules(path)
    if kind == "tool":
        if cleaned in rules.approved_tools:
            return False
        rules.approved_tools.add(cleaned)
    elif kind == "shell_prefix":
        if cleaned in rules.shell_prefixes:
            return False
        rules.shell_prefixes.append(cleaned)
    elif kind == "path_prefix":
        if cleaned in rules.path_prefixes:
            return False
        rules.path_prefixes.append(cleaned)
    else:
        raise ValueError(f"Unknown approval rule kind: {kind}")
    save_approval_rules(path, rules)
    return True


def remove_approval_rule(path: Path, kind: str, value: str) -> bool:
    """Remove a rule from approvals.json. Returns True if removed."""
    cleaned = value.strip()
    rules = load_approval_rules(path)
    removed = False
    if kind == "tool":
        if cleaned in rules.approved_tools:
            rules.approved_tools.remove(cleaned)
            removed = True
    elif kind == "shell_prefix":
        if cleaned in rules.shell_prefixes:
            rules.shell_prefixes.remove(cleaned)
            removed = True
    elif kind == "path_prefix":
        if cleaned in rules.path_prefixes:
            rules.path_prefixes.remove(cleaned)
            removed = True
    else:
        raise ValueError(f"Unknown approval rule kind: {kind}")
    if removed:
        save_approval_rules(path, rules)
    return removed


def _tokenize_shell(command: str) -> list[str] | None:
    """Tokenize a shell command while keeping shell punctuation tokens separate."""
    if not command or not command.strip():
        return None
    if any(ch in command for ch in ("\n", "\r", "`")) or "$(" in command:
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return None


def _has_unsafe_shell_operators(tokens: list[str], *, allow_pipe: bool = False) -> bool:
    for tok in tokens:
        if tok == "|":
            if not allow_pipe:
                return True
            continue
        if tok in _UNSAFE_CONTROL_TOKENS or tok.startswith(">") or tok.startswith("<"):
            return True
    return False


def is_readonly_shell_command(command: str) -> bool:
    """Return True if command is a safe read-only command (or pipeline of read-only commands)."""
    tokens = _tokenize_shell(command)
    if not tokens or _has_unsafe_shell_operators(tokens, allow_pipe=True):
        return False

    # Split into pipeline segments and verify every segment starts with a read-only command
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok == "|":
            segments.append([])
        else:
            segments[-1].append(tok)

    for seg in segments:
        if not seg:
            return False
        cmd_name = os.path.basename(seg[0])
        if cmd_name not in READONLY_SHELL_COMMANDS:
            return False
    return True


def matches_shell_prefix(command: str, prefixes: list[str]) -> bool:
    """Return True if command matches any whitelisted shell prefix without unsafe chaining."""
    cmd = command.strip()
    if not cmd or not prefixes:
        return False
    tokens = _tokenize_shell(cmd)
    if not tokens or _has_unsafe_shell_operators(tokens, allow_pipe=False):
        return False

    for raw_prefix in prefixes:
        prefix = raw_prefix.strip()
        if not prefix:
            continue
        if cmd == prefix or cmd.startswith(prefix + " ") or (prefix.endswith("/") and cmd.startswith(prefix)):
            return True
    return False


def matches_path_prefix(
    raw_path: str,
    prefixes: list[str],
    *,
    base_dir: Path,
    cwd: Path | None = None,
) -> bool:
    """Return True if target path is within any whitelisted path prefix."""
    if not raw_path or not prefixes:
        return False
    cur_dir = (cwd or Path.cwd()).resolve()
    target = Path(raw_path).expanduser()
    if not target.is_absolute():
        target = cur_dir / target
    try:
        target_resolved = target.resolve()
    except OSError:
        return False

    for raw_prefix in prefixes:
        prefix = raw_prefix.strip()
        if not prefix:
            continue
        p = Path(prefix).expanduser()
        if not p.is_absolute():
            p = base_dir / p
        try:
            prefix_resolved = p.resolve()
        except OSError:
            continue
        if target_resolved == prefix_resolved or target_resolved.is_relative_to(prefix_resolved):
            return True
    return False


def is_tool_approved(
    tool_name: str,
    conversation_approved: set[str] | None = None,
    cwd: Path | None = None,
    arguments: dict[str, Any] | None = None,
) -> bool:
    """Check if tool call is approved via conversation, project, global rules, or read-only whitelist."""
    if conversation_approved and tool_name in conversation_approved:
        return True

    proj_path = get_project_approvals_path(cwd)
    proj_rules = load_approval_rules(proj_path)
    if tool_name in proj_rules.approved_tools:
        return True

    glob_path = get_global_approvals_path()
    glob_rules = load_approval_rules(glob_path)
    if tool_name in glob_rules.approved_tools:
        return True

    if arguments:
        # Shell command rules: built-in read-only commands + shell prefix whitelist
        if tool_name in SHELL_TOOLS or "command" in arguments:
            command = arguments.get("command")
            if isinstance(command, str):
                if is_readonly_shell_command(command):
                    return True
                if matches_shell_prefix(command, proj_rules.shell_prefixes):
                    return True
                if matches_shell_prefix(command, glob_rules.shell_prefixes):
                    return True

        # Path whitelist rules (e.g., file_write / write_file or any tool with path/file_path)
        raw_path = arguments.get("path") or arguments.get("file_path")
        if isinstance(raw_path, str) and raw_path.strip():
            proj_root = find_project_root(cwd)
            if matches_path_prefix(raw_path, proj_rules.path_prefixes, base_dir=proj_root, cwd=cwd):
                return True
            if matches_path_prefix(raw_path, glob_rules.path_prefixes, base_dir=(cwd or Path.cwd()).resolve(), cwd=cwd):
                return True

    return False


def record_approval(
    tool_name: str,
    scope: str,
    conversation_approved: set[str],
    cwd: Path | None = None,
) -> None:
    """Persist tool approval according to scope.

    Scopes:
    - 'once' / 'approve_once' / 'approve': single execution approval, not persisted.
    - 'conversation' / 'approve_conversation': approved for this conversation session.
    - 'project' / 'approve_project': approved for the project in .agent2/approvals.json.
    - 'always' / 'approve_always': approved globally in ~/.config/agent2/approvals.json.
    """
    scope_clean = scope.lower().strip()
    if scope_clean in ("conversation", "approve_conversation"):
        conversation_approved.add(tool_name)
    elif scope_clean in ("project", "approve_project"):
        conversation_approved.add(tool_name)
        save_approved_tool(get_project_approvals_path(cwd), tool_name)
    elif scope_clean in ("always", "approve_always"):
        conversation_approved.add(tool_name)
        save_approved_tool(get_global_approvals_path(), tool_name)
