"""Path anchors, identity tokens, literal masking and the command normaliser.

Everything here turns untrusted transcript text into short, shape-only strings.
Nothing is executed, evaluated or passed to a shell: commands are tokenised by a
small hand-written scanner and mapped token by token to placeholders.

Placeholders are private-use sentinels while the text is being worked on, so no
later replacement can match a placeholder; they are expanded to <repo>,
<scratch>, <home>, <user> and <profile> as the LAST step (`expand`). The
sentinels are built with chr() so no editor or transport can reinterpret them.
"""

import getpass
import hashlib
import os
import posixpath
import re
import tempfile
from pathlib import Path

import hv_registry as reg

DEFAULT_FOLD = os.name == "nt"

# Sentinels (private use area, built in code).
S_REPO, S_SCRATCH, S_HOME, S_USER, S_PROFILE = (chr(0xE010), chr(0xE011), chr(0xE012),
                                                chr(0xE013), chr(0xE014))
_SENT = {S_REPO: "repo", S_SCRATCH: "scratch", S_HOME: "home", S_USER: "user",
         S_PROFILE: "profile"}
_SENT_CLASS = "[" + "".join(_SENT) + "]"
_ANCHOR_NAME = {S_REPO: "repo", S_SCRATCH: "scratch", S_HOME: "home", S_PROFILE: "home",
                S_USER: "home"}

# Bounds on untrusted input.
MAX_CMD = 64 * 1024
MAX_SCRIPT = 256 * 1024
MAX_RESULT = 8 * 1024


def norm_path(p, fold):
    p = str(p).replace("\\", "/")
    p = posixpath.normpath(p)
    if len(p) > 1 and p.endswith("/"):
        p = p[:-1]
    return p.casefold() if fold else p


def match_allowlist(cwd, entries, fold=DEFAULT_FOLD):
    """entries: iterable of (path, label). The longest matching entry's label, or None."""
    if not isinstance(cwd, str) or not cwd:
        return None
    c = norm_path(cwd, fold)
    best = None
    for path, label in entries:
        e = norm_path(path, fold)
        if c == e or c.startswith(e if e.endswith("/") else e + "/"):
            if best is None or len(e) > best[0]:
                best = (len(e), label)
    return best[1] if best else None


# ---------------------------------------------------------------- anchors

_SEP = r"(?:[\\/]|\\\\)+"
_TAIL = r"(?![A-Za-z0-9_.~-])"
_WT = r"(?:" + _SEP + r"\.claude" + _SEP + r"worktrees" + _SEP + r"[^\\/\s\"'<>|]+)?"


def _anchor_regex(path, worktrees=False):
    p = str(path).replace("\\", "/").rstrip("/")
    parts = [c for c in p.split("/") if c]
    if not parts:
        return None
    first = parts[0]
    drive = re.match(r"^([A-Za-z]):$", first)
    if drive:
        d = re.escape(drive.group(1))
        head = r"(?:" + d + r":|/" + d + r")"
        rest = parts[1:]
    else:
        head = (r"[\\/]+" if p.startswith("/") else "") + re.escape(first)
        rest = parts[1:]
    body = head + "".join(_SEP + re.escape(c) for c in rest)
    pre = r"(?<![A-Za-z0-9_.~-])"
    return re.compile(pre + body + (_WT if worktrees else "") + _TAIL, re.IGNORECASE)


class Normaliser:
    """Anchors, identity tokens and the normalisers that depend on them."""

    def __init__(self, repo_roots=(), scratch=(), home=(), profile_roots=(), identities=(),
                 warn=None):
        self.warn = warn or (lambda m: None)
        anchors = []
        for kind, paths, wt in ((S_REPO, repo_roots, True), (S_SCRATCH, scratch, False),
                                (S_HOME, home, False), (S_PROFILE, profile_roots, False)):
            for p in paths:
                if not p:
                    continue
                rx = _anchor_regex(p, wt)
                if rx is not None:
                    anchors.append((len(norm_path(p, True)), kind, rx))
        anchors.sort(key=lambda a: -a[0])
        self._anchors = [(k, rx) for _, k, rx in anchors]
        toks = []
        for t in identities:
            t = (t or "").strip()
            if len(t) >= 3:
                toks.append(t)
            elif t:
                self.warn("[harvest] identity token shorter than 3 characters not masked")
        toks = sorted(set(toks), key=lambda t: (-len(t), t))
        self._ident = re.compile("|".join(re.escape(t) for t in toks), re.IGNORECASE) if toks else None

    def apply(self, text):
        """Anchors first (longest first), then identity tokens; returns sentinel text."""
        for kind, rx in self._anchors:
            text = rx.sub(kind, text)
        if self._ident is not None:
            text = self._ident.sub(S_USER, text)
        return text

    @staticmethod
    def expand(text):
        for s, name in _SENT.items():
            text = text.replace(s, "<" + name + ">")
        return text

    # ------------------------------------------------------------ commands

    def normalize_command(self, cmd):
        """-> (normalized_cmd, scripts). scripts is a list of (kind, body)."""
        if not isinstance(cmd, str):
            return "", []
        cmd = cmd[:MAX_CMD]
        scripts = []
        cmd = _extract_heredocs(cmd, scripts)
        cmd = self.apply(cmd)
        stages = _tokenise(cmd)
        out = []
        for st in stages:
            if st[0] == "op":
                out.append(st[1])
            else:
                out.extend(self._map_stage(st[1], scripts))
        text = " ".join(out)
        text = self.expand(text)
        return _trunc(text, 512), scripts

    def _map_stage(self, toks, scripts):
        res = []
        i = 0
        n = len(toks)
        while i < n and not toks[i][1] and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[i][0]):
            name = toks[i][0].split("=", 1)[0]
            ok = re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$", name)
            res.append(name + "=<v>" if ok else "<v>")
            i += 1
        while i < n and not toks[i][1] and toks[i][0].lower() in reg.REWRITE_PREFIXES:
            i += 1
        if i >= n:
            return res
        prog_raw, prog_q = toks[i]
        res.append(self._program(prog_raw, prog_q))
        base = "" if prog_q else _basename(prog_raw).lower()
        if base.endswith(".exe"):
            base = base[:-4]
        interp = base in reg.INTERPRETERS
        is_py = base in ("python", "python3", "py")
        i += 1
        argi = 0
        took_script = False
        prev_flag = None
        while i < n:
            t, q = toks[i]
            i += 1
            first = argi == 0
            argi += 1
            if is_py and not q and t == "-c" and i < n:
                scripts.append(("python-c", toks[i][0]))
                i += 1
                res.append("-c")
                res.append("<script>")
                prev_flag = None
                continue
            if not q and t in (">", ">>", "<", "<<HEREDOC", "2>", "2>>", "&>", "&>>", "2>&1", "1>&2"):
                res.append(t)
                continue
            m = None if q else re.match(r"^(\d?>>?|&>>?)(.+)$", t)
            if m:
                res.append(m.group(1))
                res.append(self._generic(m.group(2), False))
                continue
            if not q and re.match(r"^--?[A-Za-z][A-Za-z0-9-]*(=.*)?$", t):
                name, eq, _ = t.partition("=")
                name = _flag_name(name)
                res.append(name + ("=<v>" if eq else ""))
                prev_flag = name
                continue
            if not q and re.match(r"^-[A-Za-z].", t):
                # A short flag with an attached value that is not flag-shaped
                # (`-p'Secret!'`, `-Xmx2g`): keep the letter, mask the rest.
                res.append(t[:2] + "<v>")
                prev_flag = t[:2]
                continue
            if not q and re.match(r"^-\d+$", t):
                res.append("-<num>")
                continue
            flag, prev_flag = prev_flag, None
            if is_py and flag == "-m" and not q and re.match(r"^[A-Za-z_][A-Za-z0-9_.]{0,60}$", t):
                res.append(t)
                continue
            if not interp and first and not q and _keep_subcommand(base, t):
                res.append(t)
                continue
            if interp and not took_script and not q and self._pathlike(t):
                took_script = True
                rel = self._repo_rel(t)
                res.append(rel if rel else self._generic(t, False))
                continue
            res.append(self._generic(t, q))
        return res

    def _pathlike(self, t):
        return bool("/" in t or "\\" in t or re.search(_SENT_CLASS, t)
                    or t.startswith(("~", ".")) or re.search(r"\.[A-Za-z0-9]{1,8}$", t))

    def _repo_rel(self, t):
        """Repo-relative posix path for a token under <repo> or relative, else None."""
        s = t.replace("\\", "/")
        if s.startswith(S_REPO):
            s = s[1:].lstrip("/")
        elif re.match(r"^([A-Za-z]:|/|~|" + _SENT_CLASS + ")", s):
            return None
        while s.startswith("./"):
            s = s[2:]
        if ".." in s.split("/"):
            return None  # climbs out of the repo: not repo-relative
        return s if re.match(r"^[A-Za-z0-9._/-]{1,120}$", s) else None

    def _anchor_ext(self, t):
        s = t.replace("\\", "/")
        if s and s[0] in _ANCHOR_NAME:
            anchor = _ANCHOR_NAME[s[0]]
        elif re.match(r"^([A-Za-z]:|/|~)", s):
            anchor = "abs"
        elif ".." in s.split("/"):
            anchor = "up"
        else:
            anchor = "rel"
        m = re.search(r"\.([A-Za-z0-9]{1,8})$", s)
        ext = m.group(1).lower() if m else "none"
        return "<path:%s:%s>" % (anchor, ext)

    def _program(self, t, quoted):
        if quoted:
            return "<str>"
        if "/" in t or "\\" in t:
            rel = self._repo_rel(t)
            if rel:
                return rel
            return self._anchor_ext(t)
        b = t.lower()
        if b.endswith(".exe"):
            b = b[:-4]
        if re.match(r"^[a-z0-9][a-z0-9._+-]{0,30}$", b) and sum(ch.isdigit() for ch in b) <= 2:
            return b  # a program name; a digit-heavy token is more likely a value
        return self._generic(t, False)

    def _generic(self, t, quoted):
        if _UUID_RE.match(t):
            return "<uuid>"
        if _HEX_RE.match(t):
            return "<hash>"
        if _NUM_RE.match(t):
            return "<num>"
        if quoted:
            return "<str>"
        if "/" in t or "\\" in t or t.startswith(("~", ".")) or re.search(_SENT_CLASS, t) \
                or re.search(r"\.[A-Za-z0-9]{1,8}$", t):
            return self._anchor_ext(t)
        return "<word>"

    # --------------------------------------------------------------- masks

    def mask_literals(self, text):
        """Mask literal values: strings, UUIDs, hashes, numbers, paths."""
        text = self.apply(text)
        text = _mask_strings(text)
        text = _UUID_ANY.sub("<uuid>", text)
        text = _HEX_ANY.sub("<hash>", text)
        text = _NUM_ANY.sub("<num>", text)
        text = _SENT_PATH.sub(lambda m: self._anchor_ext(m.group(0)), text)
        return text

    def script_shape(self, body):
        """sha256[:16] of the masked, comment-free, tokenised body."""
        body = body[:MAX_SCRIPT]
        text = self.mask_literals(body)
        lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
        toks = _SHAPE_TOK.findall("\n".join(lines))
        return hashlib.sha256(" ".join(toks).encode("utf-8", "replace")).hexdigest()[:16]

    def error_signature(self, text):
        text = (text or "")[:MAX_RESULT]
        lines = text.splitlines()
        if lines and re.match(r"^Exit code -?\d+$", lines[0].strip()):
            lines = lines[1:]
        text = self.mask_literals("\n".join(lines))
        # err_sig is prose from untrusted tool output and D4 copies it into a
        # cluster key, so mask what reads like a credential: the value after a
        # secret-ish keyword and a ':' or '=', and any word mixing letters and
        # digits (`hunter2pw`, `abcd1234efgh5678`).
        text = _SECRET_KV.sub(lambda m: m.group(1) + m.group(2) + "<v>", text)
        text = _MIXED_WORD.sub("<tok>", text)
        keep = []
        for ln in text.splitlines():
            ln = " ".join(ln.split())
            if ln:
                keep.append(ln)
            if len(keep) == 3:
                break
        sig = self.expand(" | ".join(keep))
        return sig[:160]

    # ---------------------------------------------------------- tool calls

    def tool_features(self, name, inp):
        """Detector inputs for one tool_use. Returns a dict of event fields."""
        inp = inp if isinstance(inp, dict) else {}
        f = {"tool": _tool_name(name), "normalized_cmd": None, "args_shape": None,
             "path_class": None, "skill_invoked": None, "script_kind": None,
             "script_shape": None, "script_truncated": False, "scripts_extra": 0}
        f["args_shape"] = self.args_shape(inp)
        scripts = []
        if name in reg.SHELL_TOOLS:
            cmd = inp.get("command")
            if isinstance(cmd, str):
                f["normalized_cmd"], scripts = self.normalize_command(cmd)
            else:
                f["normalized_cmd"] = name
        elif name == "Skill":
            sk = inp.get("skill")
            if isinstance(sk, str) and re.match(r"^[A-Za-z0-9][A-Za-z0-9:_./-]{0,99}$", sk):
                f["skill_invoked"] = sk
            f["normalized_cmd"] = "Skill" + (" " + sk if f["skill_invoked"] else "")
        elif name == "Agent":
            st = inp.get("subagent_type")
            ok = isinstance(st, str) and re.match(r"^[A-Za-z0-9][A-Za-z0-9:_./-]{0,99}$", st)
            f["normalized_cmd"] = "Agent " + (st if ok else "<word>")
        elif name in ("Edit", "Write", "Read", "NotebookEdit", "Glob", "Grep"):
            path = None
            for k in reg.PATH_INPUT_KEYS:
                if isinstance(inp.get(k), str):
                    path = self.apply(inp[k])
                    break
            f["normalized_cmd"] = name + (" " + self._anchor_ext(path) if path else "")
            if name in reg.EDIT_TOOLS and path:
                f["path_class"] = self.path_class(path)
            if name == "Write" and path:
                content = inp.get("content")
                anchor_ext = self._anchor_ext(path)
                if anchor_ext == "<path:scratch:py>" and isinstance(content, str):
                    scripts.append(("scratch-py", content))
        else:
            f["normalized_cmd"] = _tool_name(name)
        f["normalized_cmd"] = _trunc(self.expand(f["normalized_cmd"]), 512)
        if scripts:
            kind, body = scripts[0]
            f["script_kind"] = kind
            f["script_truncated"] = len(body) > MAX_SCRIPT
            f["script_shape"] = self.script_shape(body)
            f["scripts_extra"] = len(scripts) - 1
        return f

    def args_shape(self, inp):
        parts = []
        for k in sorted(str(k) for k in inp):
            v = inp[k]
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$", k):
                kk = "<key>"
            else:
                kk = k
            if k == "command":
                t = "cmd"
            elif k in ("content", "new_string", "old_string"):
                t = "text"
            elif k in reg.PATH_INPUT_KEYS and isinstance(v, str):
                t = self._anchor_ext(self.apply(v))
            elif isinstance(v, bool):
                t = "bool"
            elif v is None:
                t = "null"
            elif isinstance(v, (int, float)):
                t = "num"
            elif isinstance(v, str):
                t = "str"
            elif isinstance(v, list):
                t = "list"
            else:
                t = "obj"
            parts.append(kk + ":" + t)
        return self.expand(",".join(parts))[:256]

    def path_class(self, path_with_sentinels):
        s = path_with_sentinels.replace("\\", "/")
        anchor_ext = self._anchor_ext(s)
        _, anchor, ext = anchor_ext[1:-1].split(":")
        first = "*"
        if s.startswith(S_REPO):
            rest = s[1:].lstrip("/").split("/")
            if len(rest) > 1 and re.match(r"^[A-Za-z0-9._-]{1,40}$", rest[0]):
                first = rest[0]
            anchor = "repo"
        return ("%s/%s/*.%s" % (anchor, first, ext))[:128]


def _tool_name(name):
    if not isinstance(name, str):
        return "<tool>"
    name = _UUID_ANY.sub("<uuid>", name)
    return name if re.match(r"^[A-Za-z0-9_<>:.-]{1,100}$", name) else "<tool>"


def _trunc(s, n):
    return s if len(s) <= n else s[:n - 7] + "<trunc>"


def _basename(t):
    return t.replace("\\", "/").rsplit("/", 1)[-1]


def _keep_subcommand(base, t):
    """Whether a program's first positional word is kept as a subcommand.

    Kept for a known subcommand program (`git status`, `npm run-script`), and for
    any other program only when the word is letters and hyphens with no digit
    (`toolx build`). Never for programs whose first argument is a value
    (`echo`, `export`, `mysql`...). A password-like word almost always carries a
    digit; one that does not is still masked after a value-first program.
    """
    if base in reg.VALUE_FIRST_PROGRAMS:
        return False
    if base in reg.SUBCOMMAND_PROGRAMS:
        return bool(re.match(r"^[a-z][a-z0-9-]{0,30}$", t))
    return bool(re.match(r"^[a-z][a-z-]{0,20}$", t))


def _flag_name(name):
    """Keep an option NAME; mask a short flag's attached value (`-pSecret` -> `-p<v>`).

    Kept: `--long-name`, a single letter `-x`, up to three lowercase letters of
    combined short flags (`-rf`, `-xvf`), and the declared single-dash long
    options (`-name`, `-NoProfile`). Anything else single-dash is a letter plus
    an attached value, and the value is masked.
    """
    if name.startswith("--"):
        return name
    if re.match(r"^-[a-z]{1,3}$", name) or re.match(r"^-[A-Za-z]$", name):
        return name
    if name.lower() in reg.SINGLE_DASH_LONG_OPTS:
        return name
    return name[:2] + "<v>"


# ------------------------------------------------------------- scanners

_UUID_BODY = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_UUID_RE = re.compile("^" + _UUID_BODY + "$")
_UUID_ANY = re.compile(r"(?<![0-9A-Za-z])" + _UUID_BODY + r"(?![0-9A-Za-z])")
_HEX_BODY = r"(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,64}"
_HEX_RE = re.compile("^" + _HEX_BODY + "$", re.IGNORECASE)
_HEX_ANY = re.compile(r"(?<![0-9A-Za-z])" + _HEX_BODY + r"(?![0-9A-Za-z])", re.IGNORECASE)
_NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
_NUM_ANY = re.compile(r"(?<![A-Za-z0-9_.])-?\d+(?:\.\d+)?(?![A-Za-z0-9_])")
_STR_MAX = 2000


def _mask_strings(text):
    """Replace string literals with <str>, in linear time.

    Same literals as the regex this replaced (triple-quoted, then single-line
    single or double quoted with backslash escapes, at most 2000 units), which
    took 8.9 s on a 256 KiB run of escaped quotes because every quote restarted a
    2000-character scan. Here a failed scan from one quote records where it
    stopped, and later quotes of the same kind before that point are not
    rescanned. Every same-kind quote inside the failed span was an escaped `\\"`,
    so a scan starting there is escape-aligned with the first one and stops at the
    same newline. The one loss: when the first scan stopped at the 2000-unit
    limit, a literal that starts inside that span and closes beyond it stays
    unmasked; that needs a line longer than 2000 characters.
    """
    out = []
    last = 0
    i = 0
    n = len(text)
    fail = {'"': -1, "'": -1}
    tri_fail = {'"': -1, "'": -1}
    while i < n:
        ch = text[i]
        if ch != '"' and ch != "'":
            i += 1
            continue
        if i > tri_fail[ch] and text.startswith(ch * 3, i):
            e = text.find(ch * 3, i + 3)
            if e >= 0:
                out.append(text[last:i])
                out.append("<str>")
                i = last = e + 3
                continue
            tri_fail[ch] = n
        if i < fail[ch]:
            i += 1
            continue
        j = i + 1
        units = 0
        ok = False
        while j < n:
            c = text[j]
            if c == ch:
                ok = True
                break
            if units >= _STR_MAX or c == "\n":
                break
            if c == "\\":
                if j + 1 < n and text[j + 1] != "\n":
                    j += 2
                    units += 1
                    continue
                break
            j += 1
            units += 1
        if ok:
            out.append(text[last:i])
            out.append("<str>")
            i = last = j + 1
        else:
            fail[ch] = j
            i += 1
    out.append(text[last:])
    return "".join(out)


_SECRET_KV = re.compile(
    r"(?i)\b(pass(?:word|wd|phrase)?|pwd|secret|token|api[ _-]?key|key|credentials?|auth)"
    r"([^:=\n]{0,24}[:=][ \t]*)(?!<)(\S+)")
_MIXED_WORD = re.compile(
    r"(?<![A-Za-z0-9_<])(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{6,}(?![A-Za-z0-9_>])")
_SENT_PATH = re.compile(_SENT_CLASS + r"[^\s<>\"'|;&()]*")
_SHAPE_TOK = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|<[a-z:]+>|\S")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1")


_HD = chr(0xE020) + "HEREDOC"


def _extract_heredocs(cmd, scripts):
    """Replace each heredoc operator+delimiter+body with <<HEREDOC; bodies go to scripts."""
    for _ in range(8):
        m = _HEREDOC.search(cmd)
        if not m:
            break
        delim = m.group(2)
        dash = cmd[m.start():m.end()].startswith("<<-")
        eol = cmd.find("\n", m.end())
        if eol < 0:
            cmd = cmd[:m.start()] + _HD + cmd[m.end():]
            scripts.append(("heredoc", ""))
            break
        head = cmd[:m.start()] + _HD + cmd[m.end():eol]
        lines = cmd[eol + 1:].split("\n")
        body = []
        j = 0
        found = False
        while j < len(lines):
            cur = lines[j].strip() if dash else lines[j].rstrip("\r")
            if cur == delim:
                found = True
                break
            body.append(lines[j])
            j += 1
        rest = "\n".join(lines[j + 1:]) if found else ""
        scripts.append(("heredoc", "\n".join(body)))
        cmd = head + ("\n" + rest if rest else "")
    return cmd.replace(_HD, "<<HEREDOC")


def _tokenise(text):
    """Split on unquoted && || ; | newline. Returns [("tok", [(text, quoted)...]) | ("op", op)]."""
    out = []
    cur = []
    buf = []
    quoted = False
    have = False
    q = None
    i = 0
    n = len(text)

    def flush():
        nonlocal buf, quoted, have
        if have:
            cur.append(("".join(buf), quoted))
        buf, quoted, have = [], False, False

    def endstage(op):
        nonlocal cur
        flush()
        if cur:
            out.append(("tok", cur))
        cur = []
        out.append(("op", op))

    while i < n:
        ch = text[i]
        if q:
            if ch == "\\" and q == '"' and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == q:
                q = None
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in "'\"":
            q = ch
            quoted = True
            have = True
            i += 1
            continue
        if ch in " \t\r":
            flush()
            i += 1
            continue
        if ch == "\n":
            endstage(";")
            i += 1
            continue
        two = text[i:i + 2]
        if two in ("&&", "||"):
            endstage(two)
            i += 2
            continue
        if ch == ";":
            endstage(";")
            i += 1
            continue
        if ch == "|":
            endstage("|")
            i += 1
            continue
        buf.append(ch)
        have = True
        i += 1
    flush()
    if cur:
        out.append(("tok", cur))
    # drop trailing/duplicate ops from empty stages
    cleaned = []
    for item in out:
        if item[0] == "op" and (not cleaned or cleaned[-1][0] == "op"):
            continue
        cleaned.append(item)
    while cleaned and cleaned[-1][0] == "op":
        cleaned.pop()
    return cleaned


def default_anchors(extra_home=(), extra_scratch=(), repo_roots=()):
    """Anchors for the running machine, used by ingest to build a Normaliser."""
    home = {str(Path.home())}
    for k in ("HOME", "USERPROFILE"):
        if os.environ.get(k):
            home.add(os.environ[k])
    home.update(extra_home)
    scratch = {tempfile.gettempdir(), "/tmp"}
    for k in ("TMP", "TEMP", "TMPDIR"):
        if os.environ.get(k):
            scratch.add(os.environ[k])
    scratch.update(extra_scratch)
    return sorted(repo_roots), sorted(scratch), sorted(home)


def default_identities(profile_roots=(), extra=()):
    ids = set(extra)
    try:
        ids.add(getpass.getuser())
    except Exception:
        pass
    ids.add(Path.home().name)
    for r in profile_roots:
        name = Path(r).name
        # A dot-directory such as `.claude` is an ordinary path segment, not an
        # identity. Masking it rewrote every `<repo>/.claude/...` path as <home>.
        # Account-named roots (`1-name_domain.com`) are still masked.
        if name and not name.startswith(".") and name.lower() not in _GENERIC_ROOT_NAMES:
            ids.add(name)
    return sorted(i for i in ids if i)


_GENERIC_ROOT_NAMES = ("claude", "sessions", "projects", "config")
