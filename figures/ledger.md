| Block | Runs | Requests measured | Failed |
|---|---|---|---|
| Main sweep (policy x skew x churn) | 342 | 17,664,695 | 1,357 |
| Gray failure | 33 | 1,708,638 | 23,126 |
| Bounded epsilon sweep | 10 | 517,670 | 0 |
| Regions on (WAN delay/loss) | 6 | 310,620 | 1,092 |
| Ablation of sticky | 16 | 828,277 | 33 |
| 10 backends, churn 5 s | 12 | 621,205 | 43 |
| 10 backends, other churn levels | 23 | 1,190,658 | 18 |
| Load sweep | 102 | 11,417,488 | 4,049,108 |
| Heavy hitter | 14 | 720,426 | 0 |
| 5-minute runs | 4 | 1,430,074 | 171 |
| Autoscaling (pool 2 -> 10) | 21 | 1,463,895 | 35,639 |
| Total | 583 | 37,873,646 | 4,110,587 |

Trials per policy in the main sweep: bounded 5, consistent 5, hash 5, latency 2, leastloaded 5, maglev 2, roundrobin 5, sticky 5, sticky2c 2, stickylat 2
Median 95 % confidence half-width of a cell's p99: 11.0% of its mean (worst cell 675.9%).
