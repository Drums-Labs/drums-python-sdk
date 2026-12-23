"""A Drums task set as a tinker-cookbook RL dataset.

    import drums, drums.trainers
    from drums.trainers.tinker import DrumsDataset

    tasks = drums.trainers.load_tasks("train.jsonl")
    dataset = DrumsDataset(tasks, batch_size=8, group_size=8, renderer_name="qwen3_5_disable_thinking",
                           model_name="Qwen/Qwen3.5-27B", max_turns=15)
    # In an RLDatasetBuilder: `return dataset, None`, and train with tinker_cookbook.rl.train.main(config).
    # Set Config(catch_group_errors=True): a group with an untrusted reward is then skipped, not fatal (below).

One task is one group: `DrumsGroupBuilder.make_envs` makes `group_size` environments, each a `DrumsMessageEnv` on its own
desktop, wrapped in the cookbook's `EnvFromMessageEnv`. The policy sees the instruction and the first screenshot,
calls tools, and gets each result back with a screenshot. The episode ends when the model replies without a tool
call, or at `max_turns`; then the task's checker scores the desktop.

Untrusted rewards: the cookbook has no way to leave one trajectory out of a group, so `step` raises UntrustedReward and
the whole group is skipped when the config sets `catch_group_errors=True` (without it the run stops, which is the safe
default). A desktop that breaks mid-episode is treated the same way. Drums being unreachable stops the run either way.

`turn_limit_reward`: the reward for an episode that ran out of turns without saying it was done. None (default)
scores the desktop as it is; 0.0 pays nothing for not stopping. On our own runs a policy trained on end-state checks
alone learned to keep pressing keys after finishing, so 0.0 is worth considering.
"""
from __future__ import annotations

import asyncio
from collections.abc import Sequence

from tinker_cookbook.rl.message_env import EnvFromMessageEnv, MessageEnv, MessageStepResult
from tinker_cookbook.rl.types import EnvGroupBuilder, RLDataset

from . import SYSTEM_PROMPT, Episode, UntrustedReward, png_data_uri, tool_specs

__all__ = ["DrumsMessageEnv", "DrumsGroupBuilder", "DrumsDataset"]


def _call_parts(call):
    """(id, name, arguments) from a cookbook ToolCall (pydantic) or a plain dict."""
    fn = getattr(call, "function", None)
    if fn is not None:
        return getattr(call, "id", None) or "", fn.name, fn.arguments
    fn = call.get("function") or {}
    return call.get("id") or "", fn.get("name", ""), fn.get("arguments") or "{}"


class DrumsMessageEnv(MessageEnv):
    """One episode of one task on one Drums desktop. `step` gets the parsed assistant message and returns the whole
    conversation so far (EnvFromMessageEnv renders `next_messages` as the next prompt)."""

    def __init__(self, client, task: dict, renderer, *, tools: str = "gui", max_turns: int = 15,
                 turn_limit_reward: float | None = None, system_prompt: str = SYSTEM_PROMPT):
        self.client, self.task, self.renderer = client, task, renderer
        self.tool_mode, self.max_turns = tools, max_turns
        self.turn_limit_reward = turn_limit_reward
        self.system_prompt = system_prompt
        self.example_id = str(task.get("id"))
        self.episode = None
        self.history = []
        self.turns = 0
        self.last_score = None

    async def initial_observation(self):
        if self.history:
            return self.history
        self.episode = Episode(self.client, self.task, tools=self.tool_mode)
        png = await asyncio.to_thread(self.episode.start)
        prefix = self.renderer.create_conversation_prefix_with_tools(tool_specs(self.tool_mode), self.system_prompt)
        self.history = list(prefix) + [{"role": "user", "content": [
            {"type": "text", "text": self.episode.instruction()},
            {"type": "image", "image": png_data_uri(png)},
        ]}]
        return self.history

    async def step(self, message) -> MessageStepResult:
        self.turns += 1
        self.history.append(message)
        calls = list(message.get("tool_calls") or [])
        metrics = {}
        for call in calls:   # in order: every action changes the same desktop
            call_id, name, args = _call_parts(call)
            text, png = await asyncio.to_thread(self.episode.act, name, args)
            content = [{"type": "text", "text": text}]
            if png is not None:
                content.append({"type": "image", "image": png_data_uri(png)})
            self.history.append({"role": "tool", "name": name, "tool_call_id": call_id, "content": content})
        metrics["drums/actions"] = float(self.episode.actions)
        limit = self.turns >= self.max_turns
        if calls and not limit:
            return MessageStepResult(reward=0.0, episode_done=False, next_messages=self.history, metrics=metrics)
        score = await asyncio.to_thread(self.episode.score)
        self.last_score = score
        metrics.update(score.metrics())
        metrics["drums/turn_limit"] = float(bool(calls) and limit)
        await asyncio.to_thread(self.episode.close)
        if score.reward is None:
            raise UntrustedReward(score)
        reward = score.reward
        if calls and limit and self.turn_limit_reward is not None:
            reward = float(self.turn_limit_reward)
        return MessageStepResult(reward=reward, episode_done=True, next_messages=self.history, metrics=metrics)

    def close(self):
        if self.episode is not None:
            self.episode.close()


_CLIENTS = {}
_RENDERERS = {}


def _client(url):
    """One drums.Client per gateway URL and process (the key comes from DRUMS_TOKEN / DRUMS_API_KEY / `drums login`)."""
    if url not in _CLIENTS:
        import drums
        _CLIENTS[url] = drums.connect(url)
    return _CLIENTS[url]


def _renderer(renderer_name: str, model_name: str):
    """The cookbook renderer for a model, with its image processor (screenshots need it), built once per process."""
    key = (renderer_name, model_name)
    if key not in _RENDERERS:
        from tinker_cookbook.image_processing_utils import get_image_processor
        from tinker_cookbook.renderers import get_renderer
        from tinker_cookbook.tokenizer_utils import get_tokenizer
        _RENDERERS[key] = get_renderer(renderer_name, get_tokenizer(model_name),
                                       image_processor=get_image_processor(model_name), model_name=model_name)
    return _RENDERERS[key]


class DrumsGroupBuilder(EnvGroupBuilder):
    """`group_size` attempts at one task, each on its own desktop. GRPO-style advantages are centred in the group.

    It holds only picklable values (the task, names, the gateway URL), as the cookbook asks of a rollout loop that
    may be sent to another worker; the Drums client and the renderer are made in the process that runs it."""

    def __init__(self, task: dict, group_size: int, *, renderer_name: str, model_name: str, drums_url: str | None = None,
                 max_trajectory_tokens: int | None = None, **env_kw):
        self.task, self.group_size = task, group_size
        self.renderer_name, self.model_name, self.drums_url = renderer_name, model_name, drums_url
        self.max_trajectory_tokens = max_trajectory_tokens
        self.env_kw = env_kw
        self._envs = []

    def __getstate__(self):
        state = dict(self.__dict__)
        state["_envs"] = []
        return state

    async def make_envs(self) -> Sequence:
        renderer = _renderer(self.renderer_name, self.model_name)
        client = _client(self.drums_url)
        self._envs = [DrumsMessageEnv(client, self.task, renderer, **self.env_kw) for _ in range(self.group_size)]
        return [EnvFromMessageEnv(renderer=renderer, message_env=e, max_trajectory_tokens=self.max_trajectory_tokens)
                for e in self._envs]

    def logging_tags(self) -> list:
        family = self.task.get("family") or (self.task.get("drums") or {}).get("family")
        return ["drums"] + ([str(family)] if family else [])

    async def cleanup(self) -> None:
        for e in self._envs:
            await asyncio.to_thread(e.close)


class DrumsDataset(RLDataset):
    """Batches of DrumsGroupBuilder, one per task, in task order (shuffle `tasks` yourself).

    builder_kw: renderer_name and model_name (required), drums_url (default $DRUMS_URL), max_trajectory_tokens, and
    the environment's tools, max_turns, turn_limit_reward, system_prompt."""

    def __init__(self, tasks: list, *, batch_size: int, group_size: int, **builder_kw):
        if not tasks:
            raise ValueError("no tasks")
        self.tasks = list(tasks)
        self.batch_size, self.group_size = batch_size, group_size
        self.builder_kw = builder_kw

    def __len__(self) -> int:
        return max(1, len(self.tasks) // self.batch_size)

    def get_batch(self, index: int) -> Sequence:
        start = (index * self.batch_size) % len(self.tasks)
        rows = [self.tasks[(start + i) % len(self.tasks)] for i in range(self.batch_size)]
        return [DrumsGroupBuilder(t, self.group_size, **self.builder_kw) for t in rows]
