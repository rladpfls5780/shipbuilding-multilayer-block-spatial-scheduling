# E9 main summary

rows=4800 failures=0

- P1_full_vs_k2_packed: median 3.62 (95% CI 3.03, 3.89), W/T/L [40, 0, 0], Wilcoxon p=0.0000, sign p=0.0000, Holm(P1,P2) p=0.0000 -> supported, instance Holm {'full_better': 32, 'not_significant': 8}
    - d4: median 3.27 (CI 2.40, 3.71), p=0.0000
    - d6: median 3.95 (CI 3.38, 4.22), p=0.0000
- P2_interaction_vs_boolean: median 1.48 (95% CI 0.84, 3.13), W/T/L [28, 0, 12], Wilcoxon p=0.0006, sign p=0.0166, Holm(P1,P2) p=0.0006 -> supported
    - d4: median 0.61 (CI -0.08, 1.46), p=0.1893
    - d6: median 3.20 (CI 1.75, 5.67), p=0.0014
- S1_interaction_vs_sparse: median 0.18 (95% CI -0.08, 0.31), W/T/L [24, 0, 16], Wilcoxon p=0.0972, sign p=0.2682
    - d4: median 0.18 (CI -0.17, 0.35), p=0.2774
    - d6: median 0.21 (CI -0.16, 0.56), p=0.2455
- S2a_full_vs_k2_sparse: median 3.68 (95% CI 3.01, 4.15), W/T/L [38, 0, 2], Wilcoxon p=0.0000, sign p=0.0000
    - d4: median 3.41 (CI 2.16, 4.29), p=0.0000
    - d6: median 3.94 (CI 2.93, 5.00), p=0.0000
- S2b_full_vs_k2_boolean: median 1.85 (95% CI 0.06, 3.15), W/T/L [25, 0, 15], Wilcoxon p=0.1088, sign p=0.1539
    - d4: median 2.01 (CI 0.49, 3.35), p=0.0136
    - d6: median -0.50 (CI -1.96, 3.94), p=0.8695
- S3_K2_packed_vs_boolean: median 7.00 (95% CI 6.44, 7.76), W/T/L [40, 0, 0]
- S3_K2_packed_vs_sparse: median 0.30 (95% CI 0.20, 0.38), W/T/L [31, 0, 9]
- S3_Full_packed_vs_boolean: median 8.83 (95% CI 8.07, 10.26), W/T/L [40, 0, 0]
- S3_Full_packed_vs_sparse: median 0.39 (95% CI 0.27, 0.56), W/T/L [35, 0, 5]

## Arms

- K2_packed: ok 800/800, iters 3855, qps 221472, ttfi 4.42 s, rss 226 MB
- Full_packed: ok 800/800, iters 3263, qps 189091, ttfi 5.77 s, rss 261 MB
- K2_sparse: ok 800/800, iters 3103, qps 172605, ttfi 4.45 s, rss 248 MB
- Full_sparse: ok 800/800, iters 2351, qps 133597, ttfi 5.84 s, rss 291 MB
- K2_boolean: ok 800/800, iters 92, qps 5088, ttfi 12.51 s, rss 223 MB
- Full_boolean: ok 800/800, iters 53, qps 2838, ttfi 18.91 s, rss 259 MB

## Full/K2 ratios

- Full_over_K2_iterations_packed: 0.820
- Full_over_K2_iterations_sparse: 0.740
- Full_over_K2_iterations_boolean: 0.561
- Full_over_K2_qps_packed: 0.850
- Full_over_K2_qps_sparse: 0.772
- Full_over_K2_qps_boolean: 0.589
