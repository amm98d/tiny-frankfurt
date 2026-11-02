# Agent rules (all models)

Read `INIT.md` first.

## Work loop
1. Open `TASKS.md`. Take the first task with status `todo` whose `deps` are `done` and whose `Who` is `AI`. `H` tasks: stop and tell the owner exactly what to do.
2. Set it to `doing`. Do ONLY that task. No drive-by refactors.
3. Check the task's acceptance criteria yourself (run the script, open the output).
4. Set it to `done` and add a 1–3 line note under it (what you made, file paths, gotchas).
   If stuck after 2 real attempts: set `blocked`, write why, move on.
5. Commit: `#<n>: <short summary>` (tasks are numbered #1, #2, …; old T-IDs are history).

## Hard rules
- Never spend money, sign up for services, or enter credentials. Ask the owner.
- Never re-ask questions already answered in `docs/DECISIONS.md`.
- No big generated files in git (`data/`, `out/` are gitignored). Code + configs + docs only.
- Every pipeline step is a separate script: `pipeline/NN_name.py`, reads from disk, writes to disk,
  idempotent (skips work already done unless `--force`), takes `--tiles x0_y0,x1_y0` or `--district <name>`.
- All tunable numbers live in `config/project.yaml`. No magic numbers in scripts.
- Python 3.11+, type hints, no heavy frameworks. Windows paths must work (use `pathlib`).
- If you change an architectural decision, write it in `docs/DECISIONS.md` with a reason. Big ones → ask owner.
- Keep docs short. Owner prefers brief, simple language.
