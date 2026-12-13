"""Offline tests for ptc (programmatic tool calling). Real node, fake tools: no Hermes, no network.

    python3 -m unittest test_ptc.py
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ptc_core as core  # noqa: E402


class FakeTools:
    """Records calls; answers like the real plugins do (a JSON string with success + result)."""

    def __init__(self, answers=None, delay=0.0):
        self.calls, self.answers, self.delay = [], answers or {}, delay
        self.lock, self.active, self.peak = threading.Lock(), 0, 0

    def __call__(self, name, args):
        with self.lock:
            self.calls.append((name, args))
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            ans = self.answers.get((name, args.get("action")), self.answers.get(name))
            if isinstance(ans, Exception):
                raise ans
            if callable(ans):
                ans = ans(args)
            return json.dumps(ans if ans is not None else {"success": True, "result": {"echo": args}})
        finally:
            with self.lock:
                self.active -= 1


def run(src, tools=None, **kw):
    return core.run_program(src, dispatch=tools or FakeTools(), **kw)


@unittest.skipUnless(core.node_bin(), "node is not installed")
class RunProgram(unittest.TestCase):
    def test_calls_tools_and_returns_only_the_reduction(self):
        big = {"success": True, "result": {"text": "x" * 20_000, "counts": {"closed": 3, "testing": 2}}}
        t = FakeTools({("project_manager", "report"): big})
        r = run("const r = await tools.project_manager({action: 'report', period: 'weekly'});\n"
                "return Object.values(r.result.counts).reduce((a, b) => a + b, 0);", t)
        self.assertTrue(r["success"], r)
        self.assertEqual(r["result"], 5)
        self.assertEqual(t.calls, [("project_manager", {"action": "report", "period": "weekly"})])
        self.assertEqual(r["stats"]["tool_calls"], 1)
        self.assertGreater(r["stats"]["bytes_from_tools"], 20_000)
        self.assertLess(r["stats"]["bytes_returned"], 10)

    def test_args_and_logs_reach_the_program_and_back(self):
        r = run("log('hi', {a: 1}); return args.n * 2;", args={"n": 21})
        self.assertEqual(r["result"], 42)
        self.assertEqual(r["logs"], ['hi {"a":1}'])

    def test_parallel_really_overlaps_and_keeps_order(self):
        t = FakeTools({"intel": lambda a: {"success": True, "results": [{"id": a["query"]}]}}, delay=0.4)
        start = time.monotonic()
        r = run("const qs = ['a','b','c','d'];\n"
                "const res = await parallel(qs.map((q) => () => tools.intel({action: 'search', query: q})));\n"
                "return res.map((x) => x.results[0].id);", t)
        took = time.monotonic() - start
        self.assertEqual(r["result"], ["a", "b", "c", "d"])
        self.assertGreaterEqual(t.peak, 3)
        self.assertLess(took, 1.4, "four 0.4 s calls should overlap, not run back to back")

    def test_a_failed_thunk_does_not_sink_the_batch(self):
        t = FakeTools({("intel", "search"): RuntimeError("boom")})
        r = run("const res = await parallel([() => tools.intel({action:'search', query:'q'}), async () => 7]);\n"
                "return res;", t)
        self.assertTrue(r["success"], r)
        self.assertIn("boom", r["result"][0]["error"])
        self.assertEqual(r["result"][1], 7)

    def test_program_errors_are_reported_not_raised(self):
        r = run("throw new Error('nope');")
        self.assertFalse(r["success"])
        self.assertIn("nope", r["error"])
        r = run("this is not javascript")
        self.assertFalse(r["success"])


@unittest.skipUnless(core.node_bin(), "node is not installed")
class Policy(unittest.TestCase):
    def refused(self, src, enabled=None):
        t = FakeTools()
        r = run("try { await " + src + "; return 'called'; } catch (e) { return e.message; }", t,
                enabled_tools=enabled)
        self.assertTrue(r["success"], r)
        return r, t

    def test_publishing_and_writes_never_leave_a_program(self):
        for src, why in [("tools.project_manager({action:'report', post:true})", "post=true"),
                         ("tools.project_manager({action:'risk_add', title:'x'})", "action must be one of"),
                         ("tools.project_manager({action:'sync'})", "action must be one of"),
                         ("tools.intel({action:'collect'})", "action must be one of"),
                         ("tools.intel({action:'promote', id:'k_1'})", "action must be one of"),
                         ("call('terminal', {command:'rm -rf /'})", "not callable from a program"),
                         ("call('run_program', {action:'list'})", "not callable from a program"),
                         ("call('execute_code', {code:'1'})", "not callable from a program")]:
            with self.subTest(src=src):
                r, t = self.refused(src)
                self.assertIn(why, r["result"])
                self.assertEqual(t.calls, [], "a refused call must never reach the dispatcher")
                self.assertEqual(r["stats"]["refused"], 1)

    def test_session_grant_narrows_the_policy(self):
        r, t = self.refused("tools.web_search({query:'x'})", enabled=["intel"])
        self.assertEqual(r["result"], "tools.web_search is not a function")
        r, t = self.refused("call('web_search', {query:'x'})", enabled=["intel"])
        self.assertIn("not enabled in this session", r["result"])
        self.assertEqual(t.calls, [])

    def test_call_budget(self):
        t = FakeTools()
        r = core.run_program("let ok = 0, refused = '';\n"
                             "for (let i = 0; i < 5; i++) { try { await tools.read_file({path: 'f'+i}); ok++; }"
                             " catch (e) { refused = e.message; } }\nreturn {ok, refused};",
                             dispatch=t, max_calls=3)
        self.assertEqual(r["result"]["ok"], 3)
        self.assertIn("budget of 3", r["result"]["refused"])
        self.assertEqual(len(t.calls), 3)


@unittest.skipUnless(core.node_bin(), "node is not installed")
class Sandbox(unittest.TestCase):
    def test_no_host_capabilities_in_scope(self):
        r = run("return [typeof require, typeof process, typeof fetch, typeof setTimeout, typeof globalThis.Buffer];")
        self.assertEqual(r["result"], ["undefined"] * 5)

    def test_eval_and_constructor_escapes_fail(self):
        for src in ["eval('1+1')", "Function('return process')()",
                    "log.constructor('return process')()",
                    "(async()=>{}).constructor('return process')()",
                    "tools.intel.constructor.constructor('return process')()"]:
            with self.subTest(src=src):
                r = run(f"try {{ const p = {src}; return p && typeof p.mainModule; }} catch (e) {{ return 'blocked:' + e.name; }}")
                self.assertTrue(str(r.get("result")).startswith("blocked:"), r)

    def test_errors_from_the_bridge_carry_no_runner_realm_constructor(self):
        # A rejected call's error used to be built in the runner's realm, whose Function is not
        # covered by the vm's codeGeneration switch: e.constructor.constructor reached `process`.
        for src in ["await call(1, {})", "await call('terminal', {})",
                    "await tools.read_file({n: 1n})", "await tools.read_file([1])"]:
            with self.subTest(src=src):
                r = run("try { " + src + "; return 'no error'; } catch (e) {\n"
                        "  if (!(e instanceof Error)) return 'foreign:' + typeof e;\n"
                        "  try { const p = e.constructor.constructor('return process')(); return 'ESCAPED:' + typeof p; }\n"
                        "  catch (x) { return 'blocked:' + x.name; } }")
                self.assertEqual(r.get("result"), "blocked:EvalError", r)

    def test_host_prototype_is_out_of_reach(self):
        r = run("try { await call(1, {}); } catch (e) { Object.getPrototypeOf(e).toJSON = () => 'x'; }\n"
                "return Object.getPrototypeOf(Object.getPrototypeOf(e => e)) === Object.prototype ? 'same' : 'other';")
        self.assertTrue(r["success"], r)

    def test_process_level_permissions_hold_even_after_an_escape(self):
        # Runs the same flags against a file that reaches node:fs directly, the worst case of a
        # vm escape: the permission model must still refuse.
        probe = HERE / "_probe_test.mjs"
        probe.write_text("import fs from 'node:fs'; import cp from 'node:child_process';\n"
                         "const r = [];\n"
                         "try { fs.readFileSync('/etc/hostname'); r.push('fs-open'); } catch (e) { r.push(e.code); }\n"
                         "try { cp.execSync('true'); r.push('cp-open'); } catch (e) { r.push(e.code); }\n"
                         "try { const s = (await import('node:net')).connect(9, '127.0.0.1');\n"
                         "  await new Promise((ok, no) => { s.on('error', no); s.on('connect', ok); }); r.push('net-open'); }\n"
                         "catch (e) { r.push(e.code === 'ECONNREFUSED' ? 'net-open' : e.code); }\n"
                         "try { Function('return 1')(); r.push('eval-open'); } catch (e) { r.push(e.name); }\n"
                         "console.log(JSON.stringify(r));\n", encoding="utf-8")
        try:
            import subprocess
            out = subprocess.run(core.node_argv(core.node_bin(), probe), capture_output=True, text=True,
                                 timeout=30)
            self.assertEqual(json.loads(out.stdout),
                             ["ERR_ACCESS_DENIED", "ERR_ACCESS_DENIED", "ERR_ACCESS_DENIED", "EvalError"])
        finally:
            probe.unlink()

    def test_runaway_sync_loop_is_cut_by_the_vm_slice(self):
        start = time.monotonic()
        r = run("while (true) {}", timeout=60)
        self.assertFalse(r["success"])
        self.assertIn("Script execution timed out", r["error"])
        self.assertLess(time.monotonic() - start, 15, "the 5 s vm slice, not the 60 s wall clock")

    def test_hung_async_program_is_killed_at_the_wall_clock(self):
        start = time.monotonic()
        r = run("await new Promise(() => {}); return 1;", timeout=2)
        self.assertFalse(r["success"])
        self.assertIn("timed out after 2s", r["error"])
        self.assertLess(time.monotonic() - start, 6)

    def test_oversized_result_is_refused_with_a_hint(self):
        for n in (50_000, 300_000, 2_000_000):  # big writes used to be cut off by an early exit
            with self.subTest(n=n):
                r = run(f"return 'x'.repeat({n});")
                self.assertFalse(r["success"])
                self.assertIn("aggregate or filter", r["error"])

    def test_result_survives_a_flood_of_logs(self):
        r = run("for (let i = 0; i < 5000; i++) log('line ' + i); return 'ok';")
        self.assertEqual(r["result"], "ok", r)
        self.assertEqual(len(r["logs"]), core.MAX_LOG_LINES)

    def test_an_unawaited_refused_call_does_not_crash_the_runner(self):
        r = run("const b = call('terminal', {});\n"
                "await tools.read_file({path: 'a'}); await tools.read_file({path: 'b'}); return 'ok';")
        self.assertEqual(r.get("result"), "ok", r)

    def test_every_call_is_answered_even_on_awkward_results(self):
        t = FakeTools({"read_file": lambda a: {"success": True, "text": "bad \ud800 byte"},
                       "web_search": RuntimeError("down")})
        start = time.monotonic()
        r = run("const x = await tools.read_file({path: 'a'});\n"
                "let err = ''; try { await tools.web_search({query: 'q'}); } catch (e) { err = e.message; }\n"
                "return [x.text.length, err];", t, timeout=30)
        self.assertTrue(r["success"], r)
        self.assertIn("down", r["result"][1])
        self.assertLess(time.monotonic() - start, 10)

    def test_non_json_tool_output_arrives_as_a_string(self):
        r = core.run_program("return await tools.read_file({path: 'a'});",
                             dispatch=lambda n, a: "plain text, not json")
        self.assertEqual(r["result"], "plain text, not json", r)

    def test_no_call_outlives_run_program(self):
        finished = []

        def slow(name, args):
            time.sleep(0.8)
            finished.append(name)
            return "{}"
        for conc in (1, 4):
            with self.subTest(concurrency=conc):
                finished.clear()
                r = core.run_program("tools.read_file({path: 'a'}); return 1;", dispatch=slow, concurrency=conc)
                self.assertEqual(r["result"], 1, r)
                self.assertEqual(finished, ["read_file"], "the unawaited call must be done before return")

    def test_inline_dispatch_keeps_the_callers_context(self):
        import contextvars
        var = contextvars.ContextVar("session", default="none")
        var.set("alice")
        seen = []
        core.run_program("await tools.read_file({path: 'a'}); return 1;",
                         dispatch=lambda n, a: seen.append(var.get()) or "{}", concurrency=1)
        self.assertEqual(seen, ["alice"])

    def test_interrupt_kills_the_program(self):
        start = time.monotonic()
        r = core.run_program("await new Promise(() => {});", dispatch=FakeTools(), timeout=60,
                             interrupted=lambda: time.monotonic() - start > 0.5)
        self.assertEqual(r["error"], "program interrupted")
        self.assertLess(time.monotonic() - start, 5)

    def test_args_must_be_an_object(self):
        r = run("try { await call('read_file', [1,2]); } catch (e) { return e.message; }")
        self.assertIn("args must be an object", r["result"])


class CheckCall(unittest.TestCase):
    """check_call sees raw runner output: whatever a forged line carries is a refusal, never a crash."""

    def test_forged_shapes_are_refusals(self):
        for name, args in [(["read_file"], {}), ({"x": 1}, {}), (None, {}), ("read_file", None),
                           ("project_manager", {"action": ["report"]}), ("project_manager", {"action": {"a": 1}}),
                           ("intel", {"action": None}), ("read_file", {"path": "a", "device": "user"})]:
            with self.subTest(name=name, args=args), self.assertRaises(core.PolicyError):
                core.check_call(name, args)

    def test_an_unhashable_action_from_a_program_is_answered(self):
        r = run("try { await tools.project_manager({action: ['report']}); } catch (e) { return e.message; }")
        self.assertTrue(r["success"], r)
        self.assertIn("action must be one of", r["result"])


class SavedPrograms(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HERMES_HOME": self.home.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.home.cleanup()

    def test_save_list_load_round_trip(self):
        p = core.save_program("my-digest", "  Digest\nof things  ", "return 1;")
        self.assertEqual(p.parent, Path(self.home.name) / "ptc-programs")
        self.assertEqual(core.load_program("my-digest"), "// ptc: Digest of things\nreturn 1;\n")
        names = {x["name"]: x for x in core.list_programs()}
        self.assertEqual(names["my-digest"]["origin"], "user")
        self.assertEqual(names["weekly-status"]["origin"], "repo")
        self.assertTrue(names["weekly-status"]["description"])

    def test_names_are_constrained_and_repo_programs_protected(self):
        for bad in ["../x", "Up", "a/b", "", "x" * 49, "weekly-status"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                core.save_program(bad, "d", "return 1;")
        with self.assertRaises(ValueError):
            core.save_program("ok-name", "", "return 1;")
        with self.assertRaises(ValueError):
            core.load_program("../../etc/passwd")


def pm_answers(fail=None):
    def ans(action, result):
        if action == fail:
            return {"success": False, "message": f"{action} broke"}
        return {"success": True, "result": result}
    return {
        ("project_manager", "report"): ans("report", {"dry_run": True, "text": "R" * 6000, "mentions": ["1"] * 50,
                                                      "counts": {"closed": 4, "testing": 2, "blocked": 1}}),
        ("project_manager", "stale"): ans("stale", {"dry_run": True, "text": "S", "stale": 3}),
        ("project_manager", "followups"): ans("followups", {"skipped": "followups disabled"}),
        ("project_manager", "health"): ans("health", {"text": "H", "health": {"level": "AMARILLO", "why": []}}),
        ("project_manager", "risk_review"): ans("risk_review", {"skipped": "no open risks"}),
    }


@unittest.skipUnless(core.node_bin(), "node is not installed")
class WeeklyStatus(unittest.TestCase):
    def test_consolidates_five_calls_into_one_headline(self):
        t = FakeTools(pm_answers())
        r = run(core.load_program("weekly-status"), t, args={"period": "weekly"})
        self.assertTrue(r["success"], r)
        self.assertEqual([a["action"] for _, a in t.calls], ["report", "stale", "followups", "health", "risk_review"])
        self.assertTrue(all(not a.get("post") for _, a in t.calls))
        self.assertEqual(r["result"]["headline"], {"health": "AMARILLO", "tickets_moved": 7, "stale": 3,
                                                   "open_risk_review": False, "failed_sections": 0})
        self.assertEqual(len(r["result"]["sections"]["report"]["text"]), 3500)
        self.assertNotIn("mentions", json.dumps(r["result"]))
        self.assertLess(r["stats"]["bytes_returned"], r["stats"]["bytes_from_tools"])

    def test_a_failing_section_is_named_not_hidden(self):
        r = run(core.load_program("weekly-status"), FakeTools(pm_answers(fail="health")))
        self.assertTrue(r["success"], r)
        self.assertEqual(r["result"]["headline"]["health"], "unknown")
        self.assertEqual(r["result"]["errors"], ["health: health broke"])

    def test_hermes_error_shapes_count_as_failures(self):
        answers = pm_answers()
        answers[("project_manager", "health")] = {"error": "pre_tool_call plugin 'x' timed out or is still running"}
        t = FakeTools(answers)
        r = core.run_program(core.load_program("weekly-status"),
                             dispatch=lambda n, a: ("not json" if a["action"] == "report" else t(n, a)))
        self.assertTrue(r["success"], r)
        h = r["result"]["headline"]
        self.assertEqual(h["failed_sections"], 2)
        self.assertEqual(h["health"], "unknown")
        self.assertIsNone(h["tickets_moved"], "a failed report is unknown, not zero tickets")
        self.assertEqual(h["stale"], 3)
        self.assertFalse(h["open_risk_review"])
        self.assertTrue(any("still running" in e for e in r["result"]["errors"]))

    def test_on_demand_passes_days(self):
        t = FakeTools(pm_answers())
        run(core.load_program("weekly-status"), t, args={"period": "on_demand", "days": 3, "include_text": False})
        self.assertEqual(t.calls[0][1], {"action": "report", "period": "on_demand", "days": 3})


class Ctx:
    def __init__(self):
        self.tools, self.skills = {}, {}

    def register_tool(self, name, toolset, schema, handler, check_fn, emoji=""):
        self.tools[name] = (schema, handler, check_fn)

    def register_skill(self, name, path, description=""):
        self.skills[name] = Path(path)


class Registration(unittest.TestCase):
    def setUp(self):
        self.plugin = importlib.import_module("__init__")
        self.ctx = Ctx()
        self.plugin.register(self.ctx)
        self.handle = self.ctx.tools["run_program"][1]

    def test_registers_tool_and_skill(self):
        schema = self.ctx.tools["run_program"][0]
        self.assertEqual(schema["name"], "run_program")
        self.assertTrue(self.ctx.skills["ptc"].is_file())
        yaml = (HERE / "plugin.yaml").read_text()
        self.assertIn("  - run_program", yaml)

    def test_without_a_known_grant_nothing_runs(self):
        # Hermes gives plugin handlers no enabled_tools; with no fallback either, refuse.
        with mock.patch.object(self.plugin, "_session_tools", lambda kw: None):
            out = json.loads(self.handle({"action": "run", "program": "return 1"}, task_id="t"))
        self.assertFalse(out["success"])
        self.assertIn("cannot be determined", out["error"])

    def test_grant_falls_back_like_execute_code(self):
        fake = type(sys)("tools.schemas")
        fake._last_resolved_tool_names = ["intel", "run_program"]
        pkg = type(sys)("tools")
        pkg.schemas = fake
        with mock.patch.dict(sys.modules, {"tools": pkg, "tools.schemas": fake}):
            self.assertEqual(self.plugin._session_tools({}), ["intel", "run_program"])
            self.assertEqual(self.plugin._session_tools({"enabled_tools": ["web_search"]}), ["web_search"])

    def test_missing_hermes_dispatch_fails_closed(self):
        with mock.patch.object(self.plugin, "_session_tools", lambda kw: ["read_file"]), \
                mock.patch.dict(sys.modules, {"tools": None}):
            out = json.loads(self.handle({"action": "run", "program": "return 1"}))
        self.assertFalse(out["success"])
        self.assertIn("refusing rather than bypassing", out["error"])

    def test_timeout_stays_under_hermes_deadline(self):
        self.assertLess(self.plugin.MAX_TIMEOUT, 420)
        out = json.loads(self.handle({"action": "run", "program": "return 1", "timeout": 600}))
        self.assertIn("timeout", out["error"])

    def test_list_respects_the_session_grant(self):
        out = json.loads(self.handle({"action": "list"}, enabled_tools=["intel", "terminal"]))
        self.assertEqual(sorted(out["callable_tools"]), ["intel"])
        self.assertIn("weekly-status", [p["name"] for p in out["programs"]])

    def test_argument_errors(self):
        for params, why in [({"action": "run"}, "exactly one"),
                            ({"action": "run", "program": "return 1", "name": "weekly-status"}, "exactly one"),
                            ({"action": "run", "name": "nope"}, "no saved program"),
                            ({"action": "run", "program": "return 1", "timeout": 1}, "timeout"),
                            ({"action": "delete"}, "run or list")]:
            with self.subTest(params=params):
                self.assertIn(why, json.loads(self.handle(params))["error"])

    def test_hermes_dispatch_is_serial(self):
        # Concurrent handle_function_call calls trip Hermes's single-flight pre_tool_call hooks.
        seen = {}
        with mock.patch.object(self.plugin, "_session_tools", lambda kw: ["read_file"]), \
                mock.patch.object(self.plugin, "_dispatcher", lambda kw, en: FakeTools()), \
                mock.patch.object(self.plugin.ptc_core, "run_program",
                               lambda *a, **kw: seen.update(kw) or {"success": True, "result": 1}):
            self.handle({"action": "run", "program": "return 1"})
        self.assertEqual(seen["concurrency"], 1)

    @unittest.skipUnless(core.node_bin(), "node is not installed")
    def test_run_and_save_only_on_success(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HERMES_HOME": home}), \
                mock.patch.object(self.plugin, "_session_tools", lambda kw: ["read_file"]), \
                mock.patch.object(self.plugin, "_dispatcher", lambda kw, en: FakeTools()):
            bad = json.loads(self.handle({"action": "run", "program": "throw new Error('x')",
                                          "save_as": "never", "description": "d"}))
            self.assertFalse(bad["success"])
            self.assertFalse((Path(home) / "ptc-programs" / "never.js").exists())
            ok = json.loads(self.handle({"action": "run", "program": "return (await tools.read_file({path:'a'})).result",
                                         "save_as": "read-a", "description": "read a"}))
            self.assertTrue(ok["success"], ok)
            self.assertEqual(ok["result"], {"echo": {"path": "a"}})
            self.assertTrue(Path(ok["saved"]).is_file())
            again = json.loads(self.handle({"action": "run", "name": "read-a"}))
            self.assertEqual(again["result"], ok["result"])


if __name__ == "__main__":
    unittest.main()
