#!/usr/bin/env python3
"""Run after any change to distill.py:  python3 test_distill.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="distill-test-"))
ENGINE = Path(__file__).with_name("distill.py")
# A copy, so tests never rewrite the real SKILL.md or touch real settings.
(TMP / "skill/scripts").mkdir(parents=True)
for module in ("distill.py", "adapters.py"):
    (TMP / "skill/scripts" / module).write_text(ENGINE.with_name(module).read_text())
(TMP / "skill/SKILL.md").write_text("# t\n<!-- catalog:begin -->\n<!-- catalog:end -->\n")
os.environ["HOME"] = str(TMP / "home")
os.environ["DISTILL_HOME"] = str(TMP / "home/.claude/session-distiller")
sys.path.insert(0, str(TMP / "skill/scripts"))
import adapters as a  # noqa: E402
import distill as d  # noqa: E402


def cc_hook(name, **extra):
    event = {"hook_event_name": name, "session_id": "cc1", "cwd": str(TMP), "permission_mode": "default", **extra}
    return subprocess.run([sys.executable, "-I", str(TMP / "skill/scripts/distill.py"), "hook", "--agent", "commandcode"],
                          input=json.dumps(event), text=True, capture_output=True, check=True).stdout


def cc_shell(command, uid, response="ok", tool="shell_command", **inp):
    cc_hook("PostToolUse", tool_name=tool, tool_use_id=uid, tool_response=response,
            tool_input={"command": command, **inp})


def events():
    with d.db() as con:
        return con.execute("SELECT * FROM events ORDER BY rowid").fetchall()


def write_lines(path, rows):
    path = TMP / "home" / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def fixtures():
    """One success and one failure per agent, in that agent's native format."""
    import sqlite3
    use = lambda i, c, name: {"type": "tool_use", "id": i, "name": name, "input": {"command": c}}
    res = lambda i, text, **k: {"type": "tool_result", "tool_use_id": i, "content": [{"type": "text", "text": text}], **k}
    msg = lambda role, *content: {"type": "message", "timestamp": "2026-11-20T10:00:00.000Z",
                                  "message": {"role": role, "content": list(content)}}
    write_lines(".commandcode/projects/p/cc9.jsonl", [
        {"type": "session", "id": "cc9", "cwd": "/proj"},
        msg("user", {"type": "text", "text": "go"}),
        msg("assistant", use("c1", "cd sub", "shell_command")), msg("user", res("c1", "(no output)")),
        msg("assistant", use("c2", "make all | tee log", "bash")),
        msg("user", res("c2", "<repair_note>x</repair_note>\nExit code: 2\nboom")),
        msg("assistant", {"type": "tool_use", "id": "c3", "name": "edit_file", "input": {"old_value": "SECRETBODY"}})])
    call = lambda i, c: {"type": "toolCall", "id": i, "name": "bash", "arguments": {"command": c}}
    done = lambda i, bad: {"type": "message", "timestamp": "2026-11-20T10:00:01Z", "message":
                           {"role": "toolResult", "toolCallId": i, "toolName": "bash", "isError": bad, "content": []}}
    write_lines(".pi/agent/sessions/x/s.jsonl", [{"type": "session", "id": "pi1", "cwd": "/pi"},
        msg("assistant", call("a", "echo hi | rev"), call("b", "false | cat")), done("a", False), done("b", True)])
    loop = lambda **e: {"type": "context.append_loop_event", "time": 1790000000000, "agentId": "main", "event": e}
    write_lines(".kimi-code/sessions/wd/session_k/agents/main/wire.jsonl", [
        loop(type="tool.call", toolCallId="a", name="Bash", turnId="0", args={"command": "echo hi | rev"}),
        loop(type="tool.result", toolCallId="a", result={"output": "ih"}),
        loop(type="tool.call", toolCallId="b", name="Bash", turnId="0", args={"command": "false | cat"}),
        loop(type="tool.result", toolCallId="b", result={"output": "", "isError": True})])
    write_lines(".kimi-code/session_index.jsonl", [{"sessionId": "session_k", "workDir": "/kimi"}])
    def database(path, script, rows):
        path = TMP / "home" / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        con = sqlite3.connect(path)
        con.executescript(script)
        for sql, args in rows:
            con.execute(sql, args)
        con.commit()
        con.close()
    term = json.dumps([{"call_id": i, "function": {"name": "terminal", "arguments": json.dumps({"command": c})}}
                       for i, c in [("a", "cd inner && echo hi | rev"), ("b", "false | cat"), ("z", "sleep 1 | cat")]])
    ins = "INSERT INTO messages(session_id,role,content,tool_call_id,tool_calls,timestamp) VALUES(?,?,?,?,?,?)"
    database(".hermes/state.db", "CREATE TABLE sessions(id,cwd); CREATE TABLE messages(id INTEGER PRIMARY KEY,"
             "session_id,role,content,tool_call_id,tool_calls,timestamp);", [
        ("INSERT INTO sessions VALUES('h1','/hermes')", ()), (ins, ("h1", "assistant", "", None, term, 1790000000)),
        (ins, ("h1", "tool", json.dumps({"exit_code": 0, "error": None, "cwd": "/hermes/inner"}), "a", None, 1790000001)),
        (ins, ("h1", "tool", json.dumps({"exit_code": 1, "error": None}), "b", None, 1790000002)),
        (ins, ("h1", "tool", json.dumps({"exit_code": -1, "status": "blocked"}), "z", None, 1790000003))])
    shell = lambda i, c, code: {"type": "tool", "id": i, "name": "shell", "state":
                                {"status": "completed", "input": {"command": c}, "metadata": {"exit": code}}}
    database(".local/share/opencode/opencode.db", "CREATE TABLE session_v2(id,directory);"
             "CREATE TABLE session_message(id,session_id,type,seq,time_created,data);", [
        ("INSERT INTO session_v2 VALUES('o1','/oc')", ()),
        ("INSERT INTO session_message VALUES('m','o1','assistant',1,1790000000000,?)",
         (json.dumps({"content": [shell("a", "echo hi | rev", 0), shell("b", "false | cat", 1)]}),))])


def run(cmd, uid, ok=True, session="s1", turn="t1", cwd=str(TMP)):
    event = {"hook_event_name": "PostToolUse" if ok else "PostToolUseFailure", "tool_name": "Bash",
             "session_id": session, "prompt_id": turn, "tool_use_id": uid, "cwd": cwd,
             "tool_input": {"command": cmd}}
    return hook(event)


def hook(event):
    return subprocess.run([sys.executable, "-I", str(TMP / "skill/scripts/distill.py"), "hook"],
                          input=json.dumps(event), text=True, capture_output=True, check=True).stdout


def templates():
    with d.db() as con:
        return con.execute("SELECT * FROM templates ORDER BY rowid").fetchall()


class T(unittest.TestCase):
    def setUp(self):
        with d.db() as con:
            con.execute("DELETE FROM events")
            for table in ("templates", "calls", "sources", "state"):
                con.execute(f"DELETE FROM {table}")
        for f in d.SCRIPTS.glob("*"):
            f.unlink()

    def test_creates_then_parameterizes_and_script_behaves_like_the_command(self):
        run("printf '%s\\n' 'alpha one' | tr a-z A-Z", "1")
        path = d.script_path(templates()[0])
        self.assertTrue(path.exists())
        run("printf '%s\\n' 'beta; $(touch pwned)' | tr a-z A-Z", "2")
        self.assertEqual(len(templates()), 1)
        out = subprocess.run(["bash", str(path), "x $(touch pwned); y"], text=True, capture_output=True, cwd=TMP)
        self.assertEqual(out.stdout, "X $(TOUCH PWNED); Y\n")
        self.assertFalse((TMP / "pwned").exists(), "arguments must never be re-evaluated")
        self.assertEqual(subprocess.run(["bash", str(path)], capture_output=True).returncode, 64)

    def test_script_arguments_do_not_leak_and_arithmetic_is_left_alone(self):
        cmd = 'echo "$#" a/b | tr a x; (( 5 > 3 )) && echo yes'
        run(cmd, "1")
        run(cmd.replace("a/b", "c/d"), "2")
        self.assertEqual(len(templates()), 1)
        for tpl in templates():
            path = d.script_path(tpl)
            n = len(json.loads(tpl["varying"]))
            out = subprocess.run(["bash", str(path), *["a/b"] * n], text=True, capture_output=True)
            self.assertEqual((out.returncode, out.stdout), (0, "0 x/b\nyes\n"), path.read_text())

    def test_deterministic(self):
        run("git log --oneline -5 | sort > out.txt", "1")
        t = templates()[0]
        self.assertEqual(d.script_text(t), d.script_text(t))

    def test_heredoc_body_untouched_and_runs(self):
        cmd = "python3 - <<'EOF'\nprint('a/b.txt', 42)\nEOF"
        run(cmd, "1")
        out = subprocess.run(["bash", str(d.script_path(templates()[0]))], text=True, capture_output=True)
        self.assertEqual(out.stdout, "a/b.txt 42\n")

    def test_secrets_are_not_stored_or_scripted(self):
        secret = "ghp_" + "A1b2" * 9
        run(f"curl -H 'Authorization: Bearer {secret}' https://x.test/a | jq .", "1")
        run("export DB_PASSWORD=hunter2hunter2 && psql -c 'select 1' | cat", "2")
        self.assertEqual(templates(), [])
        blob = b"".join(p.read_bytes() for p in d.DATA.glob("events.db*"))
        self.assertNotIn(secret.encode(), blob)
        self.assertNotIn(b"hunter2hunter2", blob)

    def test_trivial_and_always_failing_get_no_script(self):
        run("ls -la", "1")
        run("cat a.txt | head -3", "2")
        run("npm run build -- --nope && echo done", "3", ok=False)
        self.assertEqual(list(d.SCRIPTS.glob("*.sh")), [])

    def test_risk(self):
        rules = d.load_rules()
        for cmd, risk in [("rm -rf build", "destructive"), ("sudo apt update", "privileged"),
                          ("git push origin main", "external"), ("mkdir -p a", "write"),
                          ("git log --oneline", "read"), ("echo $(rm -rf x)", "destructive")]:
            self.assertEqual(d.classify(cmd, rules)[1], risk, cmd)

    def test_approval_needs_reviewed_hash_and_is_revoked_by_change(self):
        for i, s in enumerate(["a", "b", "c"]):
            run("echo 'fixed' | tr a-z A-Z", str(i), session=s)
        t = templates()[0]
        self.assertEqual(d.status(t), "ready")
        with self.assertRaises(SystemExit):
            d.decide(t["id"][:8], "approve", "0" * 12)
        d.decide(t["id"][:8], "approve", d.digest(d.script_text(t))[:12])
        self.assertIn(d.script_path(t).name, (TMP / "skill/SKILL.md").read_text())
        out = hook({"hook_event_name": "SessionStart", "session_id": "z"})
        self.assertIn(d.script_path(t).name, out)
        frozen = d.script_path(t).read_text()
        run("echo 'different' | tr a-z A-Z", "9")
        self.assertEqual(d.status(templates()[0]), "changed")
        self.assertEqual(d.script_path(t).read_text(), frozen, "approved file must stay frozen")
        self.assertTrue(d.script_path(t).with_suffix(".sh.new").exists())

    def test_failing_script_becomes_broken(self):
        run("echo hi | tr a-z A-Z", "1")
        path = d.script_path(templates()[0])
        run(f"cat {path}", "r", ok=False)
        self.assertEqual(templates()[0]["script_runs"], 0, "reading a script is not running it")
        run(f"bash {path}", "2", ok=False)
        run(f"bash {path}", "3", ok=False)
        self.assertEqual(d.status(templates()[0]), "broken")

    def test_workflow_after_two_turns(self):
        for turn in ("t1", "t2"):
            run("echo one | tr a-z A-Z", turn + "a", turn=turn)
            run("echo two | rev | tr a-z A-Z", turn + "b", turn=turn)
            hook({"hook_event_name": "Stop", "session_id": "s1", "prompt_id": turn})
            hook({"hook_event_name": "Stop", "session_id": "s1", "prompt_id": turn})
        wf = [t for t in templates() if t["kind"] == "workflow"]
        self.assertEqual((len(wf), wf[0]["runs"]), (1, 2))
        out = subprocess.run(["bash", str(d.script_path(wf[0]))], text=True, capture_output=True)
        self.assertEqual(out.stdout, "ONE\nOWT\n")

    def test_install_is_idempotent_and_preserves_other_hooks(self):
        d.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        other = {"hooks": [{"type": "command", "command": "true"}]}
        d.SETTINGS.write_text(json.dumps({"model": "x", "hooks": {"Stop": [other]}}))
        d.set_hooks(True)
        d.set_hooks(True)
        s = json.loads(d.SETTINGS.read_text())
        self.assertEqual(len(s["hooks"]["Stop"]), 2)
        d.set_hooks(False)
        self.assertEqual(json.loads(d.SETTINGS.read_text()), {"model": "x", "hooks": {"Stop": [other]}})

    def test_every_agent_history_imports_with_correct_outcomes_and_is_idempotent(self):
        fixtures()
        agents = ["commandcode", "pi", "kimi", "hermes", "opencode"]
        d.sync(agents, quiet=True)
        got = {(e["agent"], e["command"], e["ok"]) for e in events()}
        for agent in ("pi", "kimi", "opencode"):
            self.assertIn((agent, "echo hi | rev", 1), got)
            self.assertIn((agent, "false | cat", 0), got)
        self.assertIn(("hermes", "false | cat", 0), got)
        self.assertNotIn("sleep 1 | cat", {c for _, c, _ in got}, "blocked commands never ran")
        self.assertIn(("commandcode", "make all | tee log", 0), got)
        by = {(e["agent"], e["command"]): e["cwd"] for e in events()}
        self.assertEqual(by["commandcode", "make all | tee log"], "/proj/sub", "cd persists")
        self.assertEqual((by["hermes", "echo hi | rev"], by["hermes", "false | cat"]), ("/hermes/inner",) * 2)
        self.assertEqual((by["kimi", "false | cat"], by["pi", "false | cat"]), ("/kimi", "/pi"))
        with d.db() as con:
            self.assertEqual([r["tool"] for r in con.execute("SELECT tool FROM calls")], ["edit_file"])
        self.assertNotIn(b"SECRETBODY", b"".join(p.read_bytes() for p in d.DATA.glob("events.db*")))
        n = len(events())
        with d.db() as con:
            con.execute("DELETE FROM sources")
        d.sync(agents, quiet=True)
        self.assertEqual(len(events()), n)

    def test_commandcode_live_hook_failure_cwd_and_turns(self):
        (TMP / "sub").mkdir(exist_ok=True)
        cc_shell("cd sub", "1")
        cc_shell("echo one | tr a-z A-Z", "2")
        cc_shell("echo two | grep zzz", "3", response="Exit code: 1 (No matches found)")
        cc_shell("echo three | rev | cat", "4", response="partial\nCommand timed out after 5000ms", tool="bash")
        cc_shell("echo bg | cat", "5", run_in_background=True)
        got = [(e["command"], e["ok"], e["agent"]) for e in events()]
        self.assertEqual(got, [("cd sub", 1, "commandcode"), ("echo one | tr a-z A-Z", 1, "commandcode"),
                               ("echo two | grep zzz", 0, "commandcode"), ("echo three | rev | cat", 0, "commandcode")])
        self.assertEqual(events()[1]["cwd"], str(TMP / "sub"))
        cc_hook("Stop", stop_hook_active=False)
        cc_shell("echo again | tr a-z A-Z", "6")
        self.assertNotEqual(events()[-1]["turn"], events()[0]["turn"])
        self.assertNotIn("reloadSkills", cc_hook("SessionStart", source="startup"))

    def test_script_stops_if_its_folder_is_gone(self):
        gone = TMP / "gone"
        gone.mkdir(exist_ok=True)
        run("echo ran | tee marker.txt", "1", cwd=str(gone))
        path = d.script_path(templates()[0])
        (gone / "marker.txt").unlink(missing_ok=True)
        gone.rmdir()
        elsewhere = TMP / "elsewhere"
        elsewhere.mkdir(exist_ok=True)
        out = subprocess.run(["bash", str(path)], capture_output=True, cwd=elsewhere)
        self.assertNotEqual(out.returncode, 0)
        self.assertFalse((elsewhere / "marker.txt").exists(), "must not run in the wrong folder")

    def test_unknown_folder_gets_no_script(self):
        cc_shell('cd "$SOMEWHERE"', "1")
        cc_shell("echo one | tr a-z A-Z", "2")
        self.assertEqual((events()[-1]["cwd"], templates()), ("", []))

    def test_follow_cd(self):
        for cmd, want in [("cd b && ls", "/a/b"), ("ls; cd ..", "/"), ("(cd /x && make)", "/a"),
                          ("python3 <<E\ncd /no\nE", "/a"), ("cd $X", ""), ("cd ~/p", "/h/p"), ("echo cd /z", "/a")]:
            self.assertEqual(a.follow_cd(cmd, "/a", "/h"), want, cmd)

    def test_commandcode_install_links_skill_and_uninstall_reverts(self):
        d.CC_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        d.CC_SETTINGS.write_text('{"permissions": {"allow": []}}')
        d.set_hooks(True, "commandcode")
        d.set_hooks(True, "commandcode")
        s = json.loads(d.CC_SETTINGS.read_text())
        self.assertEqual({k: (len(v), v[0].get("matcher")) for k, v in s["hooks"].items()},
                         {"PostToolUse": (1, "shell"), "Stop": (1, None), "SessionStart": (1, None)})
        self.assertNotIn("async", json.dumps(s))
        self.assertTrue(d.CC_SKILL_LINK.is_symlink())
        d.set_hooks(False, "commandcode")
        self.assertEqual(json.loads(d.CC_SETTINGS.read_text()), {"permissions": {"allow": []}})
        self.assertFalse(d.CC_SKILL_LINK.is_symlink())

    def test_garbage_never_breaks_the_session(self):
        r = subprocess.run([sys.executable, str(ENGINE), "hook"], input="not json", text=True, capture_output=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
