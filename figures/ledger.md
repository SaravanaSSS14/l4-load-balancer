| Block | Runs | Requests measured | Failed |
|---|---|---|---|
| Main sweep (policy x skew x churn) | 495 | 25,551,992 | 1,958 |
| Gray failure | 55 | 2,839,121 | 38,630 |
| Bounded epsilon sweep | 10 | 517,670 | 0 |
| Regions on (WAN delay/loss) | 10 | 517,697 | 1,806 |
| Ablation of sticky | 16 | 828,277 | 33 |
| 10 backends, churn 5 s | 16 | 828,286 | 63 |
| 10 backends, other churn levels | 28 | 1,449,486 | 30 |
| Load sweep | 102 | 11,417,488 | 4,049,108 |
| Heavy hitter | 14 | 720,426 | 0 |
| 5-minute runs | 4 | 1,430,074 | 171 |
| Autoscaling (pool 2 -> 10) | 21 | 1,463,895 | 35,639 |
| Total | 771 | 47,564,412 | 4,127,438 |

Trials per policy in the main sweep: bounded 5, consistent 5, hash 5, latency 5, leastloaded 5, maglev 5, p2c 5, roundrobin 5, sticky 5, sticky2c 5, stickylat 5
Median 95 % confidence half-width of a cell's p99: 6.4% of its mean (worst cell 55.7%).
