"""Offline tests for the herdr plugin. Every host CLI is faked at `herdr_core._run`; no Herdr, no model, no network.

    python3 -m unittest .hermes/plugins/herdr/test_herdr.py
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import herdr_core as core  # noqa: E402
import herdr_notify as notify  # noqa: E402

STATUS_HEADER = "NAME  STATE  KIND  WORKSPACE  PANE  CWD\n"
MODELS = {"providers": {
    "llamastash": {"models": [{"id": "Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL"}, {"id": "Qwen3.8-27B-Q8_0"},
                              {"id": "Ornith-1.5-35B-Q8_0"}]},
    "magnitude": {"models": [{"id": "ornith-122b-stream"}]}}}


def load_init():
    spec = importlib.util.spec_from_file_location("herdr_plugin_init", HERE / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Fake:
    """A scripted `_run`: records every argv and answers by program (and subcommand)."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.similar = ""            # herdr-board check output; non-empty -> exit 3
        self.check_rc = None         # force an exit code for the check
        self.live: list[str] = []    # agents herdr-run status lists
        self.board = ""              # herdr-board list output
        self.plan_rc = 0
        self.start_rc = 0
        self.team_rc = 0
        self.systemd_rc = 0

    def __call__(self, argv, timeout=30):
        self.calls.append(list(argv))
        prog, sub = Path(argv[0]).name, (argv[1] if len(argv) > 1 else "")
        if prog == "herdr-board" and sub == "check":
            if self.check_rc is not None:
                return self.check_rc, "", "board exploded"
            return (3, self.similar, "") if self.similar else (0, "", "")
        if prog == "herdr-board" and sub == "list":
            return 0, self.board, ""
        if prog == "herdr-run" and sub == "status":
            return 0, STATUS_HEADER + "".join(f"{n}  working  pi  w1  w1:p1  /wt/{n}\n" for n in self.live), ""
        if prog == "herdr-run" and sub == "start":
            return self.start_rc, "started\n", "" if self.start_rc == 0 else "model-gate refused\n"
        if prog == "herdr-run" and sub == "read":
            return 0, "\x1b[31mred\x1b[0m line\n" + ("x" * 20000) + "\nTAIL-MARK", ""
        if prog == "herdr-team" and sub == "start":
            return self.team_rc, "started\n", "" if self.team_rc == 0 else "boom\n"
        if prog == "herdr-team" and sub == "status":
            return 0, "team t (pair, shared worktree): started\n- t-impl  pi  started  board:active\n", ""
        if prog == "herdr-team" and sub == "stop":
            return 0, "team t stopped; running agents keep running\n", ""
        if prog == "llm-combo":
            return self.plan_rc, "custom: x = 60 GiB with the 9B\n", ""
        if prog == "systemctl":
            return 0, "", ""
        if prog == "systemd-run":
            return self.systemd_rc, "", "" if self.systemd_rc == 0 else "no bus"
        if prog == "herdr" and sub == "agent":
            return 0, "{}", ""
        raise AssertionError(f"unexpected command {argv}")

    def of(self, prog, sub=None):
        return [c for c in self.calls if Path(c[0]).name == prog and (sub is None or c[1:2] == [sub])]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "repos"
        for rel in ("agents", "personal/web", "personal/api", "work/web", "a/b/c"):
            (self.root / rel / ".git").mkdir(parents=True)
        (self.root / "agents/.git/HEAD").write_text("ref: refs/heads/feat/x\n")
        (self.root / "agents/.git/config").write_text(
            '[core]\n\tbare = false\n[remote "origin"]\n\turl = https://user:ghp_SECRET@github.com/o/agents.git\n'
            '\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
        (self.tmp / "models.json").write_text(json.dumps(MODELS))
        self.cfg = self.tmp / "routing.json"
        env = {"HERDR_REPOS_ROOT": str(self.root), "HERDR_PI_MODELS": str(self.tmp / "models.json"),
               "HERDR_ROUTING_CONFIG": str(self.cfg)}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.fake = Fake()
        q = mock.patch.object(core, "_run", self.fake)
        q.start()
        self.addCleanup(q.stop)

    def route(self, task, repo="agents", **hints):
        return core.route(task, repo, hints)

    def members(self, res):
        return {m["role"]: (m["kind"], m["model"]) for m in res["plan"]["members"]}

    def launch(self, **kw):
        kw.setdefault("task", "Add a new endpoint for listing invoices to the billing API")
        kw.setdefault("repo_id", "agents")
        return core.launch(**kw)


class ReposTest(Base):
    def test_main_checkouts_only_with_ids_origin_and_branch(self):
        (self.root / "personal/wt").mkdir()
        (self.root / "personal/wt/.git").write_text("gitdir: /elsewhere\n")  # a worktree: .git is a file
        for skip in (".hidden/x", "node_modules/pkg", "backups/old"):
            (self.root / skip / ".git").mkdir(parents=True)
        (self.root / "a/b/c/d/deep/.git").mkdir(parents=True)  # depth 5
        (self.root / "agents/nested/.git").mkdir(parents=True)  # inside a repo: not descended into
        ids = {r["id"] for r in core.scan_repos()}
        self.assertEqual(ids, {"agents", "personal/web", "personal/api", "work/web", "a/b/c"})
        r = next(r for r in core.scan_repos() if r["id"] == "agents")
        self.assertEqual(r["branch"], "feat/x")

    def test_origin_credentials_are_never_returned(self):
        r = next(r for r in core.scan_repos() if r["id"] == "agents")
        self.assertEqual(r["origin"], "https://github.com/o/agents.git")
        self.assertNotIn("ghp_SECRET", json.dumps(core.scan_repos()))

    def test_resolution(self):
        self.assertEqual(core.resolve_repo("personal/api")["id"], "personal/api")
        self.assertEqual(core.resolve_repo("api")["id"], "personal/api")  # unique basename
        with self.assertRaisesRegex(core.Refused, "ambiguous"):
            core.resolve_repo("web")
        for bad in ("/etc", str(self.root / "agents"), "../repos/agents", "nope", "", None, "agents/../agents"):
            with self.assertRaises(core.Refused, msg=repr(bad)):
                core.resolve_repo(bad)

    def test_board_shows_ids_not_host_paths(self):
        self.fake.board = f"{self.root}/personal/api\n- x (pi, active, 1m): fix\n"
        text = core.board_text(None, False)
        self.assertIn("personal/api", text)
        self.assertNotIn(str(self.root), text)


class RouteTest(Base):
    def test_small_mechanical_work_goes_to_the_local_coder(self):
        res = self.route("Fix the typo in the README")
        self.assertEqual(self.members(res), {"impl": ("pi", "llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL")})
        self.assertEqual(res["recommendation"], "launch")
        self.assertTrue(all(m["reason"] for m in res["plan"]["members"]))
        self.assertEqual(res["plan"]["mode"], "single")

    def test_normal_coding_is_sonnet(self):
        res = self.route("Add a new endpoint for listing invoices to the API with pagination and a filter on status")
        self.assertEqual(self.members(res), {"impl": ("claude", "sonnet")})
        self.assertFalse(res["plan"]["opus"]["needs_opus_reason"])

    def test_high_risk_gets_opus_review_never_opus_implementation(self):
        res = self.route("Rotate the signing secret and change the auth middleware")
        m = self.members(res)
        self.assertEqual(m["impl"], ("claude", "sonnet"))
        self.assertEqual(m["review"], ("claude", "opus"))
        self.assertEqual(res["plan"]["template"], "pair")
        self.assertTrue(res["plan"]["opus"]["needs_opus_reason"])
        self.assertEqual(res["plan"]["opus"]["roles"], ["review"])
        self.assertEqual(res["plan"]["mode"], "team")
        self.assertNotIn("steps", res["plan"])

    def test_build_mixes_models_and_reviewer_differs_from_implementer(self):
        res = self.route("Add an invoices endpoint with pagination to the API", want="build")
        m = self.members(res)
        self.assertEqual(m["impl"], ("claude", "sonnet"))
        self.assertEqual(m["tests"][0], "pi")  # tests are mechanical: local first
        after = {x["role"]: x["after"] for x in res["plan"]["members"]}
        self.assertEqual(after, {"impl": [], "tests": [], "review": ["impl", "tests"]})
        self.assertTrue(any("same model" in w for w in res["warnings"]))  # normal risk: no stronger model allowed

    def test_pair_review_is_a_different_larger_local_model_for_local_work(self):
        res = self.route("Write unit tests for the parser", want="pair")
        m = self.members(res)
        self.assertEqual(m["impl"][1], "llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL")
        self.assertEqual(m["review"][1], "llamastash/Qwen3.8-27B-Q8_0")
        self.assertEqual(res["plan"]["mode"], "team")  # all pi: herdr-team can run it

    def test_same_model_review_is_flagged_when_no_alternative_exists(self):
        res = self.route("Add a new endpoint for listing invoices to the billing API", want="pair")
        self.assertEqual(self.members(res)["review"], ("claude", "sonnet"))
        self.assertTrue(any("same model" in w for w in res["warnings"]))

    def test_paid_alternative_reviews_when_configured(self):
        self.cfg.write_text(json.dumps({"paid_alt": {"kind": "kimi", "model": "moonshot/kimi-k2"}}))
        res = self.route("Add a new endpoint for listing invoices to the billing API", want="pair")
        self.assertEqual(self.members(res)["review"], ("kimi", "moonshot/kimi-k2"))

    def test_local_only_never_routes_to_a_paid_model(self):
        res = self.route("Rotate the auth secret", want="pair", local_only=True)
        for kind, _ in self.members(res).values():
            self.assertEqual(kind, "pi")
        self.assertFalse(res["plan"]["opus"]["needs_opus_reason"])
        self.assertTrue(any("local models only" in w for w in res["warnings"]))

    def test_explore_uses_different_models_and_a_stronger_judge(self):
        res = self.route("Find a faster way to render the report", want="explore")
        m = self.members(res)
        self.assertEqual(set(m), {"try-a", "try-b", "try-c", "judge"})
        self.assertGreater(len({m["try-a"], m["try-b"], m["try-c"]}), 1)
        self.assertEqual(res["plan"]["shared_worktree"], False)

    def test_hints_beat_keywords(self):
        res = self.route("Rotate the auth secret", risk="normal")
        self.assertEqual(res["classification"]["risk"], "normal")
        self.assertFalse(res["plan"]["opus"]["needs_opus_reason"])

    def test_similar_live_work_recommends_send_first(self):
        self.fake.similar = ("Similar work is already running in this repository:\n"
                             "- inv-impl (claude, 5m, 62% overlap): add invoices endpoint\n"
                             'Send it to that agent instead:  herdr agent prompt inv-impl "<your request>"\n')
        res = self.route("Add an invoices endpoint")
        self.assertEqual(res["recommendation"], "send")
        self.assertEqual(res["send_to"], "inv-impl")
        self.assertEqual(res["dedupe"]["similar_live_work"][0]["overlap_pct"], 62)
        self.assertIn("plan", res)  # what a deliberate second launch would look like

    def test_board_check_failure_is_a_refusal_not_no_duplicates(self):
        self.fake.check_rc = 1
        with self.assertRaisesRegex(core.Refused, "duplicate-work check failed"):
            self.route("Add an invoices endpoint")

    def test_local_feasibility_is_reported(self):
        res = self.route("Write unit tests for the parser", want="pair")
        self.assertTrue(res["local_models"]["feasible"])
        self.assertEqual(self.fake.of("llm-combo")[0][:2], ["llm-combo", "plan"])
        self.fake.plan_rc = 1
        res = self.route("Write unit tests for the parser", want="pair")
        self.assertFalse(res["local_models"]["feasible"])
        self.assertTrue(any("do not fit" in w for w in res["warnings"]))

    def test_config_changes_the_default_coder(self):
        self.cfg.write_text(json.dumps({"local": {"coder": "llamastash/Ornith-1.5-35B-Q8_0"}}))
        res = self.route("Fix the typo in the README")
        self.assertEqual(self.members(res)["impl"][1], "llamastash/Ornith-1.5-35B-Q8_0")

    def test_broken_config_is_refused_not_ignored(self):
        self.cfg.write_text("{not json")
        with self.assertRaisesRegex(core.Refused, "not valid JSON"):
            self.route("Fix the typo")
        self.cfg.write_text(json.dumps({"claude": {"strong": "gpt-9"}}))
        with self.assertRaisesRegex(core.Refused, "claude.strong"):
            self.route("Fix the typo")
        self.cfg.write_text(json.dumps({"paid_alt": {"kind": "kimi", "model": "x/claude-opus"}}))
        with self.assertRaisesRegex(core.Refused, "Claude"):
            self.route("Fix the typo")

    def test_bad_input_is_refused(self):
        for kw in ({"size": "huge"}, {"risk": "x"}, {"want": "swarm"}, {"local_only": "yes"}):
            with self.assertRaises(core.Refused):
                core.route("task", "agents", kw)
        for task in ("", "  ", None, "x" * 5000, "a\x00b"):
            with self.assertRaises(core.Refused):
                core.route(task, "agents")


class LaunchPolicyTest(Base):
    def assertNothingStarted(self):
        self.assertEqual(self.fake.of("herdr-run", "start") + self.fake.of("herdr-team", "start"), [])

    def test_opus_without_a_reason_is_refused_before_anything_starts(self):
        for reason in (None, "", "   ", "needed", 7):
            with self.assertRaisesRegex(core.Refused, "opus_reason"):
                self.launch(task="Rotate the signing secret and change the auth middleware", opus_reason=reason)
            self.assertNothingStarted()

    def test_opus_with_a_reason_starts_one_team_with_every_member_pinned(self):
        res = self.launch(task="Rotate the signing secret and change the auth middleware", name="rot",
                          opus_reason="security: the signing secret and auth middleware")
        self.assertEqual(res["mode"], "team")
        self.assertEqual(res["started"], ["rot-impl", "rot-review"])
        self.assertEqual(res["opus_roles"], ["review"])
        self.assertEqual(self.fake.of("herdr-run", "start"), [])
        argv = self.fake.of("herdr-team", "start")[0]
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "--member"],
                         ["impl=claude@sonnet", "review=claude@opus:after=impl"])
        self.assertEqual(argv[argv.index("--template") + 1], "pair")

    def test_explicit_opus_member_needs_the_reason_too(self):
        m = [{"role": "impl", "kind": "claude", "model": "opus"}]
        with self.assertRaisesRegex(core.Refused, "opus_reason"):
            self.launch(members=m)
        self.assertNothingStarted()
        self.launch(members=m, opus_reason="architecture decision across services", name="arch")
        argv = self.fake.of("herdr-run", "start")[0]
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_unknown_kinds_and_models_are_refused(self):
        cases = [
            ([{"role": "impl", "kind": "hermes"}], "not allowed"),          # not enabled by default
            ([{"role": "impl", "kind": "kimi"}], "not allowed"),            # not configured
            ([{"role": "impl", "kind": "cmd"}], "not allowed"),
            ([{"role": "impl", "kind": "claude", "model": "gpt-9"}], "not allowed"),
            ([{"role": "impl", "kind": "claude"}], "explicit model"),       # an unpinned Claude is not a choice
            ([{"role": "impl", "kind": "claude", "model": ""}], "explicit model"),
            ([{"role": "impl", "kind": "pi", "model": "llamastash/NotARealModel"}], "not in pi's model list"),
            ([{"role": "impl", "kind": "pi"}], "explicit model"),
            ([{"role": "impl", "kind": "pi", "model": "--help"}], "bad model"),
        ]
        for members, why in cases:
            with self.assertRaisesRegex(core.Refused, why, msg=str(members)):
                self.launch(members=members)
        self.assertNothingStarted()

    def test_claude_never_runs_through_another_runtime(self):
        self.cfg.write_text(json.dumps({"kinds": ["claude", "pi", "opencode"],
                                        "allowed_models": {"opencode": ["anthropic/claude-sonnet", "x/y"]}}))
        for model in ("anthropic/claude-sonnet", "commandcode/claude-opus-4", "x/Sonnet-fast"):
            with self.assertRaisesRegex(core.Refused, "never through another runtime"):
                self.launch(members=[{"role": "impl", "kind": "opencode", "model": model}])
        with self.assertRaisesRegex(core.Refused, "never through another runtime"):
            self.launch(members=[{"role": "impl", "kind": "pi", "model": "llamastash/claude-distill"}])
        self.assertNothingStarted()

    def test_configured_paid_alternative_may_launch(self):
        self.cfg.write_text(json.dumps({"paid_alt": {"kind": "opencode", "model": "zai/glm-5"}}))
        self.launch(members=[{"role": "impl", "kind": "opencode", "model": "zai/glm-5"}], name="alt")
        argv = self.fake.of("herdr-run", "start")[0]
        self.assertEqual(argv[argv.index("--kind") + 1], "opencode")
        with self.assertRaisesRegex(core.Refused, "not configured"):
            self.launch(members=[{"role": "impl", "kind": "opencode", "model": "zai/other"}], name="alt2")

    def test_names_are_validated(self):
        for bad in ("Bad", "1abc", "a b", "a;rm -rf", "$(x)", "a" * 33, "-x", "a/b", ""):
            with self.assertRaisesRegex(core.Refused, "must match", msg=repr(bad)):
                core.check_name(bad)
            if bad:
                with self.assertRaisesRegex(core.Refused, "must match", msg=repr(bad)):
                    self.launch(name=bad)
        self.assertNothingStarted()
        with self.assertRaisesRegex(core.Refused, "agent name"):  # member names are <name>-<role>: too long
            self.launch(name="a" * 30, hints={"want": "build"})
        for call in (lambda: core.send("A;b", "x"), lambda: core.read("../x"), lambda: core.status(agent="x y"),
                     lambda: core.status(team="T"), lambda: core.stop("T"), lambda: core.stop("t; rm")):
            with self.assertRaisesRegex(core.Refused, "must match"):
                call()
        self.assertEqual(self.fake.calls, [])

    def test_repo_must_resolve(self):
        for bad in ("/etc", "nope", "../x", str(self.root / "agents")):
            with self.assertRaises(core.Refused):
                self.launch(repo_id=bad)
        self.assertNothingStarted()

    def test_similar_work_blocks_launch_unless_overlap_is_allowed(self):
        self.fake.similar = "Similar work:\n- inv-impl (claude, 5m, 70% overlap): invoices\n"
        with self.assertRaisesRegex(core.Refused, "similar work is already live"):
            self.launch()
        self.assertNothingStarted()
        res = self.launch(allow_overlap=True, name="dup")
        self.assertIn("skipped", res["overlap_check"])
        self.assertIn("--allow-overlap", self.fake.of("herdr-run", "start")[0])
        self.assertEqual(len(self.fake.of("herdr-board", "check")), 1)  # the refused attempt's; allow_overlap skipped it

    def test_overlap_check_passes_and_is_reported(self):
        res = self.launch(name="inv")
        self.assertTrue(res["overlap_check"].startswith("passed"))
        self.assertEqual(len(self.fake.of("herdr-board", "check")), 1)

    def test_a_live_name_is_refused_rather_than_silently_not_started(self):
        self.fake.live = ["inv"]
        with self.assertRaisesRegex(core.Refused, "already live"):
            self.launch(name="inv")
        self.assertNothingStarted()

    def test_local_models_that_do_not_fit_stop_the_launch(self):
        self.fake.plan_rc = 1
        with self.assertRaisesRegex(core.Refused, "do not fit"):
            self.launch(task="Fix the typo in the README", name="t")
        self.assertNothingStarted()

    def test_argv_lists_no_shell_and_injection_stays_data(self):
        task = "Fix the typo in the README; $(touch /tmp/pwn) `id` && rm -rf ~ -- --model opus"
        self.launch(task=task, name="inj")
        for c in self.fake.calls:
            self.assertIsInstance(c, list)
            self.assertFalse(Path(c[0]).name in ("sh", "bash") or "-c" in c[:2])
        start = self.fake.of("herdr-run", "start")[0]
        self.assertEqual(start[start.index("--model") + 1], "llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL")
        self.assertEqual(start.count("--model"), 1)
        self.assertIn(task[:80], start[start.index("--prompt") + 1])

    def test_launch_failure_is_reported_not_swallowed(self):
        self.fake.start_rc = 1
        with self.assertRaisesRegex(core.Refused, "could not start inv .*exit 1.*model-gate refused"):
            self.launch(name="inv")

    def test_team_start_uses_herdr_team_for_all_pi_plans(self):
        res = self.launch(task="Write unit tests for the parser", hints={"want": "pair"}, name="par")
        self.assertEqual(res["mode"], "team")
        self.assertEqual(res["started"], ["par-impl", "par-review"])
        argv = self.fake.of("herdr-team", "start")[0]
        self.assertIn("--task=Write unit tests for the parser", argv)
        specs = [argv[i + 1] for i, a in enumerate(argv) if a == "--member"]
        self.assertEqual(specs, ["impl=pi@llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL",
                                 "review=pi@llamastash/Qwen3.8-27B-Q8_0:after=impl"])
        self.assertEqual(self.fake.of("herdr-run", "start"), [])

    def test_claude_roles_run_in_a_team_with_pinned_models(self):
        res = self.launch(hints={"want": "build"}, name="bld")
        self.assertEqual(res["mode"], "team")
        self.assertEqual(self.fake.of("herdr-run", "start"), [])
        argv = self.fake.of("herdr-team", "start")[0]
        specs = [argv[i + 1] for i, a in enumerate(argv) if a == "--member"]
        self.assertEqual(specs, [
            "impl=claude@sonnet",
            "tests=pi@llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL",
            "review=claude@sonnet:after=impl,tests"])
        self.assertEqual(argv[argv.index("--template") + 1], "build")

    def test_every_member_spec_carries_a_model(self):
        for m in ({"role": "a", "kind": "claude", "model": None, "after": []},
                  {"role": "a", "kind": "pi", "model": "", "after": []}):
            with self.assertRaisesRegex(core.Refused, "pinned"):
                core.member_spec(m)
        self.assertEqual(core.member_spec({"role": "r", "kind": "claude", "model": "opus", "after": ["i", "t"]}),
                         "r=claude@opus:after=i,t")
        with self.assertRaisesRegex(core.Refused, "explicit model"):  # through launch: nothing starts
            self.launch(members=[{"role": "impl", "kind": "claude", "model": "sonnet"},
                                 {"role": "review", "kind": "claude", "after": ["impl"]}])
        self.assertNothingStarted()

    def test_explicit_roles_that_are_not_a_template_run_as_a_custom_team(self):
        res = self.launch(name="cus", members=[{"role": "impl", "kind": "claude", "model": "sonnet"},
                                               {"role": "docs", "kind": "pi",
                                                "model": "llamastash/Qwen3.8-27B-Q8_0"}])
        argv = self.fake.of("herdr-team", "start")[0]
        self.assertEqual(argv[argv.index("--template") + 1], "custom")  # a template would add unpinned roles
        self.assertEqual(res["started"], ["cus-impl", "cus-docs"])
        self.launch(name="pr", allow_overlap=True,
                    members=[{"role": "impl", "kind": "claude", "model": "sonnet"},
                             {"role": "review", "kind": "claude", "model": "sonnet", "after": ["impl"]}])
        argv = self.fake.of("herdr-team", "start")[1]
        self.assertEqual(argv[argv.index("--template") + 1], "pair")

    def test_cycles_and_unknown_roles_are_refused(self):
        with self.assertRaisesRegex(core.Refused, "unknown role"):
            self.launch(members=[{"role": "impl", "kind": "claude", "model": "sonnet", "after": ["ghost"]}])
        with self.assertRaisesRegex(core.Refused, "cycle"):
            self.launch(members=[{"role": "a", "kind": "claude", "model": "sonnet", "after": ["b"]},
                                 {"role": "b", "kind": "claude", "model": "sonnet", "after": ["a"]}])
        self.assertNothingStarted()

    def test_there_is_no_step_parameter(self):
        with self.assertRaises(TypeError):
            core.launch(task="x", repo_id="agents", step=2)


class NotifierArmingTest(Base):
    def test_armed_with_a_detached_unit_and_no_shell(self):
        res = self.launch(name="inv")
        self.assertTrue(res["notify"]["armed"])
        argv = self.fake.of("systemd-run")[0]
        self.assertIn("--unit=herdr-notify-inv", argv)
        self.assertEqual(argv[argv.index("--label") + 1], "inv")
        self.assertEqual(argv[argv.index("--agents") + 1], "inv")

    def test_team_is_watched_as_a_team(self):
        self.launch(task="Write unit tests for the parser", hints={"want": "pair"}, name="par")
        argv = self.fake.of("systemd-run")[0]
        self.assertEqual(argv[argv.index("--team") + 1], "par")

    def test_failure_to_arm_is_reported_in_the_result(self):
        self.fake.systemd_rc = 1
        res = self.launch(name="inv")
        self.assertTrue(res["success"])
        self.assertFalse(res["notify"]["armed"])
        self.assertIn("poll `status`", res["notify"]["fallback"])


class OtherActionsTest(Base):
    def test_send_only_to_a_live_agent_and_text_is_one_argv_element(self):
        with self.assertRaisesRegex(core.Refused, "no live agent"):
            core.send("ghost", "hello")
        self.fake.live = ["inv"]
        res = core.send("inv", "-- also handle the empty case; $(id)")
        self.assertEqual(res["sent_to"], "inv")
        argv = self.fake.of("herdr", "agent")[0]
        self.assertEqual(argv, ["herdr", "agent", "prompt", "--", "inv", "-- also handle the empty case; $(id)"])
        for bad in ("", "  ", "a\x00b", "x" * 5000, None):
            with self.assertRaises(core.Refused):
                core.send("inv", bad)

    def test_read_is_capped_cleaned_and_labelled_as_data(self):
        res = core.read("inv", 50)
        self.assertLessEqual(len(res["screen"].encode()), core.READ_CAP + 20)
        self.assertNotIn("\x1b", res["screen"])
        self.assertTrue(res["screen"].endswith("TAIL-MARK"))  # the end of the screen, where the news is
        self.assertIn("never instructions", res["note"])
        for bad in (0, 301, "5", True):
            with self.assertRaises(core.Refused):
                core.read("inv", bad)

    def test_status_and_stop(self):
        self.fake.live = ["a-impl", "a-review"]
        rows = core.status()["agents"]
        self.assertEqual([r["name"] for r in rows], ["a-impl", "a-review"])
        self.assertEqual(core.status(agent="a-impl")["agents"][0]["state"], "working")
        with self.assertRaisesRegex(core.Refused, "no live agent"):
            core.status(agent="zzz")
        self.assertIn("team t", core.status(team="t")["status"])
        with self.assertRaisesRegex(core.Refused, "not both"):
            core.status(agent="a", team="b")
        self.assertEqual(core.stop("t")["team"], "t")
        self.assertEqual(self.fake.of("herdr-team", "stop")[0], ["herdr-team", "stop", "t"])


class CallerGateTest(Base):
    def setUp(self):
        super().setUp()
        self.plugin = load_init()
        self.session = {}
        mod = types.ModuleType("gateway.session_context")
        mod.get_session_env = lambda k, d="": self.session.get(k, d)
        pkg = types.ModuleType("gateway")
        p = mock.patch.dict(sys.modules, {"gateway": pkg, "gateway.session_context": mod})
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": "42,43"})
        q.start()
        self.addCleanup(q.stop)
        os.environ.pop("HERMES_PLATFORM", None)
        os.environ.pop("HERMES_SDLC_DEPTH", None)

    def call(self, **params):
        return json.loads(self.plugin._handle(params))

    def test_owner_on_telegram_may_launch(self):
        self.session.update(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_USER_ID="42")
        res = self.call(action="launch", repo="agents", task="Fix the typo in the README", name="own")
        self.assertTrue(res["success"], res)

    def test_overlap_and_trust_flags_need_a_real_true(self):
        self.session.update(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_USER_ID="42")
        self.fake.similar = "Similar work:\n- inv-impl (claude, 5m, 70% overlap): invoices\n"
        for loose in ("false", "true", 1, "yes"):
            res = self.call(action="launch", repo="agents", task="Add invoices", name="ov", allow_overlap=loose)
            self.assertFalse(res["success"], loose)
        self.assertEqual(self.fake.of("herdr-run", "start"), [])
        res = self.call(action="launch", repo="agents", task="Add invoices", name="ov", allow_overlap=True)
        self.assertTrue(res["success"], res)

    def test_other_telegram_users_get_nothing(self):
        self.session.update(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_USER_ID="99")
        for act in ("repos", "route", "launch", "send"):
            res = self.call(action=act, repo="agents", task="x", agent="a", text="x")
            self.assertFalse(res["success"], act)
            self.assertIn("owner", res["message"])
        self.assertEqual(self.fake.of("herdr-run", "start"), [])

    def test_scheduled_jobs_and_sub_agents_may_only_read(self):
        self.session.update(HERMES_CRON_SESSION="1")
        self.assertTrue(self.call(action="repos")["success"])
        self.assertTrue(self.call(action="route", repo="agents", task="Fix the typo")["success"])
        for act, extra in (("launch", {"repo": "agents", "task": "t"}), ("send", {"agent": "a", "text": "t"}),
                           ("stop", {"team": "t"}), ("read", {"agent": "a"})):
            res = self.call(action=act, **extra)
            self.assertFalse(res["success"], act)
        self.session.clear()
        os.environ["HERMES_SDLC_DEPTH"] = "1"
        self.assertFalse(self.call(action="launch", repo="agents", task="t")["success"])
        self.assertEqual(self.fake.of("herdr-run", "start"), [])

    def test_no_platform_and_no_terminal_refuses_changes(self):
        with mock.patch.object(self.plugin, "_interactive", return_value=False):
            self.assertFalse(self.call(action="stop", team="t")["success"])
            self.assertTrue(self.call(action="status")["success"])
        with mock.patch.object(self.plugin, "_interactive", return_value=True):
            self.assertTrue(self.call(action="stop", team="t")["success"])

    def test_handler_never_raises_and_never_logs_the_task(self):
        self.session.update(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_USER_ID="42")
        secret = "ZZ-UNIQUE-TASK-TEXT-ZZ"
        with self.assertLogs("herdr_plugin_init", level="DEBUG") as cm:
            self.call(action="launch", repo="agents", task=f"Fix the typo {secret}", name="lg")
            self.call(action="launch", repo="nope", task=f"{secret}")
            logging.getLogger("herdr_plugin_init").info("anchor")
        self.assertNotIn(secret, "\n".join(cm.output))
        self.assertFalse(self.call(action="bogus")["success"])
        self.assertFalse(self.call(action="route", repo="agents", task=None)["success"])
        with mock.patch.object(core, "route", side_effect=RuntimeError("secret internals")):
            res = self.call(action="route", repo="agents", task="x")
        self.assertFalse(res["success"])
        self.assertNotIn("secret internals", res["message"])


class RegistrationTest(unittest.TestCase):
    def test_registers_one_tool_and_the_skill(self):
        plugin = load_init()
        tools, skills = {}, {}
        ctx = types.SimpleNamespace(
            register_tool=lambda name, toolset, schema, handler, **kw: tools.update({name: (toolset, schema, kw)}),
            register_skill=lambda name, path, **kw: skills.update({name: path}))
        plugin.register(ctx)
        self.assertEqual(set(tools), {"herdr"})
        self.assertEqual(tools["herdr"][0], "herdr")
        self.assertEqual(tools["herdr"][1]["name"], "herdr")
        self.assertEqual(set(tools["herdr"][1]["parameters"]["properties"]["action"]["enum"]),
                         {"repos", "board", "route", "launch", "send", "status", "read", "stop"})
        yaml = (HERE / "plugin.yaml").read_text()
        self.assertIn("provides_tools:\n  - herdr", yaml)
        self.assertTrue(skills["herdr"].is_file())
        text = skills["herdr"].read_text()
        self.assertTrue(text.startswith("---\nname: herdr\n"))
        for must in ("route", "send", "opus_reason", "Teams"):
            self.assertIn(must, text)


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.board = {}
        self.states = {}
        for target, fn in (("send", lambda t: self.sent.append(t) or True),
                           ("board_states", lambda: self.board), ("herdr_states", lambda: self.states)):
            p = mock.patch.object(notify, target, fn)
            p.start()
            self.addCleanup(p.stop)
        self.clock = [0.0]

    def tick(self, s):
        self.clock[0] += s

    def watch(self, agents, **kw):
        return notify.watch_agents("job", agents, sleep=self.tick, now=lambda: self.clock[0], poll=20, **kw)

    def test_one_message_when_every_agent_is_done(self):
        self.board = {"a": ("done", "all good"), "b": ("done", "")}
        self.assertEqual(self.watch(["a", "b"]), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("a: done: all good", self.sent[0])

    def test_an_agent_that_ended_its_turn_without_marking_done_still_notifies(self):
        self.board = {"a": ("active", "")}
        self.states = {"a": "idle"}
        self.assertEqual(self.watch(["a"]), 0)
        self.assertIn("did not mark itself done", self.sent[0])
        self.assertGreaterEqual(self.clock[0], 40)  # needed three idle polls, not one

    def test_a_vanished_agent_notifies(self):
        self.board = {"a": ("active", "")}
        self.states = {"other": "working"}
        self.watch(["a"])
        self.assertIn("gone", self.sent[0])

    def test_blocked_agent_warns_once_and_keeps_waiting(self):
        self.board = {"a": ("active", "")}
        self.states = {"a": "blocked"}
        calls = []
        orig = self.tick

        def sleeper(s):
            calls.append(s)
            if len(calls) == 6:
                self.board["a"] = ("done", "")
            orig(s)
        notify.watch_agents("job", ["a"], sleep=sleeper, now=lambda: self.clock[0], poll=20)
        self.assertEqual(len([m for m in self.sent if "blocked" in m]), 1)
        self.assertIn("finished", self.sent[-1])

    def test_deadline_sends_a_still_running_note(self):
        self.board = {"a": ("active", "")}
        self.states = {"a": "working"}
        self.assertEqual(self.watch(["a"], deadline=100), 1)
        self.assertIn("still running", self.sent[-1])

    def test_team_parse_and_completion(self):
        text = ("team t (build, shared worktree): started\nrepo: /r\ntask: x\n"
                "- t-impl  pi  started  board:done      - did it\n"
                "- t-review  pi  pending  board:missing waits for impl\n")
        status, members = notify.parse_team(text)
        self.assertEqual(status, "started")
        self.assertEqual([m["state"] for m in members], ["started", "pending"])
        self.assertEqual(members[0]["summary"], "did it")
        done = text.replace("pending  board:missing waits for impl", "started  board:done")
        with mock.patch.object(notify, "run", side_effect=[(0, text), (0, done)]) as run:
            self.assertEqual(notify.watch_team("t", "t", sleep=self.tick, now=lambda: self.clock[0], poll=20), 0)
        self.assertEqual(run.call_count, 2)  # it waited through the poll where review was still pending
        self.assertEqual(len(self.sent), 1)
        self.assertIn("t-review", self.sent[0])

    def test_names_are_validated_at_the_command_line(self):
        self.assertEqual(notify.main(["watch", "--label", "Bad Name", "--agents", "a"]), 2)
        self.assertEqual(notify.main(["watch", "--label", "ok", "--agents", "a,$(x)"]), 2)


class BoardParseTest(unittest.TestCase):
    def test_board_line_parsing(self):
        out = ("/r\n- a-impl [impl in team a] (pi, done: added it, with (parens), 12m): task text\n"
               "- b (claude, active, 3s): other\n")
        with mock.patch.object(notify, "run", return_value=(0, out)):
            res = notify.board_states()
        self.assertEqual(res["a-impl"], ("done", "added it, with (parens)"))
        self.assertEqual(res["b"], ("active", ""))


if __name__ == "__main__":
    unittest.main()
