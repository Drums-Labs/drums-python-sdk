---
name: drums-evals
description: Use when the user wants to evaluate a model (a base model, their own Hugging Face model or a deployment) on a Drums task set, watch the evaluation, read attempts, or compare two models' results honestly.
---

# Evaluate on Drums

1. Find the version: `list_task_set_versions` for the project. Evaluate on a frozen version; for a result anyone
   should believe, use the `held_out` split.
2. Pick the subject: `list_base_models` (subject `{kind: "base_model", base_model_id}`), `list_custom_models`
   (`{kind: "custom_model", ...}`, added with `add_custom_model`), or a live deployment.
3. Start it: `create_eval_report` with `task_set_version_id`, `subject`, `seeds` and a `max_usd` cap the user agreed
   to. It returns the report id at once. CLI: `drums evals create --version V --base-model SLUG --seeds 3 --max-usd 5`.
4. Watch it: `watch_eval_report` until `done: true` (it waits up to 50 s per call). Report attempts done, success
   rate and the interval (`ci_low`..`ci_high`), not the rate alone.
5. Look at failures on train and validation reports with `get_eval_attempt` (screenshots and actions after `after`).
   Held-out attempts are sealed: nobody reads them, so do not try.
6. Compare: `compare_reports` with the two report ids (same version). If `interval_overlaps_first` is true, the
   difference is not measurable: say so and give both rates with intervals. Never call an overlap a win.

Cancel with `cancel_eval_report` only after the user agrees (`confirm: true`). A 403 names the scope the key lacks
(`evals:write` to start one); tell the user how to get a key with it rather than retrying.
