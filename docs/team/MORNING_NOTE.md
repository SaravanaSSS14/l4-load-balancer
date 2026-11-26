# Morning note — Thu 26 Nov (review at 15:00)

**Everything is final and on GitHub** (tag `final-review`). Run `git pull` and study from
[`FINAL_STUDY.md`](FINAL_STUDY.md) and [`Project_Flowchart.pdf`](Project_Flowchart.pdf).

## Updated 10:20

- **Deck:** Times New Roman throughout; a new slide 15 "Requirements — Met"; cleaner What We Built, Result 1 and
  demo slides. Backup slides moved to a separate **extended deck**
  (`presentation/Final_L4_LoadBalancer_Team9_Extended.pptx`, 20 slides: our four policies in detail, every check,
  all backup charts). Upload the main deck to Drive; keep the extended one open for questions.
- **Report:** 8 pages, figures redrawn at print size, numbers and wording brought up to date, four citations added.

## What happened overnight

- **Bonus runs:** every policy now has 5 trials in the main sweep (495 runs). In all: **771 runs, 47.6 M requests**.
- **Autoscaling became Result 5** (deck slide 11): starting from 2 of 10 backends, a target‑tracking autoscaler
  settled on **6.7 backends for round robin and ~3 for the hash policies**, for the same traffic.
- **Four extensions after the freeze** (backup slides 27–29; Learning Guide §10; Study file §17). They're kept
  apart from the main numbers; present them only if asked.
  - **Damped spilling:** sticky with a spill budget holds 3,600 req/s like consistent hashing (plain sticky 2,400).
  - **ML gray‑failure detector:** catches the slow backend in 55/55 runs of an unseen policy, against 38/55 for a
    fixed threshold; it misses mild 2× slowdowns.
  - **Slowdown severity:** Result 3 holds at 2× and 8× (at 8×: consistent hashing 816 ms, sticky 19 ms).
  - **Per‑client fairness:** hashing makes clients less equal, not worse off.
- **Pull requests / branches:** none came in overnight. Nahush has accepted the invite, so all three of us have access.

## What changed since the 03:30 snapshot (tag `freeze-0330`)

The headline results did not change (balance vs affinity, churn 77 % vs 18 %, capacity 1,200 vs 3,600 req/s,
round robin losing 20 % with a slow server). Updated:

| Number | 03:30 | Final |
|---|---|---|
| Runs / requests | 583 / 37.9 M | **771 / 47.6 M** |
| Trials, newest four policies | 2 | **5** (every policy now 5) |
| P2C in the main sweep | not run | p99 41 ms, 38 % hits, Jain 0.997 |
| Dead backend after detection | 1 failure in 5.4 M | **2 failures in 7.8 M** (990 kills), 0 served |
| Detection | 230 ms (684 kills) | 230 ms (p95 308, 990 kills) |
| Maglev more even than the ring | 18/18 pairs | **45/45 pairs** |
| Sticky latency‑aware, churn 5 s: moved back | 11 % | 8 % |

Deck (16 main + 13 backup slides), report (8 pages, no gaps), all notes and the flowchart carry the final numbers.

## Your morning

| Time | Do |
|---|---|
| 09:00 | `git pull`. Read FINAL_STUDY §1–9 and the flowchart. The laptop is free; no runs are going. |
| 11:00 | Run‑through, changing speaker every two slides (A 1–2, B 3–4, C 5–6, A 7–8, B 9–10, C 11–12, A 13–14, B 15–17; ≈ 13:45 total). Go/no‑go on Nahush's cloud demo. |
| by 12:00 | Upload `presentation/Final_L4_LoadBalancer_Team9.pptx` (or the PDF) to the class Drive folder; pick the slot. |
| 12:00–14:30 | Study plan at the top of FINAL_STUDY.md; viva questions out loud (Presenter Guide §6, Q1–49). |
| 14:15 | Demo check (from `l4-load-balancer/`): `source ../.venv/bin/activate`, `make test`, `DURATION=30s scripts/run_experiment.sh configs/sweep.yaml results/live 5 consistent`, `python3 analysis/analyze_run.py results/live`. Dry run at 09:34 passed: 18 % remapped, 0 % needless, p99 12.7 ms. |
| 15:00 | Present: 15 min + 5 min Q&A, **Meeting Room 6121, CSIS Office** (not 6153; per the 25 Nov post — check the schedule sheet). |

## If something is wrong

- **Fallback copies:** the 03:30 version is tag `freeze-0330`; local copies of every deck version are in
  `slides/previous/` (`Deck_v4_final` = this one).
- **If the live demo fails:** use the screenshot on the demo slide (slide 6), which is a real run.
