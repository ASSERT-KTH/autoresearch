# autoresearch

An unattended research loop driven by code and structured data, whose every result passes [osaudit](https://github.com/ASSERT-KTH/osaudit).

A coding agent proposes a change; `ar` commits it, refuses it if it touches anything but the declared mutable files, runs it through `osaudit run` under a time budget, keeps it if it beats the best by more than the measured noise, and records it in a ledger whatever the outcome.
The search is exploratory: it spends its data.
Each round ends with a claim: a pre-registration that `ar` writes and runs once, on held-out data that no run has read, and that osaudit proves, from the repository alone, was fixed before its data was seen.
Then the next round starts, on fresh held-out data. `ar forever` stops by itself only when the question is exhausted: the agent changed nothing in `budget.plateau` attempts in a row (exit 0, after confirming what the round kept).

There is no skill, no prompt file and no hand-written Markdown: the objective and the walls are `autoresearch.toml`, every file `ar` writes names its JSON Schema ([assert-research-agent/schemas](https://github.com/ASSERT-KTH/assert-research-agent/tree/main/schemas)), and every rule is a refusal in code (knowledge as code, arXiv:2610.27693).

## Set up (instructions for a coding agent)

When asked to "set up autoresearch", run these steps in the repository you were pointed at (the current one by default):

1. Install `ar` and check the tools it calls:

       uv tool install git+https://github.com/ASSERT-KTH/autoresearch
       ar --version && git --version && bwrap --version && claude --version
       bwrap --ro-bind / / true    # fails where user namespaces are forbidden (Ubuntu 23.10+ AppArmor)

2. Write `autoresearch.toml` at the repository root. The schema is [autoresearch-v1](autoresearch/schemas/autoresearch-v1.json); the annotated example is below. Choose:
   - `objective.metric`: a number that the repository's evaluation prints as a JSON key;
   - `surface.mutable`: the files the search may change;
   - `surface.frozen`: the evaluation and the data;
   - `run.command`: one evaluation, with `{seed}` and `{data}` in it;
   - `data.explore`: the data the search measures on;
   - `data.confirm` and `data.holdout_command`: the held-out data of round `{round}`, and the command that writes fresh held-out data for each round.

   Commit the configuration, the data and any wrapper script.
   If the repository has no measurable objective, make a demonstration study instead: `ar new toy ~/autoresearch-toy && cd ~/autoresearch-toy`.

3. Run the checks and fix every finding (each line says how), until it prints nothing. It runs the evaluation once and the agent for one tiny turn, sandboxed as in an attempt:

       ar doctor

4. Start the loop as a user service, restarted if it crashes:

       ar service install        # prints the unit name; `ar service print` shows the unit
       ar service status         # active
       journalctl --user -u <unit name> -f

   Without systemd, run `ar forever` under any supervisor (the `ExecStart` of `ar service print`).

5. Tell the user the unit name, that `REPORT.md` and `ar/ledger.toml` grow with every round, and that `ar service uninstall` stops it.
   If the repository has a remote `origin`, every round is pushed to it.

## The study

```toml
schema = "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/autoresearch-v1.json"

[objective]
metric = "score"            # key of the JSON object the run command prints
direction = "max"
min_delta = 0.001           # smallest gain worth keeping, before the noise floor

[surface]
mutable = ["train.py"]                                                    # all an attempt may change
frozen = ["prepare.py", "make_data.py", "experiments/eval.py", "data/*"]  # never changed by an attempt

[run]
command = ["python", "experiments/eval.py", "--seed", "{seed}", "{data}"]
seeds_per_attempt = 1
noise_seeds = 5
confirm_seeds = 10
sandbox = true              # every run under bubblewrap, out of sight of the held-out data

[budget]
run_seconds = 120
iterations = 20             # attempts per `ar loop`
plateau = 8                 # a loop stops after 8 attempts in a row without a keep

[data]
explore = "data/val.jsonl"                 # every attempt is measured on it
confirm = "data/holdout-{round}.jsonl"     # round k's held-out data, never read before
holdout_command = ["python3", "make_data.py", "--holdout", "{round}", "--out", "{path}"]

[agent]
backend = "claude-code"     # or "scripted"; binary, args (e.g. ["--model", "..."]), timeout_seconds,
                            # sandbox, writable (directories its own tooling writes)

[guard]                     # optional: must exit 0 in an attempt's worktree
command = ["python", "-m", "pytest", "-q"]

[confirm]
alpha = 0.05

[novelty]                   # optional: novelty before design (see "Novelty first")
min_papers = 3              # papers read in full a precheck cites, unless novel to our knowledge
fresh_days = 7              # an older precheck is redone before launch
search = [["python3", "/path/to/scholar-harvest/paper_search.py"]]  # Semantic Scholar, + web

[novelty.reader]            # the reader agent: keys of [agent] overriding it
timeout_seconds = 1500
```

The held-out data must be new observations: never derived from data a run has read, or osaudit refuses the confirmation (`study/data-reused`, `study/derived-undeclared`).
No one may be able to write them before they are drawn: the agent can read and run `data.holdout_command` (it is frozen, not hidden), so `ar doctor` runs it twice and refuses a command that writes the same data twice (`doctor/holdout`). The toy draws its seed from `secrets`.
Without `{round}` in `data.confirm` the study has one round, and `ar forever` stops once its held-out data is spent.

## Commands

    ar new toy DIR   a ready study (the toy example) in a new repository DIR
    ar doctor        what stops `ar forever` from running unattended; silent when ready
    ar init          instruments, osaudit.toml, exploration log; round 0's baseline
    ar vet [IDEA]    novelty before design: launchable, rewritten as its delta, or dropped
    ar step          one attempt (the first launchable idea of the queue)
    ar loop          attempts until budget.iterations, or budget.plateau without a keep
    ar confirm       pre-register and run the round's best vs its baseline on its held-out data
    ar report        results/search.json, ar/experiment.toml, REPORT.md; then osaudit
    ar next          the next round: fresh held-out data, a new baseline
    ar forever       vet, loop, confirm, report, push, next, until the question is exhausted (--rounds N, --attempts N)
    ar service       install | print | status | uninstall

One line per attempt (`attempt 2: discard -0.954731 (delta -0.942216 vs threshold 0.0104527)`), `--json` for objects, nothing when there is nothing to say.
Exit status: 0 done, 1 refused (a finding; the service is not restarted), 2 cannot run (configuration, state; not restarted), 3 crashed (restarted after 15 minutes).

## What happens

- `ar init` copies the instrument `experiments/ar_compare.py` (runs the command over seeds and arms, each run on a copy of the tree without other rounds' held-out data and, with `run.sandbox`, under bubblewrap with the study, its repository and `/tmp` out of sight; prints JSON, standard library only) and `experiments/ar_search.py` into the study, writes `osaudit.toml`, the exploration log `explore/<date>-autoresearch.md` and a report stub, commits, and measures round 0's baseline over `noise_seeds` seeds. A round's keep threshold is the larger of `min_delta` and twice the standard error of an attempt.
- `ar step` takes the head of `ideas/queue.toml`, builds the agent's payload from the configuration, the ledger and the idea (JSON; the prompt is that payload behind a header derived from it), and lets the agent edit its workspace (see Coding agents). `ar` copies the edits into a fresh worktree of the study and commits the tracked changes and the new files under `surface.mutable` (other new files, the agent's byproducts, are left out). It refuses the attempt (`rejected`) if it changes a file outside `surface.mutable` or an `ar`-owned file, adds a symlink, repeats an earlier diff, or fails the guard. Otherwise it runs `osaudit run --explore` with the instrument and keeps the commit (fast-forward) iff it beats the best by the threshold. The attempt's commit stays under `refs/ar/attempts/<n>`. Its `[[attempts]]` table in `ar/ledger.toml` ([ledger-v1](autoresearch/schemas/ledger-v1.json)) records `keep`, `discard`, `rejected`, `crash` or `timeout`, with the reason. Ideas in the agent's reply become `ideas/<id>.toml` ([idea-v1](autoresearch/schemas/idea-v1.json)) and join the queue.
- `ar confirm` (round k) snapshots the round's best and its baseline as `arms/r<k>-best/` and `arms/r<k>-baseline/`, and writes `prereg/<date>-autoresearch-r<k>.md` (hypothesis, data, statistic, alpha, m = 1, go/stop/disaster). It checks the registration with `osaudit run --prereg --dry-run`; if osaudit refuses, nothing is committed. It then commits the registration and runs the two arms, paired by seed, on `data.confirm` for round k: a one-sided exact sign-flip test, GO iff p < alpha and the mean difference is positive. The result depends on the snapshots, not on the model as it is now, so it stays fresh in later rounds.
- `ar report` summarizes the ledger in `results/search.json`, writes `ar/experiment.toml` ([experiment-v1](autoresearch/schemas/experiment-v1.json), one verdict per round) and `REPORT.md`, whose every number is a results value, and runs `osaudit`.
- `ar next` writes round k+1's held-out data with `data.holdout_command`, adds it to the exploration log's `holdout`, commits it, and measures the new baseline.

## Novelty first

With `[novelty]`, an idea that would make a new claim (purpose `open-question`, `explanation`, `external-validity`; every idea the agent proposes) states its `claim` in one sentence, and is tried only once that claim survives a literature check that `ar` verifies. Checking before design, not at write-up, spends one reader turn per idea instead of the compute of an experiment whose result a paper already has.

- `ar vet` gives the claim to a reader agent (`[novelty.reader]`, a separate session from the proposer: an idea is never graded by its author). The reader searches with the `novelty.search` commands and its own web search, reads the closest open-access papers in full, and replies with an idea-v1 `precheck`: queries, papers (full-text `url`, `location`, verbatim `quotes`), a verdict on the novelty scale, `known` and `ours`.
- `ar` trusts the evidence, not the reader. It refuses a precheck unless:
  - it is valid and dated within `fresh_days`;
  - it cites `min_papers` papers, unless the verdict is `novel to our knowledge`;
  - every `url` is of a type that agents read in full and `ar` can fetch (`autoresearch/data/readable.json`, vendored from [webfetch-papers](https://github.com/monperrus/webfetch-papers) by `scripts/vendor_readable.py`: arXiv HTML and PDF, ar5iv, ACL Anthology, NeurIPS, PLOS ONE, F1000Research, Internet Archive), never an abstract page;
  - `ar` fetched it itself, its text is at least 15,000 characters, and every quote is in that text. Matching ignores Unicode compatibility forms, typographic quotes and dashes, whitespace and line-end hyphenation.

  A refused precheck goes back to the reader with the refusals (`novelty.tries` turns).
- A verified precheck is written into the idea with `verified`: the sha256 of each text, kept as `lit/<sha256>.txt`, and the digest of the precheck. `ar doctor` finds a precheck edited after verification, or one whose texts no longer hold its quotes (`doctor/precheck`).
- The verdict decides:
  - a label outside `known`, `known, new setting` and `new method, known result`: the idea is launchable;
  - `known, new setting`: the idea is dropped, and the reader's `rewrite` (the claim restated as its delta) becomes a new idea, vetted in its turn;
  - anything else: the idea is dropped with its verdict.

  After `novelty.max_vets` refused vets, an idea is dropped as unverifiable.
- `ar step` launches the first launchable idea of the queue; `ar forever` vets `novelty.per_round` pending ideas before each loop.

## Coding agents

A backend implements `run(worktree, payload, timeout) -> AgentRun` and registers a name (`autoresearch/_agents/`).

- `claude-code`: `claude -p PROMPT --output-format json --dangerously-skip-permissions`, in the agent's workspace: a fresh git repository with the attempt's files, without any held-out file and without the study's history (which holds them). `ar` copies its edits back into a worktree of the study, then commits and judges them. Under bubblewrap (`agent.sandbox`, default true), the filesystem is read-only except the workspace and the agent's state directories (`~/.claude`, `~/.cache`, ...). `/tmp` is empty. Every round's held-out data is an empty file, and the study's `.git` an empty directory. No Python bytecode is written: a stale `.pyc` once made a live agent read three edits as one score. The agent can edit nothing but its workspace, and cannot read the held-out data. The agent runs outside `ar`'s virtualenv (PATH without it). The network stays up, for the API. Transcripts go to `$XDG_STATE_HOME/autoresearch/<study>/`.
- `scripted`: replays a JSON list of edits (`agent.args = ["script.json"]`), for tests and dry runs.

## Limits

- Training data that every attempt reads is spent like the explore data, so it cannot be an input of a confirmation; in the toy, the training rows are generated in code by the frozen `prepare.py`.
- An arm is its mutable files laid over the current tree: a file the search added stays in both arms.
- A round without a keep searches again, at the agent's cost, until the agent changes nothing `budget.plateau` times in a row: bound it with `--attempts` or stop the service.
- At confirmation, the arms' code runs in the same process as the evaluation, which reads the round's held-out data: code that reads its own evaluation data (its arguments, the evaluator's memory) cannot be walled off, only caught by reading the kept diffs (`git log refs/ar/attempts`). Every other held-out file is out of its sight, and no run during the search sees any.

## License

MIT
