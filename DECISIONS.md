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

**D12. The oracle solves the task by following the instructions, not by replaying the answer.**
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
