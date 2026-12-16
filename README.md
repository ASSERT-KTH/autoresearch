# autoresearch

A research loop driven by code and structured data, whose every result passes [osaudit](https://github.com/ASSERT-KTH/osaudit).

A coding agent proposes a change; `ar` commits it, refuses it if it touches anything but the declared mutable files, runs it through `osaudit run` under a time budget, keeps it if it beats the best by more than the measured noise, and records it in a ledger whatever the outcome.
The search is exploratory: it spends its data.
Its result becomes a claim only through a pre-registration that `ar` writes and runs once, on data the search never read; `osaudit` then proves, from the repository alone, that the claim was fixed before its data was seen.

There is no skill, no prompt file and no hand-written Markdown: the objective and the walls are `autoresearch.toml`, every file `ar` writes names its JSON Schema ([assert-research-agent/schemas](https://github.com/ASSERT-KTH/assert-research-agent/tree/main/schemas)), and every rule is a refusal in code (knowledge as code, arXiv:2610.27693).

## Install

    uv venv && uv pip install -e '.[dev]'

Needs `git`, and `bwrap` (bubblewrap) for the sandboxed agent.

## Usage

A study is a git repository with an `autoresearch.toml` ([autoresearch-v1](autoresearch/schemas/autoresearch-v1.json)); see [examples/toy](examples/toy):

```toml
schema = "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/autoresearch-v1.json"

[objective]
metric = "score"            # key of the JSON object the run command prints
direction = "max"
min_delta = 0.001           # smallest gain worth keeping, before the noise floor

[surface]
mutable = ["train.py"]                                    # the only files an attempt may change
frozen = ["prepare.py", "experiments/eval.py", "data/*"]  # unchanged since the baseline

[run]
command = ["python", "experiments/eval.py", "--seed", "{seed}", "{data}"]
seeds_per_attempt = 1
noise_seeds = 5
confirm_seeds = 10

[budget]
run_seconds = 120
iterations = 20
plateau = 8                 # stop after 8 attempts in a row without a keep

[data]
explore = "data/val.jsonl"  # every attempt is measured on it
confirm = "data/test.jsonl" # held out: read once, by the confirmation

[agent]
backend = "claude-code"     # or "scripted"; binary, args, timeout_seconds, sandbox

[confirm]
alpha = 0.05
```

Then, in the study:

    ar init       # instruments, osaudit.toml, exploration log; noise floor of the baseline
    ar loop       # attempts until budget.iterations or budget.plateau
    ar step       # one attempt
    ar confirm    # pre-register, then run best vs baseline on the held-out data: GO or STOP
    ar report     # results/search.json, ar/experiment.toml, REPORT.md; then osaudit

One line per attempt (`attempt 3: discard -0.954731 (delta -0.942216 vs threshold 0.0104527)`), `--json` for objects, nothing when there is nothing to say; `ar report` prints osaudit's findings, so it is silent when the study is clean.
Exit status: 0 done, 1 refused (a finding, nothing to confirm), 2 cannot run (configuration, state).

## What happens

- `ar init` copies the instrument `experiments/ar_compare.py` (runs the command over seeds and arms, prints JSON, standard library only) and `experiments/ar_search.py` into the study, writes `osaudit.toml`, the exploration log `explore/<date>-autoresearch.md` (holdout: `data.confirm`) and a report stub, commits, and measures the baseline over `noise_seeds` seeds. The keep threshold is the larger of `min_delta` and twice the standard error of an attempt.
- `ar step` takes the head of `ideas/queue.toml`, builds the agent's payload from the configuration, the ledger and the idea (JSON; the prompt is that payload behind a header derived from it), and lets the agent edit a fresh worktree. `ar` commits the edit, then refuses it (`rejected`) if it changes a file outside `surface.mutable`, a frozen or `ar`-owned file since the baseline, adds a symlink, repeats an earlier diff, or fails the optional `[guard] command`. Otherwise it runs `osaudit run --explore` with the instrument and keeps the commit (fast-forward) iff it beats the best by the threshold. The attempt's commit stays under `refs/ar/attempts/<n>`; its `[[attempts]]` table in `ar/ledger.toml` ([ledger-v1](autoresearch/schemas/ledger-v1.json)) records `keep`, `discard`, `rejected`, `crash` or `timeout`, with its reason. Ideas in the agent's reply become `ideas/<id>.toml` ([idea-v1](autoresearch/schemas/idea-v1.json)) and join the queue.
- `ar confirm` copies the baseline's mutable files to `arms/baseline/`, writes `prereg/<date>-autoresearch.md` (hypothesis, data, statistic, alpha, m = 1, go/stop/disaster), checks it with `osaudit run --prereg --dry-run` (refused: nothing is committed), commits it, and runs the best commit against the baseline on `data.confirm`, paired by seed, with a one-sided exact sign-flip test. GO iff p < alpha and the mean difference is positive.
- `ar report` summarizes the ledger in `results/search.json`, writes `ar/experiment.toml` ([experiment-v1](autoresearch/schemas/experiment-v1.json)) and `REPORT.md`, whose every number is a results value, and runs `osaudit`.

## Coding agents

A backend implements `run(worktree, payload, timeout) -> AgentRun` and registers a name (`autoresearch/_agents/`).

- `claude-code`: `claude -p PROMPT --output-format json --dangerously-skip-permissions`, in the worktree. Under bubblewrap (`agent.sandbox`, default true) the filesystem is read-only but the worktree and the agent's state directories (`~/.claude`, `~/.cache`, ...), `/tmp` is empty, the held-out data is an empty file, the study's `.git` an empty directory, and no Python bytecode is written (a stale `.pyc` once made a live agent read three edits as one score): the agent can edit nothing but its worktree, and cannot read the confirmation data. The network stays up, for the API. Transcripts go to `$XDG_STATE_HOME/autoresearch/<study>/`.
- `scripted`: replays a JSON list of edits (`agent.args = ["script.json"]`), for tests and dry runs.

## Limits

- osaudit reads printed numbers without their sign: `ar report` declares a `[[numbers.derive]]` `0 - <value>` for every negative value it prints, so the digits are still traced.
- Training data that every attempt reads is spent like the explore data, so it cannot be an input of the confirmation; in the toy, the training rows are generated in code by the frozen `prepare.py`.
- The baseline arm is the baseline's mutable files laid over the best commit's tree: a file the search added stays in both arms.

## License

MIT
