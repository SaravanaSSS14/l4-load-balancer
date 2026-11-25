| Block | Runs | Requests measured | Failed |
|---|---|---|---|
| Main sweep (policy x skew x churn) | 231 | 11,952,322 | 907 |
| Gray failure | 30 | 1,553,308 | 23,126 |
| Bounded epsilon sweep | 10 | 517,670 | 0 |
| Regions on (WAN delay/loss) | 6 | 310,620 | 1,092 |
| Ablation of sticky | 16 | 828,277 | 33 |
| 10 backends, churn 5 s | 12 | 621,205 | 43 |
| Load sweep | 94 | 10,641,921 | 3,471,927 |
| Total | 399 | 26,425,323 | 3,497,128 |

Trials per policy in the main sweep: bounded 4, consistent 4, hash 4, leastloaded 4, maglev 2, roundrobin 4, sticky 3, sticky2c 2, stickylat 2
Median 95 % confidence half-width of a cell's p99: 13.3% of its mean (worst cell 675.9%).
