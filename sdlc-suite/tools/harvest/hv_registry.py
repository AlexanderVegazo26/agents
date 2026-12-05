"""Every declaration the harvest pipeline makes about the transcript format.

This is the one place for each of them: the record types and content-block types
that are normalised, the ones that are deliberately skipped, the supported
`version` range, the path shapes that are transcripts, the path shapes that are
known not to be, and the rewrite prefixes that are unwrapped. A record or block
whose type is in neither list is NEVER skipped silently: ingest fails the file
loudly (KH-IN-09, KH-IN-10).

Bump rule for SUPPORTED_VERSIONS (mechanical, no judgment):

* Run a census that prints only types, versions and counts.
* A version above the upper bound: raise the bound to the highest version
  observed, but only if every record type and block type in it is already
  declared here.
* A record type absent from the lists may be added to SKIP_RECORD_TYPES only if
  none of its records carries a `message` key. Otherwise stop and escalate.
* An unknown content-block type always means stop and escalate.

Stdlib only. No logic beyond `version_supported` and `classify_path`.
"""

import fnmatch
import re

# Record types that carry conversation content. Everything else is skipped, and
# a type in neither tuple fails the file.
EVENT_RECORD_TYPES = ("user", "assistant")
SKIP_RECORD_TYPES = (
    "attachment", "system", "api-request-blob", "api-request", "api-request-shape",
    "atis-latch", "mode", "last-prompt", "ai-title", "custom-title",
    "queue-operation", "permission-mode", "session-owner", "file-history-delta",
    "file-history-snapshot", "agent-name", "tools-used", "pr-link", "cost-state",
    "frame-link", "artifact-autoreact-ledger", "artifact-comment-monitor",
    "fork-context-ref",
)

# Content blocks. The mapped value is the event kind the block becomes.
ASSISTANT_BLOCKS = {"text": "assistant_text", "tool_use": "tool_call"}
ASSISTANT_BLOCKS_SKIP = ("thinking", "redacted_thinking", "server_tool_use",
                         "advisor_tool_result")
USER_BLOCKS = {"text": "user", "tool_result": "tool_result"}
USER_BLOCKS_SKIP = ("image",)
TOOL_RESULT_INNER = ("text",)
TOOL_RESULT_INNER_SKIP = ("image", "tool_reference")

# Inclusive closed range, compared as int tuples.
SUPPORTED_VERSIONS = ("2.1.295", "2.1.333")

REQUIRED_FIELDS = {
    "user": ("uuid", "sessionId", "timestamp", "isSidechain", "version", "message"),
    "assistant": ("uuid", "sessionId", "timestamp", "isSidechain", "version", "message"),
}

# `*` is one non-empty path component; `<uuid>` is the UUID shape;
# `agent-*.jsonl` matches with fnmatch. Parts are relative to `<profile>/projects/`.
NONTRANSCRIPT_RULES = (
    ("workflow-journal", ("*", "*", "subagents", "workflows", "*", "journal.jsonl")),
)
TRANSCRIPT_SHAPES = (
    ("*", "<uuid>.jsonl"),
    ("*", "<uuid>", "subagents", "agent-*.jsonl"),
    ("*", "<uuid>", "subagents", "workflows", "*", "agent-*.jsonl"),
)

# Prefixes a hook may put in front of a command. They are unwrapped (KH-IN-17).
REWRITE_PREFIXES = ("rtk",)
INTERPRETERS = ("python", "python3", "py", "node", "bash", "sh", "pwsh",
                "powershell", "deno", "bun", "ruby", "perl")
# Programs whose first positional argument is a subcommand word (`git status`).
# Only for these is that word kept; for any other program it is masked, because
# a bare first argument can be a secret (`echo hunter2pw`).
SUBCOMMAND_PROGRAMS = ("git", "gh", "npm", "npx", "pnpm", "yarn", "pip", "pip3", "uv",
                       "cargo", "go", "docker", "kubectl", "az", "dotnet", "brew",
                       "winget", "claude", "codex", "pi", "rtk", "make", "poetry",
                       "conda", "choco", "scoop", "gcloud", "aws", "terraform")
# Programs whose first argument is a VALUE (text, a host, a password, a path),
# never a subcommand: their first word is always masked.
VALUE_FIRST_PROGRAMS = ("echo", "printf", "write-output", "write-host", "set", "export",
                        "read", "sshpass", "mysql", "psql", "mongo", "redis-cli", "ssh",
                        "scp", "curl", "wget", "cd", "cat", "ls", "rm", "mkdir", "touch",
                        "grep", "rg", "head", "tail", "type", "more", "less")
# Single-dash options longer than one letter that are option NAMES, not a short
# flag with an attached value. Compared case-insensitively. Any other
# single-dash token longer than three letters is treated as `-X<value>` and its
# value masked (`-pSecret`).
SINGLE_DASH_LONG_OPTS = ("-name", "-iname", "-type", "-exec", "-execdir", "-print",
                         "-print0", "-delete", "-maxdepth", "-mindepth", "-newer",
                         "-mtime", "-size", "-path", "-noprofile", "-noninteractive",
                         "-command", "-executionpolicy", "-file", "-filter",
                         "-recurse", "-force", "-encoding", "-version", "-help",
                         "-literalpath", "-erroraction", "-include", "-exclude",
                         "-raw", "-tail", "-first", "-last", "-property", "-confirm",
                         "-itemtype", "-value", "-not", "-and", "-or")
INLINE_SCRIPT_KINDS =("python-c", "heredoc", "scratch-py")
PATH_INPUT_KEYS = ("file_path", "path", "notebook_path")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_VER = re.compile(r"^\d+\.\d+\.\d+$")


def _vt(v):
    return tuple(int(p) for p in v.split("."))


def version_supported(v):
    """True when `v` is a dotted three-part version inside SUPPORTED_VERSIONS."""
    if not isinstance(v, str) or not _VER.match(v):
        return False
    lo, hi = SUPPORTED_VERSIONS
    return _vt(lo) <= _vt(v) <= _vt(hi)


def _match(pattern, parts):
    if len(pattern) != len(parts):
        return False
    for pat, part in zip(pattern, parts):
        if not part:
            return False
        if pat == "*":
            continue
        if pat == "<uuid>.jsonl":
            if not part.endswith(".jsonl") or not _UUID.match(part[:-6]):
                return False
        elif pat == "<uuid>":
            if not _UUID.match(part):
                return False
        elif "*" in pat:
            if not fnmatch.fnmatchcase(part, pat):
                return False
        elif pat != part:
            return False
    return True


def classify_path(parts):
    """`parts` are components relative to projects/. Returns ("nontranscript", rule),
    ("transcript", None) or (None, None) for a shape nobody declared."""
    parts = tuple(parts)
    for name, pat in NONTRANSCRIPT_RULES:
        if _match(pat, parts):
            return "nontranscript", name
    for pat in TRANSCRIPT_SHAPES:
        if _match(pat, parts):
            return "transcript", None
    return None, None
