"""Drums task sets as RL environments for other trainers.

A task set and its checks are the environment and the reward. This package hands them to a trainer you already use:

    drums.trainers.river    river_client.rl.Env           (pip install "drums-sdk[river]")
    drums.trainers.tinker   tinker_cookbook MessageEnv    (pip install "drums-sdk[tinker]")

Both are thin. The shared part lives here and uses the standard library only:

    tasks = drums.trainers.load_tasks("train.jsonl")   # `drums train get RUN --download-tasks`, or the factory's tasks.jsonl
    ep = drums.trainers.Episode(drums.connect(), tasks[0])
    ep.start()                                         # a fresh desktop with the task's setup; waits for its gates
    text, png = ep.act("gui", {"code": "pyautogui.click(960, 540)"})
    score = ep.score()                                 # the task's checker, its verdict and its audit
    score.reward                                       # 0/1, or None when the reward cannot be trusted
    ep.close()

The one rule every adapter keeps: a reward that cannot be trusted never reaches the trainer as a number. `Score.reward`
is None when the episode is invalid (a gate failed, the desktop was quarantined or lost), the checker failed, or the
reward audit raised a flag (`scope_violation`, `redundant_disagree`, `nondeterministic`, ...). Each adapter turns that
into its trainer's own way of leaving a sample out.

Held-out tasks never come through here. A task set's held-out split stays sealed in Drums and is scored there.
"""
from __future__ import annotations

import base64
import json
import os
import struct

from ..errors import (AuthError, CheckerError, DaemonUnavailable, EnvFailed, EnvGone, GuestError, InvalidEpisode,
                      Quarantined)
from ..hybrid import TOOLS as HYBRID_TOOLS
from ..hybrid import HybridTools

__all__ = ["load_tasks", "tool_specs", "Episode", "Score", "UntrustedReward", "EPISODE_ERRORS", "OUTAGE_ERRORS",
           "SYSTEM_PROMPT", "png_data_uri", "png_size"]

# The desktop or the episode broke: leave this sample out, keep training.
EPISODE_ERRORS = (EnvFailed, EnvGone, Quarantined, InvalidEpisode, CheckerError, GuestError)
# Drums itself cannot be reached or refuses the key: stop the run rather than teach the model that an outage is a
# failed attempt.
OUTAGE_ERRORS = (DaemonUnavailable, AuthError)

GUI_TOOLS = ("gui", "screenshot")

SYSTEM_PROMPT = ("You control an Ubuntu desktop (1920x1080, origin top left, pixels). Call tools to do the task. "
                 "Each GUI action returns a screenshot. When the task is done, reply without a tool call.")


class UntrustedReward(Exception):
    """The episode ended but its reward cannot be trusted. `score` says why."""

    def __init__(self, score: "Score"):
        self.score = score
        super().__init__("reward not trusted: " + (", ".join(score.reasons) or "unknown"))


def load_tasks(source) -> list:
    """Task JSON objects from a JSONL file (one task per line) or an iterable of dicts.

    Each task needs `id` and `instruction`; `config` and `evaluator` are passed to the desktop as they are.
    A task marked `"split": "held_out"` (or `heldout`) is refused: held-out tasks are scored in Drums, not trained on.
    """
    if isinstance(source, (str, os.PathLike)):
        with open(source, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    else:
        rows = [dict(r) for r in source]
    for i, t in enumerate(rows):
        if not isinstance(t, dict) or not t.get("id") or not t.get("instruction"):
            raise ValueError(f"task {i}: needs an id and an instruction")
        if str(t.get("split", "")).replace("-", "_") in ("held_out", "heldout"):
            raise ValueError(f"task {t['id']}: a held-out task cannot be used for training")
    return rows


def tool_specs(tools: str = "gui") -> list:
    """The tool schemas (name, description, JSON-schema parameters) the model sees.

    "gui": `gui` (pyautogui) and `screenshot` only. "hybrid": also shell, files, LibreOffice and Chrome tools. A policy
    with `shell` can solve many GUI tasks without the GUI and leave scripts next to the task's files; the audit then
    flags `scope_violation` and the reward is left out. Pick "hybrid" when that is what you want to train.
    """
    if tools == "gui":
        return [dict(t) for t in HYBRID_TOOLS if t["name"] in GUI_TOOLS]
    if tools == "hybrid":
        return [dict(t) for t in HYBRID_TOOLS]
    raise ValueError('tools must be "gui" or "hybrid"')


def png_size(png: bytes):
    if len(png) >= 24 and png[12:16] == b"IHDR":
        return struct.unpack(">II", png[16:24])
    return None, None


def png_data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()


class Score:
    """The checker's result with its verdict and audit. `reward` is the 0/1 score only when it can be trusted."""

    def __init__(self, reward_obj):
        r = reward_obj
        self.score = r.score
        self.valid = bool(r.valid)
        self.checker_error = r.checker_error
        self.audit_flags = list(r.audit_flags or [])
        self.trusted = bool(r.valid and r.score is not None and r.checker_error is None and not r.audit_flags)
        self.reward = float(r.score) if self.trusted else None
        reasons = list(r.invalid_reasons or [])
        if r.checker_error is not None:
            reasons.append(f"checker error: {r.checker_error}")
        reasons += [f"audit: {f}" for f in self.audit_flags]
        if r.valid and r.score is None and r.checker_error is None:
            reasons.append("no score")
        self.reasons = reasons
        self.env_id, self.episode = r.env_id, r.episode

    def metrics(self) -> dict:
        """Numbers a trainer can log next to its own (all floats)."""
        m = {"drums/valid": float(self.valid), "drums/trusted": float(self.trusted)}
        for f in self.audit_flags:
            m[f"drums/audit/{f}"] = 1.0
        if self.score is not None:
            m["drums/score"] = float(self.score)
        return m

    def __repr__(self):
        return f"<drums.trainers.Score reward={self.reward} valid={self.valid} flags={self.audit_flags}>"


class Episode:
    """One task on one fresh desktop. Blocking; the async adapters run it in a thread.

    `act` returns (text, png): the tool's result as text for the model, and a screenshot after GUI actions (and for
    the `screenshot` tool), else None. A bad call (unknown tool, wrong arguments) comes back as text: it is the
    policy's mistake and the policy should see it. A broken desktop raises one of EPISODE_ERRORS; an unreachable
    Drums raises one of OUTAGE_ERRORS.
    """

    def __init__(self, client, task: dict, *, tools: str = "gui", idle_timeout: float = 900, gate_timeout: float = 120):
        self.client, self.task = client, task
        self.names = {t["name"] for t in tool_specs(tools)}
        self.idle_timeout, self.gate_timeout = idle_timeout, gate_timeout
        self.env = None
        self.tools = None
        self.actions = 0

    def start(self) -> bytes:
        """Create the desktop with the task, wait until every gate of the episode passed, return the first screenshot."""
        self.env = self.client.create(task=self.task, idle_timeout=self.idle_timeout)
        self.env.wait_valid(timeout=self.gate_timeout)
        self.tools = HybridTools(self.env)
        return self.env.screenshot()

    def instruction(self) -> str:
        return str(self.task["instruction"])

    def act(self, name: str, args=None):
        if self.env is None:
            raise RuntimeError("Episode.start() first")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                return f"tool error: arguments are not JSON: {args[:200]}", None
        if name not in self.names:
            return f"tool error: unknown tool {name!r}; use one of {sorted(self.names)}", None
        if not isinstance(args, dict):
            return "tool error: arguments must be a JSON object", None
        self.actions += 1
        try:
            out = self.tools.call(name, args)
        except TypeError as e:
            return f"tool error: {e}", None
        if isinstance(out, (bytes, bytearray)):
            return "screenshot", bytes(out)
        text = json.dumps(out)[:4000]
        if name == "gui":
            return text, self.env.screenshot()
        return text, None

    def score(self) -> Score:
        """Run the task's checker on the desktop as it is now (never raises for an invalid episode: see Score)."""
        if self.env is None:
            raise RuntimeError("Episode.start() first")
        return Score(self.env.verify(strict=False))

    def close(self) -> None:
        if self.env is not None:
            try:
                self.env.close()
            except Exception:  # noqa: BLE001 - closing a lost desktop is not an error worth raising here
                pass
            self.env = None
