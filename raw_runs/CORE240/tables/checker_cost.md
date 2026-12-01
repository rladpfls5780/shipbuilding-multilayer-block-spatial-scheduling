| Representation | Traces | Reference/M2 total-time ratio, median [IQR] | M2/Reference QPS ratio, median [IQR] |
|---|---|---|---|
| Full | 16 | 23.297 [19.216, 27.358] | 60.132 [50.102, 69.849] |
| Merge | 16 | 12.867 [10.777, 14.856] | 37.145 [33.799, 42.106] |

Each instance trace contains the same accepted and rejected operations for both checkers. Ratios are paired within five fresh-process repeats and then summarized by instance; values above one favor M2.
