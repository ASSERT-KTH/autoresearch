# autoresearch

An unattended research loop driven by code and structured data, whose every result passes [osaudit](https://github.com/ASSERT-KTH/osaudit).

A coding agent proposes a change; `ar` commits it, refuses it if it touches anything but the declared mutable files, runs it through `osaudit run` under a time budget, keeps it if it beats the best by more than the measured noise, and records it in a ledger whatever the outcome.
The search is exploratory: it spends its data.
Each round ends with a claim: a pre-registration that `ar` writes and runs once, on held-out data that no run has read, and that osaudit proves, from the repository alone, was fixed before its data was seen.
Then the next round starts, on fresh held-out data. `ar forever` stops by itself only when the question is exhausted, meaning the agent changed nothing in `budget.plateau` attempts in a row (exit 0, after confirming what the round kept), or when the study's compute budget is spent (`budget.total_seconds`, `budget.total_runs`: exit 4, also after confirming what the round kept).

There is no skill, no prompt file and no hand-written Markdown: the objective and the walls are `autoresearch.toml`, every file `ar` writes names its JSON Schema ([assert-research-agent/schemas](https://github.com/ASSERT-KTH/assert-research-agent/tree/main/schemas)), and every rule is a refusal in code (knowledge as code, arXiv:2610.27693).

## Set up (instructions for a coding agent)

When asked to "set up autoresearch", run these steps in the repository you were pointed at (the current one by default):

1. Install `ar` and check the tools it calls:

       uv tool install git+https://github.com/ASSERT-KTH/autoresearch
       ar --version && git --version && bwrap --version && claude --version
       bwrap --ro-bind / / true    # fails where user namespaces are forbidden: see Sandbox on Ubuntu below

2. Write `autoresearch.toml` at the root of the study: the repository's root, or one of its directories (see [A study inside a repository](#a-study-inside-a-repository)). The schema is [autoresearch-v1](autoresearch/schemas/autoresearch-v1.json); the annotated example is below. Choose:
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
   If the repository has a remote `origin`, every round is pushed to it, and with `git.merge_into` merged into that branch (see [A study inside a repository](#a-study-inside-a-repository)).


## Sandbox on Ubuntu

Ubuntu 23.10 and later forbid unprivileged user namespaces through AppArmor (`kernel.apparmor_restrict_unprivileged_userns = 1`): bwrap is installed but fails at start (`setting up uid map: Permission denied`), and every sandboxed run and agent with it. `ar doctor` says so (`doctor/sandbox`) and prints the narrowest fix for the host:

- where the distribution ships a profile for bwrap (`/etc/apparmor.d/bwrap-userns-restrict`, Ubuntu 24.10 and later), load it: `sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict`;
- otherwise (Ubuntu 24.04), install the profile `ar` ships, which lets `/usr/bin/bwrap` alone create user namespaces, as Ubuntu's own `/etc/apparmor.d/flatpak` does: `sudo install -m644 <ar>/templates/apparmor-bwrap /etc/apparmor.d/bwrap && sudo apparmor_parser -r /etc/apparmor.d/bwrap` (`ar doctor` prints the path).

Setting the sysctl to 0 works too, and is weaker: it lifts the restriction for every program.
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
sandbox_share = []          # what a sandboxed run keeps: "net", "dbus" (unset: "net"; see Limits)

[budget]
run_seconds = 120
iterations = 20             # attempts per `ar loop`
plateau = 8                 # a loop stops after 8 attempts in a row without a keep
total_seconds = 172800      # optional: the study's total run time (attempts, baselines, confirmations)
total_runs = 2000           # optional: its total runs of run.command (seeds); set both before the first attempt

[data]
explore = "data/val.jsonl"                 # every attempt is measured on it
confirm = "data/holdout-{round}.jsonl"     # round k's held-out data, never read before
holdout_command = ["python3", "make_data.py", "--holdout", "{round}", "--out", "{path}"]

[agent]
backend = "claude-code"     # or "command" (any agent CLI, see Coding agents), "scripted"; binary, args (e.g. ["--model", "..."]), timeout_seconds,
                            # sandbox, writable (directories its own tooling writes)

[guard]                     # optional: must exit 0 in an attempt's worktree
command = ["python", "-m", "pytest", "-q"]

[[controls]]                # optional, repeatable: a number the run also prints, to stay in its band
name = "shuffled"
metric = "score_shuffled"   # e.g. the metric under shuffled labels: a gain there is a leak
expect = 0.0
tolerance = 0.03            # the band, for an arm's mean: expect ± tolerance

[confirm]
alpha = 0.05                # the study's false discovery rate, across all its tests
fdr = "lord++"              # each test's level from one online budget ("none": alpha each)

[git]                       # optional: see "A study inside a repository"
branch = "ar/toy"           # the study's branch (default: the current one)
merge_into = "main"         # merged into origin's main after each round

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
    ar claim ID      test a registered claim, claims/ID.toml: a law, a contradiction or a
                     prediction
    ar recheck --param NAME=VALUE   rerun every judged claim with other parameters
    ar discover [K]  a GO round becomes a phenomenon; its child ideas are vetted, exported
    ar report        results/search.json, ar/experiment.toml, REPORT.md; then osaudit
    ar next          the next round: fresh held-out data, a new baseline
    ar forever       vet, loop, confirm, report, push, merge, next, until the question is exhausted (--rounds N, --attempts N)
    ar service       install | print | status | uninstall
    ar status        compute spent (seconds, runs), the budget left, an amended budget

One line per attempt (`attempt 2: discard -0.954731 (delta -0.942216 vs threshold 0.0104527)`), `--json` for objects, nothing when there is nothing to say.
Exit status: 0 done, 1 refused (a finding; the service is not restarted), 2 cannot run (configuration, state; not restarted), 3 crashed (restarted after 15 minutes), 4 budget spent (not restarted).

## What happens

- `ar init` copies the instrument `experiments/ar_compare.py` (runs the command over seeds and arms, each run on a copy of the tree without other rounds' held-out data and, with `run.sandbox`, under bubblewrap with the study, its repository and `/tmp` out of sight; prints JSON, standard library only) and `experiments/ar_search.py` into the study, writes `osaudit.toml`, the exploration log `explore/<date>-autoresearch.md` and a report stub, commits, and measures round 0's baseline over `noise_seeds` seeds. A round's keep threshold is the larger of `min_delta` and twice the standard error of an attempt.
- `ar step` takes the head of `ideas/queue.toml`, builds the agent's payload from the configuration, the ledger and the idea (JSON; the prompt is that payload behind a header derived from it), and lets the agent edit its workspace (see Coding agents). `ar` copies the edits into a fresh worktree of the study and commits the tracked changes and the new files under `surface.mutable` (other new files, the agent's byproducts, are left out). It refuses the attempt (`rejected`) if it changes a file outside `surface.mutable` or an `ar`-owned file, adds a symlink, repeats an earlier diff, or fails the guard. Otherwise it runs `osaudit run --explore` with the instrument and keeps the commit (fast-forward) iff it beats the best by the threshold and every `[[controls]]` mean stays in its band; a better attempt that moves a control is `rejected`, with the control's value in the reason. A search that maximises one number invites the agent to game it (a generator that leaks the label, an effect that is a constant); a control measures what the metric must not gain from. The attempt's commit stays under `refs/ar/attempts/<n>` (`refs/ar/<dir>/attempts/<n>` for a study in directory `<dir>`). Its `[[attempts]]` table in `ar/ledger.toml` ([ledger-v1](autoresearch/schemas/ledger-v1.json)) records `keep`, `discard`, `rejected`, `crash` or `timeout`, with the reason. Ideas in the agent's reply become `ideas/<id>.toml` ([idea-v1](autoresearch/schemas/idea-v1.json)) and join the queue.
- `ar confirm` (round k) snapshots the round's best and its baseline as `arms/r<k>-best/` and `arms/r<k>-baseline/`, and writes `prereg/<date>-autoresearch-r<k>.md` (hypothesis, data, statistic, alpha, m = 1, go/stop/disaster). It checks the registration with `osaudit run --prereg --dry-run`; if osaudit refuses, nothing is committed. It then commits the registration and runs the two arms, paired by seed, on `data.confirm` for round k: a one-sided exact sign-flip test, GO iff p < alpha, the mean difference is positive, and the best arm's controls stay in their bands on the held-out data (the registration's go says so). The result depends on the snapshots, not on the model as it is now, so it stays fresh in later rounds.
- `ar report` summarizes the ledger in `results/search.json`, writes `ar/experiment.toml` ([experiment-v1](autoresearch/schemas/experiment-v1.json), one verdict per round; every path in it, `findings` included, is relative to the study's root) and `REPORT.md`, whose every number is a results value, and runs `osaudit`.
- `ar next` writes round k+1's held-out data with `data.holdout_command`, adds it to the exploration log's `holdout`, commits it, and measures the new baseline. A baseline whose control is out of its band stops `ar init` and `ar next`: the control is wrong, or the metric is gamed already.

## A study inside a repository

A study can be one directory of a larger repository, shared with other work: `autoresearch.toml` in that directory, `ar --root <dir>` (or `cd <dir>`). Everything `ar` does is then limited to that directory:

- every path of `autoresearch.toml` and every file `ar` writes is relative to it, and a path that leaves it (`..`, absolute) is refused;
- `ar` stages, commits and checks for a clean tree in it only: other files of the checkout, committed or not, are left as they are;
- an attempt is refused if its commit changes a file outside it; its commit is kept under `refs/ar/<dir>/attempts/<n>`;
- each attempt's worktree is a worktree of the whole repository that holds the study's files only (the others are skip-worktree entries of its index, never written to disk), so a large repository is not copied per attempt, and the repository's configuration does not change;
- the agent's workspace holds the study's files, without the held-out data; the agent's sandbox masks the repository's git directory, its main working tree, the checkout of the study and the user's session (`/run`, `~/.ssh`, `~/.gnupg`, sockets);
- runs and the guard see the study's files only: `ar doctor` finds a command that reads a file of the repository outside the study (`doctor/outside`).

`ar` commits with the repository's hooks. Run the study in a checkout of its own, on its own branch (`git worktree add -b ar/<study> DIR main`): other users of the main checkout then never see `ar` commit under them. When the repository's main branch moves constantly (other agents, sync jobs), declare both branches:

```toml
[git]
branch = "ar/<study>"     # ar refuses to run in a checkout on another branch (default: the current one)
merge_into = "main"       # after each round's push, merged into origin's main
```

After each round's report and push, `ar forever` fetches `merge_into` from origin and merges the study's branch into it, in a worktree of its own that holds the study's files only (never a checkout anyone uses): a fast-forward when it did not move, else a merge commit. The merge runs the repository's hooks (never `--no-verify`), then is pushed, never forced; a push refused because `merge_into` moved meanwhile is merged again on its new tip (3 tries). On a conflict, a refusing hook or a refused push, the merge is aborted, nothing is pushed, the worktree is removed, and `ar forever` stops (exit 1) with what to do: merge `origin/<merge_into>` into the study's branch in its checkout, resolve, commit, and start `ar forever` again; it merges the confirmed round before it starts the next one. The next round's held-out data is written only after the merge, so `merge_into` never holds unspent held-out data. `ar doctor` finds a checkout on the wrong branch (`doctor/branch`) and an `origin` that does not answer (`doctor/merge`).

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

## One false-discovery budget

`ar forever` makes confirmatory tests without end. At a fixed level of 0.05 each, 100 rounds without a real effect still produce about 5 GOs, mixed in with the claims people actually read. So every confirmatory test (a round's confirmation, a contradiction) takes its level from LORD++ (Ramdas et al., NeurIPS 2017), over all earlier tests of the study.

- The tests are recorded as `[[tests]]` in `ar/ledger.toml`, and the pre-registration records how its level was set (`online_fdr`).
- The expected share of false discoveries among everything the study reports stays at or below `confirm.alpha`.
- Each discovery earns wealth back. A study that finds nothing tests at ever smaller levels: `ar doctor` reports when `run.confirm_seeds` can no longer reach the next level (`doctor/power`).

## Claims that could be refuted

A claim is a file `claims/<id>.toml` ([claim-v1](autoresearch/schemas/claim-v1.json)), committed before its test and never edited after. `ar claim ID` refuses one that is uncommitted or changed. The test runs `experiments/ar_claim.py`, pinned like the other instruments, under osaudit.

- **law**: a functional form over points (e.g. checkpoints of one model family, `x` = parameter count). The form is linear in its `basis` functions, on the identity or log scale; a power law is `basis = ["1", "log(x)"]` with `y = "log"`.
  - `ar` fits the form and each `alternatives` form on the `fit` points only, in an exploratory run.
  - It refuses to register a law whose prediction intervals at the `heldout` points are wider than `max_width`: such a law could not be refuted.
  - It pre-registers the intervals and only then measures the held-out points. Verdict: `refuted` if a held-out mean leaves its interval or an alternative predicts better, `holds` otherwise.
  - A law tests a prediction, not a null, so it does not spend the false-discovery budget; its error rate is its interval level.
- **contradiction**: a published claim, with the `paper`'s full-text `url` and a verbatim `quote` that `ar` checks in it, the paper's effect `d0`, the `paper_setting` (positive control) and the `attacked_setting`. One-sided t-tests over `seeds` decide the verdict, each branch at half the test's level:
  - `contradicts` requires all three: the positive control reproduces the paper's sign; the design has `power` at `d0`; and the attacked effect is within `margin` of zero (TOST) or has the opposite sign;
  - `supports` if the attacked effect has the paper's sign;
  - `inconclusive` otherwise.

  An underpowered null, or a setup that cannot reproduce the paper, never counts as a contradiction.
- **prediction**: a committed `predictor` (e.g. which wrong answer a model gives, and where the right one is lost) and committed `baselines` (e.g. the majority wrong answer). The `command` scores one predictor on the items a seed draws, labelled by execution. The test draws `seeds` with `secrets` at run time, after the registration, and runs an exact one-sided sign-flip test against each baseline, paired by seed. `predicts` only if it beats every baseline (an intersection-union test, no correction); otherwise `no better`. Its level comes from the false-discovery budget.

A claim's `params` (e.g. `model = "Qwen2.5-Coder-7B"`) are substituted as `{model}` in its command. `ar recheck --param model=Qwen2.5-Coder-14B` reruns every judged claim's test with that value, exploratory, on seeds the claim's own test never used. It writes `results/recheck-<label>-<id>.json` and prints each verdict. A claim whose verdict flips is never edited: `ar` registers a new one, `claims/<id>-<label>.toml` with the new value, which `ar claim` then tests.

## From phenomenon to knowledge

A round that ends GO confirmed an effect, not an explanation. With a `[discovery]` table (and `[novelty]`), `ar forever` runs `ar discover` after each GO round:

1. The reader gets the diff between the round's two arms and the confirmed comparison.
2. It names the phenomenon in one sentence (`claims/phenomenon-r<k>.toml`, kind phenomenon, judged by its round) and proposes at most `children` child ideas, each with the claim it would make: an explanation, a law, a contradiction, a test of generality.
3. Each child is vetted (Novelty first). Only the survivors are copied, as idea-v1 files, into `export`, another project's idea folder, and appended to its `queue.toml` (idea-queue-v1). Fields a project adds to idea-v1 for itself are not written.

```toml
[discovery]
children = 3
export = "../latent-programs/latent-space/ideas"   # optional
```

## Coding agents

A backend implements `run(worktree, payload, timeout) -> AgentRun` and registers a name (`autoresearch/_agents/`).

- `claude-code`: `claude -p PROMPT --output-format json --dangerously-skip-permissions`, in the agent's workspace: a fresh git repository with the attempt's files, without any held-out file and without the study's history (which holds them). `ar` copies its edits back into a worktree of the study, then commits and judges them. Under bubblewrap (`agent.sandbox`, default true), the filesystem is read-only except the workspace and the agent's state directories (`~/.claude`, `~/.cache`, ...). `/tmp` is empty. The user's session is out of reach: `/run` is empty (no session bus, so no systemd to start a process outside the sandbox; no docker, ssh or gpg agent), `~/.ssh` and `~/.gnupg` are hidden, and so is every socket an environment variable names: a socket on a read-only mount still accepts connections. Every round's held-out data is an empty file, and the study's `.git` an empty directory. No Python bytecode is written: a stale `.pyc` once made a live agent read three edits as one score. The agent can edit nothing but its workspace, and cannot read the held-out data. The agent runs outside `ar`'s virtualenv (PATH without it). The network stays up, for the API. Transcripts go to `$XDG_STATE_HOME/autoresearch/<study>/`.
- `command`: any agent CLI, given as its whole argv in `agent.args` (`~` expanded). The prompt goes on its standard input; its reply is its standard output, whose last JSON object is parsed (the CLI must print the reply itself, not a JSON envelope around it). Workspace, timeout, transcript (`<attempt>.txt`, its stdout) and sandbox are those of `claude-code`, so the CLI has no keyring (no session bus): `agent.secrets` names the keys it may read, as `[service, username]` pairs. `ar` reads them from the keyring outside the sandbox and hands them over in memory (never in argv, the environment or a file on disk); inside, Python's `keyring` (the library and the `keyring` command) serves them read-only, and no other key. `agent.writable` names what else the CLI writes. Example, a non-interactive agent on top of a tiered model router:

      [agent]
      backend = "command"
      args = ["~/bin/agent.py", "--tier", "hard"]   # prompt on stdin, final reply on stdout
      secrets = [["openrouter", "api_key"]]   # keyring keys it reads: [service, username]
      timeout_seconds = 1800

  `ar doctor` checks that `args[0]` exists and makes one real turn in the sandbox: a write it forbids (a log directory outside `~/.cache`, `~/.config`, `~/.local/state`, `~/.local/share`) shows there, and goes into `agent.writable`.
- `scripted`: replays a JSON list of edits (`agent.args = ["script.json"]`), for tests and dry runs.

## Limits

- Training data that every attempt reads is spent like the explore data, so it cannot be an input of a confirmation; in the toy, the training rows are generated in code by the frozen `prepare.py`.
- An arm is its mutable files laid over the current tree: a file the search added stays in both arms.
- A round without a keep searches again, at the agent's cost, until the agent changes nothing `budget.plateau` times in a row: bound it with `--attempts`, `budget.total_seconds` or `budget.total_runs`, or stop the service. The budget counts the runs of attempts, baselines and round confirmations (as `ar/ledger.toml` records them, `seconds` and `runs`), not claims' runs nor the agent's own time. A run under way when the budget is reached finishes, and `ar forever` records `stopped` in the ledger. A raised budget lets it start again, and `ar status` reports the change as an amendment.
- At confirmation, the arms' code runs in the same process as the evaluation, which reads the round's held-out data: code that reads its own evaluation data (its arguments, the evaluator's memory) cannot be walled off, only caught by reading the kept diffs (`git log refs/ar/attempts`, or `refs/ar/<dir>/attempts`). Every other held-out file is out of its sight, and no run during the search sees any.
- `run.sandbox_share` opens walls, and each is a way out for code that runs on `ar`'s host (the wrapper, and any attempt's code that it runs locally rather than remotely):
  - `dbus`: the session bus reaches the user's services, which act outside the sandbox: the keyring hands out every secret it holds, and `systemd --user` can start a command that reads any file, held-out data included. Share it only with a frozen wrapper that runs the mutable code elsewhere.
  - `net`: the run can send what it sees anywhere, and reach services on the host's loopback (a local file server, an SSH daemon with the user's keys) that read files outside the sandbox.
  - On the remote machine, the mutable code sees what the wrapper sends: the run's copy (never another round's held-out data), and whatever earlier runs left there. A wrapper sends the copy only, to a fresh directory per run.
- With `[run.remote]`, the attempt's code runs on the host unsandboxed, as the ssh user. It sees its own copy and every earlier run directory under `workdir`. Those directories include confirmations, whose copies hold their round's held-out data, which is spent once confirmed. A round's held-out data reaches the host only at its confirmation, after that round's search.

  Unset, `run.sandbox_share` is `["net"]`: a sandboxed run keeps the network, never the bus unless declared. Declare `[]` unless the run needs the network.
- The agent's sandbox keeps the network, for its API: the agent can send what it sees anywhere and reach services on the host's loopback, and abstract Unix sockets (an X server's, `@/tmp/.X11-unix/X0`) live in the network namespace, out of reach of any mount. It reads the keys `agent.secrets` hands it.

## Runs on a remote GPU

When the evaluation needs a GPU that `ar`'s host does not have, declare the host: every run of `run.command` then executes there, never on `ar`'s host.

```toml
[run.remote]
host = "gpu-box"            # an ssh destination (an alias of ~/.ssh/config), non-interactive
workdir = "ar-runs"         # on the host: one fresh directory per arm and run
launch = "nice -n 10 {cmd}" # optional: what the job runs under (a site's job runner); it must
                            # run {cmd} to its end, in the foreground
```

For each arm, the instrument (`experiments/ar_compare.py`) makes the copy it would run locally (without other rounds' held-out data) and sends it with `rsync` to `<workdir>/<$OSAUDIT_NOW>-<random>/`, along with a `MANIFEST` of every file's sha256. On the host, the manifest is checked (`sha256sum -c`) before anything runs. One detached job (`setsid nohup`) then runs the arm's seeds in sequence: each writes `out-<seed>.json`, and the job writes `rc` when done. The instrument polls `rc` over ssh and retries a dropped connection, so a run outlives its connection. Past seeds × `budget.run_seconds`, it kills the job's process group. It fetches the outputs and reads each seed's metric and controls as for a local run. Each arm of the results file records `remote: {host, dir, manifest_sha256}`, and `ar/experiment.toml` names the host. The remote directory stays, for inspection.

The attempt's code never runs on `ar`'s host, so the sandbox needs neither the network nor the session bus: ssh and rsync run in the instrument, outside any jail, with the user's ssh agent. `ar doctor` runs one seed there, end to end (`doctor/remote`). The host needs `sh`, `setsid`, `sha256sum`, `rsync` and the run's own tools.

Without `[run.remote]`, a frozen wrapper in `run.command` can do the same by hand. Under `run.sandbox` it then needs `sandbox_share = ["net", "dbus"]` (network, and the keyring through the bus), and each is a way out (see Limits). With `sandbox_share = []`, a run gets neither: it has its own empty network namespace and none of the session's sockets.

## License

MIT
