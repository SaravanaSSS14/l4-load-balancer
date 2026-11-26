# Final Study — everything in one file

CS G525 · Team 9 · L4 Load Balancer (Track C, project C5) · Final review **Thu 26 Nov, 15:00** (15 min talk + 5 min Q&A, individual viva)

**Start with the picture:** [`Project_Flowchart.pdf`](Project_Flowchart.pdf) — the whole project on one page, one line per concept.

![The whole project on one page](Project_Flowchart.png)

Read this top to bottom once, then use the numbered sections to revise. Every number here is from our own runs. The deck is `presentation/Final_L4_LoadBalancer_Team9.pptx` (PDF next to it); every slide's speaker notes are the narration.

**Three-hour plan (12:00–15:00)**

| Time | Do |
|---|---|
| 0:00–0:40 | §1–5: the story, the system, the policies, how we tested. Say §1 out loud. |
| 0:40–1:20 | §6–9: results and numbers. Cover the right column of §6 and recall it. |
| 1:20–2:00 | §12: answer the viva questions out loud, then check. Swap questions with each other. |
| 2:00–2:40 | Full run-through of the deck, alternating every two slides (§13). Time it: 13–14 min. |
| 2:40–3:00 | Demo check on the laptop (§14), water, slot. |

---

## 1. Say it in one line, then in 30 seconds

> We built our own layer‑4 load balancer and measured how eleven routing policies — three of them ours — trade load balance against client stickiness when traffic is skewed, servers fail, or a server silently slows down.

> Balancing perfectly sounds best, but when servers keep per‑client state, sending the same client to the same server matters more: sticky policies had 4–7× lower tail latency and about 3× the capacity of round robin. The cost shows up elsewhere: when a server dies, mod‑N hashing reshuffles ~77 % of clients and consistent hashing ~18 %, exactly as theory predicts. When a server just gets slow, round robin keeps feeding it and loses 20 % of requests. The published fix, bounded loads, misfires with short connections, so we built three variants of our own, each fixing a problem we measured.

## 2. The story as a flow (this is also the deck's order)

```
 QUESTION      which policy wins on balance, tail latency and disruption — and can we beat bounded loads?
     |
 SYSTEM        generator -> switch -> OUR LB -> 5 backends (2 workers + 24-client cache each)
     |         11 policies in 3 families: ignore the client / hash the client / hash + remember (ours)
     |
 METHOD        sweep -> setting -> trial -> run (45 s, ~51,000 requests); open loop; paired tests
     |         + live demo
 RESULTS   R1  balance vs affinity: warm caches win, 4-7x lower p99
     |     R2  churn: 77 % vs 18 % moved (theory 79 / 19); dead backend noticed in ~230 ms
     |     R3  gray failure: round robin loses 20 %; hashing doesn't react; load-aware routes around
     |     R4  capacity: warm 3,600 req/s vs cold 1,200; spilling breaks early (feedback loop)
     |     R5  autoscaling: same traffic, round robin settled on 6.7 backends, hashing and sticky on ~3
 OUR POLICIES  smooth the load signal + remember the client; ablation: only both together work
     |
 WHY           G/G/2 queueing model + exact remap prediction from our own hash
     |
 SUMMARY       one table, 11 policies x 9 columns, green = best; four take-aways; limits; reproduced vs new
```

## 3. The system

**Containers (8) and networks (3, all internal — nothing bypasses the LB):**

```
 trafficgen ──client-net──▶ switch ──server-net──▶ lb (ours) ──backend-net──▶ backend-1 … backend-5
 80 client IPs, 4 regions   delay/loss per region   policy + health        2 workers + LRU of the
 Poisson, Zipf keys          adds PROXY v1 line      checks every 200 ms    24 most recent clients
```

**What the LB does per connection** (`cmd/lb/main.go`):
1. Read the PROXY line → the real client IP (`proxyline.ReadHeader`).
2. Ask the policy: `pool.Pick(clientIP)` — only healthy backends are candidates.
3. Dial the backend (200 ms timeout). If the dial fails: mark it down at once and pick again (`pickAndDial`, line 127).
4. Forward the PROXY line, so the backend also sees the real client.
5. Copy bytes both ways; count open connections per backend (`Acquire`/`Release`).

**Health checks** (`healthCheck`, line 96): every 200 ms a TCP connect to each backend; fail → down, success → up. The LB is **never told** about failures.

**Why the backend model matters:** an echo server answers instantly, so no policy could win. We gave each backend 2 workers (so imbalance → queues → latency) and a cache of its 24 most recent clients (a returning client ≈ 1 ms, a new one ≈ 8 ms, exponential). With hashing a backend sees ~16 clients — they fit; with round robin it sees all 80 — they don't. That is the whole reason affinity shows up in latency.

**Workload:** open loop (requests are sent on a schedule, whether or not earlier ones finished), Poisson arrivals, 4 regions × 300 req/s = 1,200 req/s, 60/20/20 TCP/UDP/HTTP, 1,000 keys with Zipf popularity (α = 0.6, 1.0, 1.4). Latency is measured **from the scheduled send time**, so a slow system cannot hide its delay (no coordinated omission). The hash key is the **client IP** — an L4 balancer cannot see the request.

## 4. The eleven policies

| Family | Policy | How it picks | When a backend fails |
|---|---|---|---|
| Ignore the client | Round robin | next in turn | only its open connections break |
| | Least‑loaded | fewest open connections | same |
| | P2C | less loaded of two random | same |
| | Latency P2C | two random; lower latency × load (Finagle/Linkerd) | same |
| Hash the client | Mod‑N hash | `hash(IP) mod N` | ≈ (N−1)/N of clients move |
| | Consistent | next point clockwise on a ring (100 points per backend) | ≈ 1/N move |
| | Maglev | 65,537‑slot lookup table (Google, NSDI 2016) | ≈ 1/N move |
| | Bounded CH | ring, but no backend above 1.25 × average (Mirrokni 2018) | ≈ 1/N, plus spills |
| **Ours** | Sticky bounded | bounded on a **smoothed** load + **memory** of each client | ≈ 1/N, and **no move‑back** |
| | Sticky 2‑choice | sticky; spill to the less loaded of two | same |
| | Sticky latency‑aware | sticky 2‑choice; load × relative latency | same, and sees slow backends |

Hash = FNV‑1a + a splitmix64 finaliser (`hash64`, `policies.go:62`).

## 5. How we tested — the words

```
 SWEEP     one unattended batch: every policy x skew (0.6/1.0/1.4) x churn (none / 15 s / 5 s)
   SETTING one combination, e.g. consistent, alpha 1.0, churn 5 s
     TRIAL one repetition with a new seed (42..46); 5 per setting
       RUN start 8 containers -> 45 s traffic (first 2 s dropped) -> stop -> files in one folder
```

On top: gray failure (backend‑3 4× slower from 15 s, still healthy), load sweep (1,200 → 4,800 req/s), 10 backends, heavy hitter (one client = 30 %), regions (WAN delay/loss), ε sweep, 5‑minute validation runs. 771 runs and 47.6 M requests in all.

**Measures:** p50/p95/p99 (p99 = tail latency); Jain's fairness index per 1 s window (1 = perfectly even); cache hit rate; **remap fraction** per failure (share of clients whose backend changed — *forced* if their backend died, *needless* if it was still up); failed requests per crash; detection time; capacity = highest load with p99 < 100 ms and < 1 % failed.

**Statistics:** mean ± 95 % CI over trials; **paired Wilcoxon tests** (same seed, two policies → identical traffic). Why 5 trials are enough: trials vary by ~±10 % while our claimed differences are 4–7×, and every pair agrees (45/45).

## 6. Results — numbers to know (α = 1.0 unless stated)

| What | Number |
|---|---|
| p99, no churn: round robin / least‑loaded / bounded / hashing & ours | **50 / 40 / 31 / ~8 ms** |
| Cache hit rate: round robin vs hashing | **38 % vs 100 %** |
| Mod‑N hash beats round robin on p99 | **45 of 45 paired runs**, p ≈ 6 × 10⁻¹⁴ |
| Jain: round robin / Maglev / consistent | 1.000 / 0.976 / 0.921 — Maglev is warm *and* even: the ring causes CH's imbalance |
| Clients moved per failure: mod‑N / consistent / Maglev | **77 % / 18 % / 18 %** (predicted 79 / 19 / 22 %) |
| … with 10 backends: mod‑N / consistent | 87 % / 9 % (predicted 89 / 10 %) |
| LB notices a dead backend | **~230 ms** median (p95 ~308 ms), back up ~590 ms after restart |
| Requests failing in that blind window | 0.67 % |
| After it is marked down | **2 failures in 7.8 M requests; 0 served by the dead backend** |
| Requests lost per crash: hashing / round robin | **1.3 / 3.2** (cold backends have more queued) |
| Moved back when the backend returns: consistent / sticky | **20 % / 0 %** |
| p99 under churn every 5 s: round robin / consistent / Maglev / sticky | 91 / 11 / 8 / 9 ms |
| Gray failure: round robin | **20 % of all requests lost** (everyone else 0 %) |
| Gray failure: slow backend's share, consistent / least‑loaded / sticky latency‑aware | 20 → 20 % / 20 → 7 % / **21 → 6 %** (p99 13 ms, best of all) |
| Capacity: cold (RR, LL, P2C) / warm (mod‑N, CH, Maglev, bounded) | **1,200 / 3,600 req/s** |
| Capacity: sticky & sticky 2‑choice / sticky latency‑aware | 2,400 / 1,800 req/s |
| Hit rate at 3,600 req/s: never-move policies / ours | 100 % / 90, 83, 81 % |
| Queueing model ÷ measured: round robin / hashing / least‑loaded | 1.2× / 0.8× / **5.5×** |
| LB + switch overhead per request | ~1.6 ms median |
| Autoscaling (pool 2 → 10, target 60 %): backends needed — round robin / least‑loaded / hashing and sticky / bounded | **6.7 / 6.8 / 3.0 / 4.0** |

## 7. Our policies — the reasoning

1. **Bounded loads misfires here.** With short connections a backend has 0.5–0.9 open connections on average, so the cap is ⌈1.25 × (4.4 + 1) / 5⌉ = **2**. A momentary burst of two pushes a client off its warm backend. The cap reacts to **noise**, not overload. Result: bounded loses a quarter of its cache hits (73 %) and its p99 is 31 ms.
2. **Fix 1 — smooth the signal:** compare against a ~100 ms moving average of open connections (sampled every 10 ms), so only *sustained* overload counts.
3. **Fix 2 — remember the client:** keep each client's backend; a spilled client stays where it is now warm; when a failed backend returns, clients drift home slowly instead of all at once.
4. **How sticky picks** (`Sticky.Pick`, `policies.go:440`):
   ```
   client connects
      -> remembered backend up AND its smoothed load under the cap?  --yes-->  stay (cache warm)
      -> no: ring home if under the cap, else the less loaded of two  -> remember the choice
   ```
5. **Ablation** (switch each part off), clients moved back after a recovery: both **1 %**, smoothing only 21 %, memory only 40 %, neither 30 %. *Memory alone fails because the noisy signal keeps pushing clients over the cap, which overwrites the memory.* Only together.
6. **Sticky 2‑choice** — built because we suspected *herding* (all spills going to one ring neighbour). At 3,600 req/s it was no better (p99 505 vs 316 ms) → the real cause is a **feedback loop**: a spilled client is a cache miss (8× work) → that backend gets busier → more spills.
7. **Sticky latency‑aware** — connection counts see a slow backend only indirectly; weighting by relative latency makes it best of all in the gray failure. Price: lowest capacity of the family (1,800), because misses raise latency, which triggers more spills.

## 8. Why — two explanations

- **Queueing model.** Each backend as a G/G/2 queue, Allen–Cunneen: `Wq ≈ Wq(M/M/2) × (Ca² + Cs²)/2`, fed only with the backend's own measured arrivals and service times (Ca² = 1/5 for round robin, which sends every 5th request; 1 for hashing). It predicts round robin within 1.2× and hashing within 0.8×. For least‑loaded it **over‑predicts 5.5×**, although least‑loaded runs its backends hotter: the model treats backends as independent queues; least‑loaded sends each connection to the currently shortest one. That gap is the value of dispatching on live load.
- **Remap theory.** Consistent hashing moves ≈ 1/N of clients, mod‑N ≈ (N−1)/N (Karger 1997). We re‑implemented our own hash in Python and applied it to the 80 real client addresses for each backend the churn script stopped: predicted 79.2 % / 19.2 %, measured 77 % / 17–18 %.
- **Why consistent hashing's savings are capped:** after a failure 80 clients share 4 backends; the busiest holds 24–28 clients, more than its 24‑entry cache, under *both* hashing policies.

## 9. The summary table and four take‑aways (slide 13)

Columns: p99 normal · cache hits · Jain · p99 under churn · moved on failure · moved on return · p99 with a slow backend · capacity · lost per crash. Green = best in the column, red = worst. **No policy wins every column.** Client‑blind policies win only balance; hashing wins tail latency and capacity; consistent and Maglev move the fewest on failure; our sticky family moves almost none back and the latency‑aware one handles a slow server best.

1. **Affinity beats balance** — 4–7× lower p99, ~3× capacity.
2. **Theory holds** — consistent and Maglev move ≈ 1/N, as predicted.
3. **Health checks** catch a dead server in ¼ s, never a slow one.
4. **Moving a warm client** costs a miss; under load it snowballs.

## 10. Limitations, and what is reproduced vs new

**Limits:** short connections (a crash shows up as a few timeouts, not resets — killed containers send no RST — so the remap fraction is our main churn metric); one laptop (comparable numbers; above ~4,000 req/s the test bed itself is the limit); the service model (2 workers, 24‑client cache) is our choice and the ranking depends on it; 80 clients, moderate skew (hottest client 2–9 %). **We claim the comparison, not absolute numbers.**

**Reproduced** (known, confirmed here): 1/N vs (N−1)/N remapping; load‑aware dispatch beats independent queues; Maglev more even than a ring; bounded loads trades balance for affinity via ε.
**New** (generated by us): the 11‑policy side‑by‑side under skew + churn + gray failure + load with a per‑client state model; bounded loads misfiring with short connections; our sticky family; the spill feedback loop; round robin's 20 % loss in a gray failure; dead‑backend and per‑crash numbers.

**Autoscaling (Result 5):** a target‑tracking autoscaler (`scripts/autoscale.py`) starts with 2 of 10 backends and adds or removes them to keep utilisation near 60 %, checking every 3 s. For the same 1,200 req/s, round robin and least‑loaded settled on ~6.7 backends, hashing and sticky on ~3, bounded on 4 — affinity is also cost. Caveats: it tracks *average* utilisation, so it cannot see one hot backend, and one consistent‑hashing run scaled in to 2 near the end (p99 464 ms; the slide shows the median).

## 11. Words (short glossary)

Policy · backend · pool · **affinity** (same client → same backend) · **balance** (even load) · **Zipf α** (skew) · **churn** (backends killed/restarted) · **gray failure** (slow but healthy) · **open loop** · **p99** · **Jain's index** · **hit rate** · **remap fraction** (forced/needless) · **blind window** (kill → detection) · **capacity** · **spill** · **cap (ε)** · **smoothing** (moving average) · **memory** (remembered placement) · **ablation** · **feedback loop** · **paired test / Wilcoxon** · **CI** · **trial / run / setting / sweep**. Full list: Learning Guide §0.6.

## 12. Viva — likely questions with short answers

1. **Why the PROXY protocol?** The switch sits between client and LB; without the PROXY line the LB would see the switch's address and every client would hash the same.
2. **How does the LB find out a backend died, and how fast?** Health check every 200 ms plus mark‑down on a failed dial; ~230 ms median after `docker stop`.
3. **Does it keep sending to a dead backend?** No: after marking it down, 2 failures in 7.8 M requests and 0 served by it; all crash failures fall in the ~¼ s blind window (0.68 % of requests sent then).
4. **Why only 1/N move with consistent hashing?** Each backend owns arcs of the ring; removing one hands only its arcs to the next point clockwise; everyone else's arc is unchanged.
5. **Why add a cache to the backends?** An echo server makes every policy equal; real servers keep per‑client state (sessions, TLS, user data). Per‑client because L4 can only see the client.
6. **Why measure from the scheduled time?** Otherwise a slow system sends fewer requests and hides its delay (coordinated omission).
7. **What is a gray failure; what did you find?** Slow but healthy; health checks pass. RR loses 20 %; hashing doesn't react; load‑aware policies shed it; sticky latency‑aware best.
8. **Why did bounded loads misfire?** The cap is computed on tiny, noisy connection counts (cap = 2), so bursts spill warm clients.
9. **What is different in your policy, and which part matters?** Smoothed signal + memory; ablation: only together (1 % vs 21–40 % moved back).
10. **Which policies are yours, which borrowed?** Ours: sticky, sticky 2‑choice, sticky latency‑aware. Borrowed: the other eight (RR, LL, P2C, latency P2C, mod‑N, CH, Maglev, bounded) — all implemented by us.
11. **Explain the queueing model in one breath.** Each backend a two‑server queue; Allen–Cunneen correction for variability; fits RR and hashing; least‑loaded beats it 5.5× because it's not independent queues.
12. **Are differences significant?** Paired Wilcoxon on identical traffic: hash vs RR better in 45/45 pairs, p ≈ 10⁻¹³.
13. **Is 45 s / 5 trials enough?** 5‑minute runs gave the same remap fractions and p99 within the trial spread; trials vary ~±10 %, claims are 4–7×.
14. **Where does your LB become the bottleneck?** It doesn't first — the whole test bed on one laptop saturates above ~4,000 req/s; LB CPU is ~the same per request for every policy (forwarding dominates; the decision is negligible).
15. **Why Maglev?** To test whether CH's imbalance is the clients' fault or the ring's: same hash, same clients, Jain 0.976 vs 0.921 → the ring's.
16. **Did you use autoscaling?** Not in the main sweep on purpose: identical failure events for every policy make paired comparison possible; a crash/restart is exactly a scale‑in/out to the LB. Autoscaling experiment on top: round robin needed 6.7 backends, hashing ~3 (§10).
17. **Why not more backends / load?** One laptop saturates above ~4,000 req/s; we vary each number once and the conclusions depend on ratios; larger N is predicted exactly by our hash port.
18. **Why one machine?** Paired tests need identical conditions; another machine's CPU, Docker and clock would add differences that aren't the policy.
19. **Why are failures timeouts, not resets?** A stopped container's network namespace disappears; no RST is sent, so in‑flight requests time out.
20. **What would you do next?** Spill only where state is warm (with hysteresis), long‑lived connections, flapping and mixed‑size backends, an eBPF/XDP data path.
21. **What's reproduced vs new?** §10.
22. **What was the hardest bug?** A dozen in the inherited harness (11 fixed): e.g. the generator silently falling back to its own address when an alias was missing, which would have made every client one client; also a mid‑run NTP clock step we detect with `analysis/clock_check.py` (1 of 811 runs, latency unaffected).

23. **Why only 80 clients?** What matters is the ratio of clients to cache slots and backends, not the absolute number. Each backend remembers 24 clients. With 5 backends, hashing gives each about 16 clients (they fit), while round robin shows every backend all 80 (they don't). That is the regime where both balance and affinity matter. With 24 clients or fewer, every backend could cache everyone and affinity would stop mattering; with more than about 120 (5 × 24), even hashing would overflow the caches and every policy would miss. 80 = 4 regions × 20 alias IPs, which also gives the remap fraction a resolution of 1.25 %. It is one line in the config, so it can be changed; we did not sweep it, but the 10‑backend runs (8 clients per backend) and the heavy‑hitter run (one client = 30 %) shift the same ratios, and the conclusions held.
24. **Are your policies new?** They are variants we designed and built ourselves, but from known ingredients: bounded loads (Mirrokni et al.), load smoothing with a moving average (as in Finagle's EWMA balancer), a per‑client placement table (like the session‑affinity tables in production load balancers) and the power of two choices. The combination (the bounded‑load cap checked against a smoothed load, plus placement memory, and later a spill budget) is ours as far as we found, and it was motivated by our own measurement of bounded loads misfiring. We call them our variants, not new algorithms, because we did not do an exhaustive literature search.

## 13. Presenting — alternate, everyone knows everything

Change speaker every two slides (default — confirm at the run‑through): **A** 1–2 · **B** 3–4 · **C** 5–6 (demo) · **A** 7–8 · **B** 9–10 · **C** 11–12 · **A** 13–14 · **B** 15–17. Each slide's notes end with a hand‑off ("Next: …") — the next speaker starts from that sentence. If someone blanks, the next person continues from the hand‑off. Timing ≈ 14:15 (demo ≈ 2:15; the 3‑policy variant saves ~30 s). The extended deck (20 slides: our four policies in detail, every check, all backup charts) only if asked.

| # | Slide | One line |
|---|---|---|
| 2 | Problem | One decision sets balance, tail latency and disruption; which wins, and can we beat bounded loads? |
| 3 | What we built | 8 containers, 3 internal networks; 2 workers + 24‑client cache make the policy matter |
| 4 | Eleven policies | Ignore the client, hash the client, hash and remember (ours) |
| 5 | How we tested | Sweep → setting → trial → run; open loop; paired tests |
| 6 | Demo | Four policies, same traffic, a backend killed every 5 s: the LB notices each kill by itself; mod‑N moves ~78 %, consistent ~17 %, ours moves 0 % back |
| 7 | R1 | Warm caches beat perfect balance, 4–7× |
| 8 | R2 | 77 % vs 18 % moved; ~230 ms to notice; then 2 failures in 7.8 M |
| 9 | R3 | RR loses 20 %; hashing doesn't react; latency‑aware sticky best |
| 10 | R4 | 3,600 vs 1,200 req/s; spilling breaks early (loop) |
| 11 | R5 | Autoscaled: round robin needs 6.7 backends, hashing ~3 |
| 12 | Ours | Flowchart; ablation; two variants |
| 13 | Why | Model explains RR/hash; LL beats it 5.5×; remap predicted |
| 14 | Summary | No policy wins every column; four take‑aways |
| 15 | Requirements | Every C5 requirement and where it is in the talk |
| 16 | Limits | Honest limits; reproduced vs new |

## 14. Demo (on Saravana's laptop)

```sh
cd l4-load-balancer
source ../.venv/bin/activate      # once per terminal
docker ps                         # should list nothing; if it does: docker compose down
make test                         # ~5 s, all ok
scripts/demo.sh                   # ~2 min: round robin, mod-N hash, consistent hashing, sticky (ours)
```

What it shows, live: for each policy, "test kills backend-2" and, about a quarter of a second later, "LB notices:
backend-2 is down (4 healthy)". Then one table. Dry run (26 Nov, 10:45): round robin p99 93 ms with 37 % cache hits;
mod-N moves 78 % of clients on a failure (58 % needlessly); consistent hashing 17 % (0 % needlessly); sticky (ours)
moves 0 % back when the backend returns (consistent: 21 %). Shorter variant: `POLICIES="hash consistent sticky"
scripts/demo.sh` (~80 s). If it fails: say so, point at the screenshot on slide 6 (a real run of this script) and
move on. Usual causes: a stale stack (`docker compose down`), images not built (`docker compose build`, once,
before the talk).

## 15. Code tour (if asked to show code)

| What | Where |
|---|---|
| Policy factory (all 11 names) | `internal/balancer/policies.go:17` `New` |
| Hash function | `policies.go:62` `hash64` |
| Mod‑N / consistent ring / Maglev table | `policies.go:95` / `:289–310` / `:137` |
| Bounded loads | `policies.go:334` |
| **Our sticky policy** | `policies.go:440` `Sticky.Pick`, `:182` `spill`, `:432` `limit` |
| Smoothed load (EWMA every 10 ms) | `internal/balancer/pool.go:137` `Sample` |
| Pool: mark up/down, pick among healthy | `pool.go:107` `SetUp`, `:125` `Pick` |
| Health checks / dial + retry / connection splice | `cmd/lb/main.go:96` / `:127` / `:144` |
| Tests (incl. "a down backend is never picked", for all 14 names) | `internal/balancer/policies_test.go` |

## 16. Where everything is

- Decks: `presentation/` (main, 17 slides; Extended, 20 slides for questions) · Report (SIGCOMM'27 format, 8 pages): `report/paper.pdf` · All numbers: `figures/*.csv`
- Deeper reading: `docs/team/03_Learning_Guide.pdf` (concepts, flowcharts §0.5–0.6), `06_Results_Log.pdf` (every run block), `07_Final_Review_Brief.pdf` (viva Q1–45), `09_Study_Pack.pdf`, `10_Requirements_Check.pdf` (requirement → evidence)
- Raw data: GitHub release `data-2026-11-25` (results archive)

## 17. Extensions after the freeze (know them, present only if asked)

Kept apart from the frozen numbers; backup slides at the end of the deck. Why each: Learning Guide §10 (each follows from one of our results, is a small additive change, ran overnight).

- **Slow servers at 2× and 8×.** Result 3 holds at every severity: round robin loses 20 %; consistent hashing never sheds and hits **816 ms at 8×**; sticky stays at **19 ms**, latency‑aware 16 ms.
- **ML: a learned gray‑failure detector.** From LB‑visible signals (connection times, traffic share, relative to other backends), trained on our labelled fault injections: **55/55 runs** caught on an unseen policy within ~1 s vs **38/55** for a fixed 2× threshold; catches 8×, only 2–3/6 at 2× (needs data of that severity). Why not an LLM or learned routing: too slow / too much training.
- **Per‑client fairness.** Hashing makes clients less equal (worst/median p99 up to 2.4×) but the slowest hashing client (≤ 19 ms) still beats round robin's median client (50 ms).
- **Damped spilling (`stickydamp`).** With a spill budget (at most 1 client shed per backend per 100 ms), sticky holds **3,600 req/s** like consistent hashing (plain sticky 2,400): at that load 100 % hits and p99 **27 ms** vs 316 ms. It keeps ~0 % move‑back and slow‑server shedding. The feedback loop was the cause; damping breaks it. Cost: ~2 ms more at normal load.
