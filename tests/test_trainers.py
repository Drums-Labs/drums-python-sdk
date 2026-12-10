"""drums.trainers against a fake drumsd: the shared Episode, and the River and Tinker adapters.

The adapters import river_client / tinker_cookbook. When those are installed (Python 3.12+ for river-client), the
`Real*` cases run against them; the other cases load each adapter over small stand-ins that copy the few names it
uses, so CI needs neither package. Nothing here talks to a real Drums or a real trainer.
"""
import asyncio
import base64
import importlib
import json
import os
import pickle
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import drums  # noqa: E402
import drums.trainers as tr  # noqa: E402

TOKEN = "t" * 43
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (1920).to_bytes(4, "big") + (1080).to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
TASK = {"id": "files-rename-0001", "instruction": "Rename report.txt on the Desktop to final.txt.", "config": [],
        "evaluator": {"func": "drums_verifier"}}


class FakeDrumsd(BaseHTTPRequestHandler):
    """Just the routes an episode uses. `verify` answers FakeDrumsd.verdict; `down` makes every call a 503."""
    verdict = {}
    calls = []
    down = False

    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, raw=None):
        b = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _pre(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"null")
        FakeDrumsd.calls.append((method, self.path, body))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self._send(401, {"error": "bad token"})
            return None
        if FakeDrumsd.down and self.path != "/v1/health":
            self._send(503, {"error": "the control-plane database did not answer"})
            return None
        return body if body is not None else {}

    def do_GET(self):
        if self._pre("GET") is None:
            return
        if self.path == "/v1/health":
            return self._send(200, {"ok": True, "version": "0.4.2"})
        if self.path.endswith("/gates"):
            return self._send(200, {"validity": {"verdict": "valid"}})
        if self.path.endswith("/screenshot"):
            return self._send(200, raw=PNG)
        self._send(404, {"error": "no"})

    def do_POST(self):
        b = self._pre("POST")
        if b is None:
            return
        if self.path == "/v1/slots":
            return self._send(201, {"id": "s1", "state": "ready", "episode": 1, "validity": {"verdict": "pending"},
                                    "task": b.get("task")})
        if self.path.endswith("/step"):
            return self._send(200, {"result": {"status": "success", "returncode": 0, "output": "ok"}, "episode": 1,
                                    "validity": {"verdict": "valid"}, "seconds": 0.1})
        if self.path.endswith("/verify"):
            return self._send(200, FakeDrumsd.verdict)
        self._send(404, {"error": "no"})

    def do_DELETE(self):
        if self._pre("DELETE") is None:
            return
        self._send(200, {"id": "s1", "state": "destroyed"})


def verdict(score=1.0, valid=True, flags=(), err=None):
    v = {"slot": "s1", "episode": 1, "task_id": TASK["id"], "score": score, "valid": valid, "checker_error": err,
         "validity": {"verdict": "valid"} if valid else {"verdict": "invalid", "gates": ["state_hash"]}}
    v["audit"] = {"flags": list(flags), "trusted": bool(valid and score is not None and not flags and err is None)}
    return v


class _Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeDrumsd)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        FakeDrumsd.calls.clear()
        FakeDrumsd.down = False
        FakeDrumsd.verdict = verdict()
        self.client = drums.connect(self.url, TOKEN, retry_s=0, close_on_exit=False, handle_signals=False,
                                    retry=drums.RetryPolicy(max_wait_s=0))

    def creates(self):
        return [c for c in FakeDrumsd.calls if c[0] == "POST" and c[1] == "/v1/slots"]


# ---- the shared part ------------------------------------------------------------------------------------------------

class CoreTests(_Server):
    def test_load_tasks_from_jsonl_and_refuses_held_out(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "train.jsonl")
            with open(p, "w") as f:
                f.write(json.dumps(TASK) + "\n\n" + json.dumps(dict(TASK, id="b")) + "\n")
            self.assertEqual([t["id"] for t in tr.load_tasks(p)], [TASK["id"], "b"])
        with self.assertRaisesRegex(ValueError, "held-out"):
            tr.load_tasks([dict(TASK, split="held-out")])
        with self.assertRaisesRegex(ValueError, "instruction"):
            tr.load_tasks([{"id": "x"}])

    def test_tool_specs(self):
        self.assertEqual([t["name"] for t in tr.tool_specs()], ["gui", "screenshot"])
        self.assertIn("shell", [t["name"] for t in tr.tool_specs("hybrid")])
        for t in tr.tool_specs("hybrid"):
            self.assertEqual(t["parameters"]["type"], "object")
        with self.assertRaises(ValueError):
            tr.tool_specs("all")

    def test_episode_acts_and_scores(self):
        ep = tr.Episode(self.client, TASK)
        self.assertEqual(ep.start(), PNG)
        self.assertEqual(self.creates()[0][2]["task"]["id"], TASK["id"])
        text, png = ep.act("gui", '{"code": "pyautogui.click(10, 10)"}')
        self.assertEqual(png, PNG)
        self.assertIn("returncode", text)
        self.assertEqual(ep.act("screenshot", {}), ("screenshot", PNG))
        text, png = ep.act("shell", {"command": "ls"})            # not offered in "gui" mode: the model sees why
        self.assertIsNone(png)
        self.assertIn("unknown tool", text)
        self.assertIn("not JSON", ep.act("gui", "{nope")[0])
        self.assertIn("tool error", ep.act("gui", {"wrong": 1})[0])
        s = ep.score()
        self.assertEqual((s.reward, s.trusted, s.reasons), (1.0, True, []))
        self.assertEqual(s.metrics()["drums/trusted"], 1.0)
        ep.close()
        self.assertTrue(any(c[0] == "DELETE" for c in FakeDrumsd.calls))

    def test_untrusted_scores_carry_no_reward(self):
        ep = tr.Episode(self.client, TASK)
        ep.start()
        FakeDrumsd.verdict = verdict(score=1.0, flags=["scope_violation"])
        s = ep.score()
        self.assertIsNone(s.reward)
        self.assertEqual(s.score, 1.0)                              # the checker passed; the audit says not to trust it
        self.assertIn("audit: scope_violation", s.reasons)
        self.assertEqual(s.metrics()["drums/audit/scope_violation"], 1.0)
        FakeDrumsd.verdict = verdict(score=0.0, valid=False)
        self.assertIsNone(ep.score().reward)
        FakeDrumsd.verdict = verdict(score=None, err="Traceback ...")
        self.assertTrue(any("checker error" in r for r in ep.score().reasons))
        FakeDrumsd.verdict = verdict(score=0.0)
        self.assertEqual(ep.score().reward, 0.0)                    # a trusted failure is a real 0
        ep.close()


# ---- stand-ins for the trainers' packages (only the names the adapters use) ------------------------------------------

def river_standin():
    rl = types.ModuleType("river_client.rl")

    class ErrorAction:
        RAISE, DROP = "raise", "drop"

    class InfrastructureError(RuntimeError):
        pass

    class Tool:
        def __init__(self, function, spec, signature):
            self.function, self.spec, self.signature = function, spec, signature

    class Env:
        tools, recovery = (), "drop"

        async def on_error(self, error, context):
            return ErrorAction.RAISE

    rl.ErrorAction, rl.InfrastructureError, rl.Tool, rl.Env = ErrorAction, InfrastructureError, Tool, Env
    renderers = types.ModuleType("river_client.renderers")

    def image_part(image, *, format="png", height=None, width=None):  # noqa: A002
        part = {"type": "image", "image": image, "format": format}
        if height is not None:
            part.update(height=height, width=width)
        return part

    renderers.image_part = image_part
    pkg = types.ModuleType("river_client")
    pkg.rl, pkg.renderers = rl, renderers
    return {"river_client": pkg, "river_client.rl": rl, "river_client.renderers": renderers}


def tinker_standin():
    from dataclasses import dataclass, field

    me = types.ModuleType("tinker_cookbook.rl.message_env")

    @dataclass
    class MessageStepResult:
        reward: float
        episode_done: bool
        next_messages: list
        metrics: dict = field(default_factory=dict)
        logs: dict = field(default_factory=dict)
        next_stop_condition: object = None

    class MessageEnv:
        pass

    class EnvFromMessageEnv:
        def __init__(self, renderer, message_env, max_trajectory_tokens=None, **kw):
            self.renderer, self.message_env = renderer, message_env

    me.MessageStepResult, me.MessageEnv, me.EnvFromMessageEnv = MessageStepResult, MessageEnv, EnvFromMessageEnv
    ty = types.ModuleType("tinker_cookbook.rl.types")

    class EnvGroupBuilder:
        pass

    class RLDataset:
        pass

    ty.EnvGroupBuilder, ty.RLDataset = EnvGroupBuilder, RLDataset
    root, rlpkg = types.ModuleType("tinker_cookbook"), types.ModuleType("tinker_cookbook.rl")
    return {"tinker_cookbook": root, "tinker_cookbook.rl": rlpkg, "tinker_cookbook.rl.message_env": me,
            "tinker_cookbook.rl.types": ty}


def load_adapter(name, standin):
    """Import drums.trainers.<name> over the stand-in modules, leaving sys.modules as it was."""
    mods = standin()
    with mock.patch.dict(sys.modules, mods):
        sys.modules.pop(f"drums.trainers.{name}", None)
        mod = importlib.import_module(f"drums.trainers.{name}")
    sys.modules.pop(f"drums.trainers.{name}", None)
    return mod


class FakeSession:
    def __init__(self):
        self.uploads = 0

    async def upload_image_async(self, data):
        self.uploads += 1
        return f"img-{self.uploads}"


class FakeTraj:
    def __init__(self, messages):
        self.messages, self.metrics = messages, {}


def gui_call(i=0):
    return {"id": f"call_{i}", "type": "function",
            "function": {"name": "gui", "arguments": json.dumps({"code": "pyautogui.click(10, 10)"})}}


# ---- River ----------------------------------------------------------------------------------------------------------

class RiverCases:
    river = None   # the adapter module

    def test_one_trajectory(self):
        session = FakeSession()
        env = self.river.drums_env(self.client, session)()
        self.assertEqual([t.spec["name"] for t in env.tools], ["gui", "screenshot"])
        msgs = asyncio.run(env.reset(TASK))
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["content"][0]["text"], TASK["instruction"])
        self.assertEqual(msgs[1]["content"][1]["type"], "image")
        traj = FakeTraj(msgs + [{"role": "assistant", "content": "", "tool_calls": [gui_call(0), gui_call(1)]}])
        out = asyncio.run(env.on_turn(traj))
        self.assertEqual([m["tool_call_id"] for m in out], ["call_0", "call_1"])
        self.assertEqual(out[0]["role"], "tool")
        self.assertEqual(out[0]["content"][1]["type"], "image")
        steps = [c for c in FakeDrumsd.calls if c[1].endswith("/step")]
        self.assertEqual(len(steps), 2)
        traj.messages.append({"role": "assistant", "content": "Done."})
        self.assertIsNone(asyncio.run(env.on_turn(traj)))            # no tool call: the rollout ends
        self.assertEqual(asyncio.run(env.reward(traj, TASK)), 1.0)
        self.assertEqual(traj.metrics["drums/trusted"], 1.0)
        asyncio.run(env.close())
        self.assertTrue(any(c[0] == "DELETE" for c in FakeDrumsd.calls))

    def test_untrusted_reward_is_dropped(self):
        env = self.river.drums_env(self.client, FakeSession())()
        asyncio.run(env.reset(TASK))
        FakeDrumsd.verdict = verdict(score=1.0, flags=["scope_violation"])
        traj = FakeTraj([])
        with self.assertRaises(tr.UntrustedReward) as cm:
            asyncio.run(env.reward(traj, TASK))
        self.assertEqual(asyncio.run(env.on_error(cm.exception, None)), self.rl.ErrorAction.DROP)
        self.assertEqual(traj.metrics["drums/audit/scope_violation"], 1.0)
        asyncio.run(env.close())

    def test_outage_stops_the_run(self):
        env = self.river.drums_env(self.client, FakeSession())()
        asyncio.run(env.reset(TASK))
        FakeDrumsd.down = True
        traj = FakeTraj([{"role": "assistant", "content": "", "tool_calls": [gui_call()]}])
        with self.assertRaises(self.rl.InfrastructureError) as cm:
            asyncio.run(env.on_turn(traj))
        self.assertNotEqual(asyncio.run(env.on_error(cm.exception, types.SimpleNamespace(operation="on_turn"))),
                            self.rl.ErrorAction.DROP)
        FakeDrumsd.down = False
        asyncio.run(env.close())


class RiverStandInTests(RiverCases, _Server):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.river = load_adapter("river", river_standin)
        cls.rl = cls.river.rl


try:
    import river_client.rl as _real_rl  # noqa: F401
    HAVE_RIVER = True
except Exception:  # noqa: BLE001 - not installed, or this Python is older than river-client needs
    HAVE_RIVER = False


@unittest.skipUnless(HAVE_RIVER, "river-client is not installed")
class RealRiverTests(RiverCases, _Server):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sys.modules.pop("drums.trainers.river", None)
        cls.river = importlib.import_module("drums.trainers.river")
        cls.rl = cls.river.rl

    def test_is_a_river_env(self):
        env = self.river.drums_env(self.client, FakeSession())()
        self.assertIsInstance(env, self.rl.Env)
        self.assertIsInstance(env.tools[0], self.rl.Tool)
        self.assertEqual(env.tools[0].spec["parameters"]["required"], ["code"])


# ---- Tinker ---------------------------------------------------------------------------------------------------------

class FakeRenderer:
    def get_stop_sequences(self):
        return []

    def create_conversation_prefix_with_tools(self, tools, system_prompt=""):
        return [{"role": "system", "content": system_prompt + "\n# tools: " + ",".join(t["name"] for t in tools)}]


class TinkerCases:
    tinker = None

    def modules(self):
        return {}

    def env(self, **kw):
        return self.tinker.DrumsMessageEnv(self.client, TASK, FakeRenderer(), **kw)

    def test_one_episode(self):
        env = self.env()
        hist = asyncio.run(env.initial_observation())
        self.assertIn("gui,screenshot", hist[0]["content"])
        image = hist[-1]["content"][1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(base64.b64decode(image["image"].split(",", 1)[1]), PNG)
        r = asyncio.run(env.step({"role": "assistant", "content": "", "tool_calls": [gui_call()]}))
        self.assertFalse(r.episode_done)
        self.assertIs(r.next_messages, env.history)                  # the whole conversation, as the cookbook renders it
        self.assertEqual(r.next_messages[-1]["role"], "tool")
        r = asyncio.run(env.step({"role": "assistant", "content": "Done."}))
        self.assertTrue(r.episode_done)
        self.assertEqual(r.reward, 1.0)
        self.assertEqual(r.metrics["drums/turn_limit"], 0.0)
        self.assertTrue(any(c[0] == "DELETE" for c in FakeDrumsd.calls))

    def test_turn_limit_reward(self):
        env = self.env(max_turns=1, turn_limit_reward=0.0)
        asyncio.run(env.initial_observation())
        r = asyncio.run(env.step({"role": "assistant", "content": "", "tool_calls": [gui_call()]}))
        self.assertTrue(r.episode_done)
        self.assertEqual((r.reward, r.metrics["drums/turn_limit"], r.metrics["drums/score"]), (0.0, 1.0, 1.0))

    def test_untrusted_reward_raises(self):
        env = self.env()
        asyncio.run(env.initial_observation())
        FakeDrumsd.verdict = verdict(score=1.0, flags=["redundant_disagree"])
        with self.assertRaises(tr.UntrustedReward):
            asyncio.run(env.step({"role": "assistant", "content": "Done."}))

    def test_builder_pickles_and_makes_a_group(self):
        b = self.tinker.DrumsGroupBuilder(TASK, 3, renderer_name="qwen3_5_disable_thinking", model_name="Qwen/Qwen3.5-27B",
                                          drums_url=self.url, max_turns=5)
        with mock.patch.dict(sys.modules, self.modules()):
            b2 = pickle.loads(pickle.dumps(b))
        self.assertEqual((b2.task["id"], b2.group_size), (TASK["id"], 3))
        with mock.patch.object(self.tinker, "_renderer", lambda *a: FakeRenderer()), \
                mock.patch.object(self.tinker, "_client", lambda url: self.client):
            envs = asyncio.run(b2.make_envs())
        self.assertEqual(len(envs), 3)
        self.assertEqual(envs[0].message_env.max_turns, 5)
        self.assertEqual(b2.logging_tags(), ["drums"])
        ds = self.tinker.DrumsDataset([TASK, dict(TASK, id="b"), dict(TASK, id="c")], batch_size=2, group_size=4,
                                      renderer_name="r", model_name="m")
        self.assertEqual(len(ds), 1)
        self.assertEqual([g.task["id"] for g in ds.get_batch(1)], ["c", TASK["id"]])


class TinkerStandInTests(TinkerCases, _Server):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tinker = load_adapter("tinker", tinker_standin)

    def modules(self):
        return dict(tinker_standin(), **{"drums.trainers.tinker": self.tinker})


try:
    import tinker_cookbook.rl.message_env  # noqa: F401
    HAVE_TINKER = True
except Exception:  # noqa: BLE001
    HAVE_TINKER = False


@unittest.skipUnless(HAVE_TINKER, "tinker-cookbook is not installed")
class RealTinkerTests(TinkerCases, _Server):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sys.modules.pop("drums.trainers.tinker", None)
        cls.tinker = importlib.import_module("drums.trainers.tinker")

    def test_types(self):
        from tinker_cookbook.rl.message_env import MessageEnv
        from tinker_cookbook.rl.types import EnvGroupBuilder, RLDataset
        self.assertIsInstance(self.env(), MessageEnv)
        self.assertTrue(issubclass(self.tinker.DrumsGroupBuilder, EnvGroupBuilder))
        self.assertTrue(issubclass(self.tinker.DrumsDataset, RLDataset))


if __name__ == "__main__":
    unittest.main()
