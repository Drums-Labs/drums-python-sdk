---
name: drums-tasks
description: Use when the user wants to write tasks for a Drums project (an instruction, a starting desktop, a checker and a reference solution), validate and upload a task file, prove each checker with near misses, or freeze task set versions for training and evaluation.
---

# Write tasks with checkers

Read the resource `drums://docs/task-format` first.

## Write

1. `create_environment` (the desktop) and `create_verifier` (the checker), or reuse them from `list_environments`
   and `list_verifiers`.
2. For each task write the instruction, the setup and a checker that scores the **end state**, plus a reference
   solution in `expected.gold_actions`. Add rules in `setup.osworld_task.drums_rules`: `require_done: true`, and
   `terminal: "blocked"` when a shell could write the answer directly.
3. In a file, check it before sending anything: `drums tasks validate tasks.json` (no network). Then
   `drums tasks upload tasks.json --project P` (safe to run again), or `create_project_task` per task.

## Prove every checker with near misses

The worker checks each draft task: the reference must score 1, doing nothing must score 0, and the passing end state
must score the same five more times. That proves the checker accepts the right answer. It does not prove the
checker rejects a wrong one.

For every task, write one or two **near misses**: almost-right solutions (the wrong folder, a typo in the value, one
of three files, the right value in the wrong cell) as separate draft tasks whose `gold_actions` are the near miss.
Watch them with `get_project_task` / `recheck_task`. Each near miss must stay draft with the reference failing. A
near miss that becomes ready means the checker accepts a wrong answer: tighten the checker and check again. Report
to the user which near misses you tried and what they showed. Delete near-miss tasks or keep them out of the frozen
sets.

## Freeze

When the tasks of a split are ready, `freeze_task_set_version` with `split` (`train`, `validation`, `held_out`).
Only frozen versions can be evaluated or trained on. Held-out content is sealed when saved: nobody, including you,
reads it back, so keep near misses and drafts out of it.
