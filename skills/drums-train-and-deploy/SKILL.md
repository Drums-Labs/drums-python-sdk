---
name: drums-train-and-deploy
description: Use when the user wants to train a computer-use model on a Drums project (Drums GPUs or their own compute), watch the run, deploy the result, hand out an endpoint key or download the weights, and report whether it got better on held-out tasks.
---

# Train and deploy on Drums

Use the Drums MCP tools (or the `drums` CLI with `--json`). Start with `get_training_readiness` for the project: it
says which steps are done and the next one. Read the resource `drums://docs/training-lessons` before you start.

## Before training

1. The project needs frozen task set versions for `train`, `validation` and `held_out` (`list_task_set_versions`).
   If not, use the drums-tasks skill first.
2. Baseline: `create_eval_report` with the base model on the held-out version, then `watch_eval_report` until
   `done: true`. If the base model already solves most tasks, stop and tell the user: the set teaches nothing.
3. Every task should have rules in `setup.osworld_task.drums_rules`. **Require a done action**
   (`require_done: true`); without it a model learns to stop early and be scored on whatever it left.

## Start the run

- Drums GPUs: `start_training_run` with `compute_target: "drums_managed"` and
  `managed: {validation_version_id, heldout_version_id}` (add `gpu_cap_usd` only when the user names a lower cap; left
  out it is the server's default, 300 USD). Leave `compute.desktops` out: the server sizes the run to the desktops the
  workspace can run at once. Drums trains, picks the best checkpoint on the
  validation set, exports it, deploys it and evaluates base and trained on the held-out version.
  CLI: `drums train create --managed --version TRAIN --validation-version VAL --heldout-version HELD --base-model M`.
- Own compute: `compute_target: "own_modal"` or `"own_gpu_box"`; the reply carries the config and commands to run.
- If a tool answers "pending the managed training release", Drums GPUs are not on for this workspace yet. Say so and
  offer own compute. Do not retry.

## While it runs

- `watch_training_run` (waits up to 50 s, call again until `done: true`). Report `managed_phase` and `queue_position`.
- **Read the run monitor.** `get_training_run_monitor` lists what it found (terminal shortcuts, reward up while
  validation falls, the model not stopping, endpoint errors, budget burn), each with the episodes behind it and,
  sometimes, a proposal. `apply_monitor_finding` runs only safe proposals and needs `confirm: true` and the user's
  go-ahead; a config change is for the user to make for the next run. `ack_monitor_finding` once the user has seen it.
- **Watch for terminal shortcuts.** Every few checkpoints read `list_training_episodes` (with `steps`). If rewards
  jump while episodes show shell commands writing the files the checker reads, the model is gaming the checker:
  tell the user, suggest `cancel_training_run` (needs `confirm: true` and their agreement) and setting
  `terminal: "blocked"` on those tasks before training again.

## After it ends

`get_training_run_report` (with the base and trained held-out report ids once both have completed) is the whole run
in plain language; its `markdown` is ready to show the user.

1. Deployment: a Drums GPUs run sets `managed.deployment_id`; otherwise `create_deployment` from the chosen checkpoint
   and `watch_deployment` until `live`. `endpoint_url` is on the deployment.
2. Endpoint key: `create_endpoint_key` returns the key once. Give it to the user; never write it to a file or log.
   It works about a minute after `installed_at` is set.
3. Weights: `list_model_exports` then `get_model_download` (one-hour links with sha256). CLI:
   `drums model download --run RUN --out DIR` checks every sha256.
4. **Never claim a gain the held-out intervals do not support.** Run `compare_reports` on the base and trained
   held-out reports. If `interval_overlaps_first` is true, say "no measurable gain" and give both success rates with
   their intervals. Gains on train or validation tasks are not results.

Destructive tools (`cancel_training_run`, `stop_deployment`, `revoke_endpoint_key`) need `confirm: true`; ask the
user first, every time.
