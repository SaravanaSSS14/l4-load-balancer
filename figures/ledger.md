| Block | Runs | Requests measured | Failed |
|---|---|---|---|
| Main sweep (policy x skew x churn) | 324 | 16,732,892 | 1,239 |
| Gray failure | 30 | 1,553,308 | 23,126 |
| Bounded epsilon sweep | 10 | 517,670 | 0 |
| Regions on (WAN delay/loss) | 6 | 310,620 | 1,092 |
| Ablation of sticky | 16 | 828,277 | 33 |
| 10 backends, churn 5 s | 12 | 621,205 | 43 |
| Load sweep | 94 | 10,641,921 | 3,471,927 |
| Total | 492 | 31,205,893 | 3,497,460 |

Trials per policy in the main sweep: bounded 5, consistent 5, hash 5, leastloaded 5, maglev 2, roundrobin 5, sticky 5, sticky2c 2, stickylat 2
Median 95 % confidence half-width of a cell's p99: 10.5% of its mean (worst cell 675.9%).
