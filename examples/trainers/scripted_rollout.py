"""Drive one Drums task through the River and the Tinker adapter with a scripted policy: no model, no GPU.

    python examples/trainers/scripted_rollout.py --fake                 # an in-process fake drumsd, nothing to set up
    DRUMS_URL=... DRUMS_TOKEN=drums_sk_... \
      python examples/trainers/scripted_rollout.py --tasks train.jsonl  # real desktops: a few cents each

The policy clicks once, takes a screenshot and says it is done, so on a real task it scores 0: what this shows is the
plumbing (desktop, tool calls, screenshots, checker, trusted reward), not a model. Each adapter is used only if its
package is installed (river-client needs Python 3.12+).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import drums  # noqa: E402
import drums.trainers as tr  # noqa: E402

SCRIPT = [
    [{"id": "c0", "function": {"name": "gui", "arguments": json.dumps({"code": "pyautogui.click(960, 540)"})}}],
    [{"id": "c1", "function": {"name": "screenshot", "arguments": "{}"}}],
    [],   # no tool call: the episode ends and the checker runs
]


def fake_drumsd():
    """Start the test suite's fake drumsd on a free port; returns (url, token)."""
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
    from http.server import ThreadingHTTPServer

    from test_trainers import TOKEN, FakeDrumsd, verdict
    FakeDrumsd.verdict = verdict(score=1.0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeDrumsd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", TOKEN


class _Session:   # stands in for a River session: image handles only
    async def upload_image_async(self, data):
        return f"image-{len(data)}"


class _Traj:
    def __init__(self, messages):
        self.messages, self.metrics = messages, {}


async def river(client, task):
    from drums.trainers.river import drums_env
    env = drums_env(client, _Session())()
    try:
        traj = _Traj(await env.reset(task))
        for calls in SCRIPT:
            traj.messages.append({"role": "assistant", "content": "", "tool_calls": calls})
            new = await env.on_turn(traj)
            if new is None:
                break
            traj.messages += new
        try:
            reward = await env.reward(traj, task)
        except tr.UntrustedReward as e:
            reward = f"dropped ({e})"
        return {"reward": reward, "messages": len(traj.messages), "metrics": traj.metrics}
    finally:
        await env.close()


class _Renderer:   # what DrumsMessageEnv asks of a cookbook renderer, without downloading a tokenizer
    def create_conversation_prefix_with_tools(self, tools, system_prompt=""):
        return [{"role": "system", "content": system_prompt}]


async def tinker(client, task):
    from drums.trainers.tinker import DrumsMessageEnv
    env = DrumsMessageEnv(client, task, _Renderer())
    try:
        await env.initial_observation()
        for calls in SCRIPT:
            try:
                r = await env.step({"role": "assistant", "content": "", "tool_calls": calls})
            except tr.UntrustedReward as e:
                return {"reward": f"group skipped ({e})"}
            if r.episode_done:
                return {"reward": r.reward, "messages": len(r.next_messages), "metrics": r.metrics}
    finally:
        env.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true", help="use an in-process fake drumsd")
    ap.add_argument("--tasks", help="a task-set JSONL (drums train get RUN --download-tasks FILE)")
    a = ap.parse_args()
    if a.fake:
        url, token = fake_drumsd()
        client = drums.connect(url, token)
        task = {"id": "demo", "instruction": "Rename report.txt on the Desktop to final.txt.", "config": []}
    else:
        if not a.tasks:
            ap.error("--tasks FILE, or --fake")
        client = drums.connect()
        task = tr.load_tasks(a.tasks)[0]
    for name, run in (("river", river), ("tinker", tinker)):
        try:
            out = asyncio.run(run(client, task))
        except ImportError as e:
            out = {"skipped": f"{e.name} is not installed"}
        print(name, json.dumps(out, default=str))
    client.close()


if __name__ == "__main__":
    main()
