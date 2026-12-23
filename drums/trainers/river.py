"""A Drums task set as a `river_client.rl` environment.

    import river_client as river
    from river_client import rl
    import drums, drums.trainers
    from drums.trainers.river import drums_env

    tasks = drums.trainers.load_tasks("train.jsonl")
    with drums.connect() as desktops, river.Client() as client, client.session(experiment="drums") as session:
        model = session.create_model(base_model=..., tokenizer=renderer.tokenizer, lora=river.LoraConfig(rank=16))
        engine = rl.RolloutEngine(model, env=drums_env(desktops, session), renderer=renderer,
                                  budget=rl.Budget(max_turns=15, ...))
        trainer = rl.AsyncTrainer(engine=engine, advantage=rl.GroupCentered(), group_size=8, ...)
        rl.run(trainer, tasks, steps=20)

Each dataset row is one Drums task. `drums_env` returns a factory, so every trajectory gets its own desktop: `reset`
creates it with the task's setup and sends the instruction and the first screenshot; `on_turn` runs the model's tool
calls in order (the desktop is shared state, so never concurrently) and returns each result with a screenshot;
`reward` runs the task's checker; `close` destroys the desktop.

Untrusted rewards are dropped, not scored: `reward` raises UntrustedReward and `on_error` answers ErrorAction.DROP,
so the trajectory is terminal and never trains. A desktop that breaks mid-episode is dropped the same way. Drums being
unreachable raises rl.InfrastructureError, which stops the run (River's default), because an outage is not a failed
attempt.

A trajectory that hits the turn budget is truncated by River and gets River's `on_truncated` reward (0 by default),
so the model is not paid for a task it never said it had finished.
"""
from __future__ import annotations

import asyncio
import inspect

from river_client import rl
from river_client.renderers import image_part

from . import EPISODE_ERRORS, OUTAGE_ERRORS, SYSTEM_PROMPT, Episode, UntrustedReward, png_size, tool_specs

__all__ = ["DrumsEnv", "drums_env"]


async def _unused(**_):  # tools are declared for the model; DrumsEnv.on_turn runs them on the desktop
    raise RuntimeError("Drums tools run in DrumsEnv.on_turn")


def _river_tools(tools: str) -> list:
    return [rl.Tool(_unused, spec, inspect.Signature()) for spec in tool_specs(tools)]


class DrumsEnv(rl.Env):
    """One trajectory on one Drums desktop. Make it through `drums_env(...)`, which returns a per-trajectory factory."""

    recovery = "drop"   # a desktop cannot be rebuilt from a River checkpoint; unfinished trajectories are dropped

    def __init__(self, client, session, *, tools: str = "gui", system_prompt: str = SYSTEM_PROMPT):
        self.client, self.session = client, session
        self.tool_mode = tools
        self.tools = _river_tools(tools)
        self.system_prompt = system_prompt
        self.episode = None
        self.last_score = None

    async def _image(self, png: bytes):
        handle = await self.session.upload_image_async(png)
        h_w = png_size(png)
        if h_w[0]:
            return image_part(handle, height=h_w[1], width=h_w[0])
        return image_part(handle)

    async def _call(self, fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except OUTAGE_ERRORS as e:
            raise rl.InfrastructureError(f"Drums: {e}") from e

    async def reset(self, row):
        self.episode = Episode(self.client, row, tools=self.tool_mode)
        png = await self._call(self.episode.start)
        return [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": [{"type": "text", "text": self.episode.instruction()}, await self._image(png)]},
        ]

    async def on_turn(self, traj):
        message = traj.messages[-1]
        calls = message.get("tool_calls") or []
        if not calls:
            return None
        out = []
        for call in calls:   # in order: every action changes the same desktop
            fn = call.get("function") or {}
            text, png = await self._call(self.episode.act, fn.get("name", ""), fn.get("arguments") or {})
            content = [{"type": "text", "text": text}]
            if png is not None:
                content.append(await self._image(png))
            out.append({"role": "tool", "name": fn.get("name", ""), "tool_call_id": call.get("id") or "",
                        "content": content})
            traj.metrics["drums/actions"] = traj.metrics.get("drums/actions", 0) + 1
        return out

    async def reward(self, traj, row):
        score = await self._call(self.episode.score)
        self.last_score = score
        traj.metrics.update(score.metrics())
        if score.reward is None:
            raise UntrustedReward(score)
        return score.reward

    async def on_error(self, error, context):
        if isinstance(error, (UntrustedReward,) + EPISODE_ERRORS):
            return rl.ErrorAction.DROP
        return await super().on_error(error, context)

    async def close(self):
        if self.episode is not None:
            await asyncio.to_thread(self.episode.close)
            self.episode = None


def drums_env(client, session, **kw):
    """A factory for RolloutEngine(env=...): one DrumsEnv, and so one desktop, per trajectory.

    client: a drums.Client (drums.connect()). session: the River session; screenshots are uploaded to it as image
    handles. kw: tools ("gui" or "hybrid"), system_prompt.
    """
    return lambda: DrumsEnv(client, session, **kw)
