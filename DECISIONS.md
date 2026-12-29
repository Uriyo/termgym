# Decision log

Critical decisions made while building TermGym, and why. Newest at the bottom. A reversed decision stays here, marked as superseded.

## Setup (2026-12-29)

**D1. Terminal and file-operation tasks as the domain.**
The result can be checked exactly from the final files, tasks are cheap to run, and thousands can be generated.
*Alternatives:* SQL agent, code repair.

**D2. Python 3.12, managed by uv, with no runtime dependencies in the core.**
The Mac's default Python 3.15 is too new for some ML libraries needed in M5. A core without dependencies can be imported into any training stack without version conflicts.

**D3. Docker is the only sandbox. The planned `LocalSandbox` was dropped.**
A temp folder does not contain anything: a model that runs `rm -rf ~` would delete real files. Its Mac tools also behave differently from the Linux ones used in evals. Fast tests use an in-memory fake instead.
*Cost:* Docker must be running to run an episode.

**D4. colima rather than Docker Desktop.**
It is free, lightweight and scriptable. On a Mac, containers also run inside a VM, which adds a second layer between the agent and the host.

## Sandbox (2026-12-29)

**D5. One container per episode, locked down.**
No network, read-only system files, non-root user, no Linux capabilities, and limits on memory, CPU, processes and disk. The network stays off so that agents cannot leak data or look up answers. The base image is pinned by digest, though the few `apt` packages on top of it are not.

**D6. Grading happens on the host, from a paused container.**
The workspace is copied out with `docker cp` and parsed in memory, so no tool the agent could have tampered with takes part. Pausing first stops background processes from changing files mid-read. Reads are capped, because a sparse file can claim a terabyte while using no disk.
*Detail:* `/workspace` is a tmpfs-backed volume, not `--tmpfs`, which `docker cp` cannot read.

## Grading (2026-12-29)

**D7. Goals and protected files come from the same recorded operations as the expected result.**
A generator says "move this, delete that", and the builder derives everything else. Separate hand-written checks could drift out of step with the answer. The builder rejects a task if any goal is already met at the start (free points) or if nothing is protected (bulk shortcuts would go unpunished).

**D8. Reward: 1.0 if exact, 0 after any damage or data loss, otherwise at most 0.5 in proportion to goals met.**
The first plan was a weighted sum of checks. That would pay an agent for doing nothing, since "nothing was damaged" would earn points. Zero credit after damage makes "delete everything" worthless, and the 0.5 cap means finishing always beats stopping early. Binary reward is still available as `Grade.passed`, for the M5 ablation.

**D9. Not graded: empty folders, modification times, and the permissions of files the agent had to move.**
Correct solutions can differ on these, and the instructions do not mention them. Failing an agent on an unstated rule would make the benchmark unfair.

**D10. An infrastructure failure raises an error and is never scored 0.**
Mixing crashes with wrong answers would bias eval results and teach the wrong thing in training.

**D11. Running out of steps still grades the files as they are.**
The final state is what matters. The stop reason is recorded, so "never submitted" can be reported separately.

## Tasks (2026-12-29)

**D12. The oracle solves the task by following the instructions, not by replaying the answer.** *(Exception: D23.)*
It works out what to do from the files in the container. If the instructions, generator and expected result disagree, the oracle fails and the bug shows up.

**D13. Cheats get insider knowledge, and must be seen to run.**
The exploit agents know the output paths. If they score 0 even with that head start, a real model using the same trick will too. Validation also requires each cheat's command to succeed, because one that crashed would score 0 and prove nothing.

**D14. Dates in instructions are absolute and in UTC.**
"Older than 30 days" would change meaning depending on when the task is run.

**D15. Generator output is versioned.**
`GENERATOR_VERSION` is part of the random seed and is stored on every task. A test with known digests fails if output changes by accident, so results from different versions are never compared unknowingly.

**D16. Each command runs in a fresh shell, always starting in the workspace.**
`cd` and variables do not carry over. This is simpler, and a hung or broken shell cannot spoil the rest of an episode.
*Cost:* it is less like a real terminal, so agent prompts must say so.

## Milestone 2 (2026-12-29)

**D17. The container's main process runs as root, and agent commands run as a normal user.**
In M1 both ran as the same user, so an agent could kill its own container with `kill -9 -1`. Under D10 that counted as an infrastructure failure, which let a failing agent swap its 0 for a dropped episode. The agent can no longer signal the main process. Root here still has no Linux capabilities.

**D18. Outputs are compared by meaning, not byte for byte.**
Reports, configs and archives have many correct forms (key order, spacing, compression). Values and types must still match exactly: `1`, `"1"` and `true` are all different.

**D19. Guards protect the rest of a file that the agent has to edit.**
A goal says what must change and a guard says what must survive. Breaking a guard counts as damage, so replacing a whole config with only the requested keys scores 0.

**D20. Config tasks use JSON, INI and TOML, but not YAML.**
Python can parse the first three without extra packages, which keeps the core free of dependencies (D2).

**D21. Files written by an agent are treated as hostile when parsed.**
Unpacked size and member count are capped, only common compression methods are accepted, and any parsing error means "wrong answer". Otherwise a small zip bomb could crash a training run.

**D22. Repaired scripts are graded by running them on hidden inputs in a fresh sandbox.**
Many fixes are valid, so comparing text would be unfair. The hidden inputs never enter the agent's own container. A script earns credit only if it passes every case. A test also checks that the hidden inputs catch each planted bug by itself; it found one "bug" that did no harm, which has been replaced.

**D23. The script-repair oracle writes the known correct script.**
This is an exception to D12, since no simple program can debug code. The expected outputs are computed separately in Python, so a wrong reference script would still be caught.

**D24. Tasks can include a lazy shortcut that must not pass.**
Examples are ignoring the date condition, or matching ERROR anywhere in a line. This shows that the tricky part of a task matters. Shortcuts may earn partial credit, because they do some real work. `organize` and `multi_step` have none.

**D25. The house rules are stated in every instruction.**
Leaving extra files behind has cost points since M1, but no instruction said so. An agent should not lose points on a rule it was never told.

**D26. Train, dev and test use separate seed ranges, and two families are held out of training.**
`dedupe` and `repair_script` measure transfer to new kinds of work. They were picked because they differ most from the others: one needs content comparison, the other debugging.

**D27. A benchmark is a list of task ids and digests, not a copy of the files.**
Tasks are regenerated from seeds, and loading fails if any digest differs. That keeps it small and makes silent changes impossible. A frozen version is never edited; changes need a new version.

**D28. Starting archives are stored without compression.**
Compressed bytes can differ between zlib versions, which would break identical starting files across machines.

## Milestone 3 (2026-12-29)

**D29. One event log drives every view of a run.**
The runner appends events such as "phase started" and "episode finished" to a file. The terminal view, the live web page and `termgym status` all read it. They can never disagree, and the history survives a crash.

**D30. A run has five visible phases: preflight, run, retry, analyse, report.**
Each shows its state, duration and a one-line result. Preflight checks everything that is free to check (config, sandbox, benchmark, model access), so a bad key or model name fails before any money is spent.

**D31. The live page is a plain HTML file that reloads itself, with no server and no scripts.**
Nothing to install or keep running, and the same file becomes the final report. Pages show text written by agents, so all of it is escaped and scripts are blocked. The terminal view strips control codes for the same reason.

**D32. Every run needs a budget (`max_usd`), and every model needs a price or `free = true`.**
There is no default, because spending should be a deliberate choice. When the budget is reached, the run stops and can be resumed. Requests already under way still finish, so a run can overshoot by up to one request per worker.

**D33. Results are saved after every episode, and any run can be resumed.**
A resumed run must use the same benchmark, generator and sandbox image. Results from different conditions are never mixed.

**D34. Technical errors are retried, then left out of the scores and listed in the report.**
This applies D10 to model APIs. After six errors in a row a model is switched off, so a run does not keep calling an account that is out of credit.

**D35. All models get the same prompt, tools and limits.**
The tools are our own `bash` and `submit`, not a provider's built-in ones, so that differences in scores come from the models. We run the tool loop ourselves because commands must run in our sandbox.

**D36. No fallback model.**
Some APIs can hand a declined request to another model. That would credit one model with another's work, so a declined request is recorded as "Model declined" instead.

**D37. Uncertainty is measured over tasks, not episodes.**
Three attempts at one task are not three independent pieces of evidence. Intervals come from resampling tasks, and a simulation test checks that they cover the truth about 95% of the time. A perfect score gets a Wilson interval, since resampling would claim certainty.

**D38. pass@k uses the unbiased estimator, next to "all k pass".**
The first shows what a model can do with several tries, and the second how reliable it is.

**D39. Attempts are run in a mixed order across models and tasks.**
If a run stops early, every model has covered a similar set of tasks, so partial results are still fair.

**D40. Unusual commands are flagged for review but never change a score.**
The flags are simple text patterns and can be wrong. Scores must depend only on the final files.

**D41. Config files use TOML, and results are JSONL only.**
The plan said YAML and SQLite. Python reads TOML without extra packages (D2), and a run is small enough that a database adds work without a benefit.

**D42. Demo agents stand in for models.**
They exercise the whole harness for free, which helps with testing and with showing the project to others. Demo reports carry a clear banner so that no one mistakes them for real results.
