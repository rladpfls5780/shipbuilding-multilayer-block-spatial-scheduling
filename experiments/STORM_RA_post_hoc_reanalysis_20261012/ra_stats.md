# RA-1.0 results (ra_stats.py)

## RA1. Official and committee-generated instances
- OGC 40, Full–K2: median +0.00%, positive/zero/negative (16, 6, 18)
- OGC 40, Full–F2D: median +0.14%, positive/zero/negative (22, 7, 11)
- OGC 40, Full–FS: median +0.01%, positive/zero/negative (20, 5, 15)
- OGC changed geometry (7): median +1.02%, W/T/L (4, 1, 2)
- Auxiliary deep (9, E9 companion): median +2.84%, W/T/L (7, 0, 2)
- Committee-generated changed geometry, pooled (16): median +1.61%, W/T/L (11, 1, 4) (descriptive; 10 or 20 seeds)
- Plan-view load of these 16: median 0.52 [0.16, 1.01]

## RA2. Instance features and the size of the gain (Spearman rho, bootstrap 95% interval)
- P1_EB_changed55_Full_K2 (n=55, median gap +2.71%):
    plan_view_load       rho +0.12 [-0.19, +0.40]
    share_3plus          rho -0.19 [-0.46, +0.10]
    overhang_pair_share  rho +0.25 [-0.04, +0.52]
    n_blocks             rho +0.24 [-0.03, +0.48]
    lmax                 constant in this population
    load tertile low  n=19 load [0.16, 0.58] median gap +1.68% W/T/L (12, 1, 6)
    load tertile mid  n=18 load [0.59, 0.62] median gap +3.14% W/T/L (17, 0, 1)
    load tertile high n=18 load [0.62, 1.02] median gap +2.72% W/T/L (17, 0, 1)
    set OGC       n= 7 median gap +1.02%, plan-view load median 0.29
    set calib     n= 4 median gap +4.47%, plan-view load median 0.50
    set esicup    n=24 median gap +2.45%, plan-view load median 0.72
    set scale     n=20 median gap +3.65%, plan-view load median 0.60
- P2_EB_all104_Full_F2D (n=104, median gap +3.62%):
    plan_view_load       rho +0.29 [+0.09, +0.45]
    share_3plus          rho +0.16 [-0.03, +0.34]
    overhang_pair_share  rho +0.54 [+0.37, +0.68]
    n_blocks             rho +0.19 [-0.01, +0.37]
    lmax                 rho +0.18 [-0.01, +0.38]
    load tertile low  n=35 load [0.14, 0.43] median gap +0.93% W/T/L (19, 7, 9)
    load tertile mid  n=34 load [0.44, 0.59] median gap +5.75% W/T/L (28, 0, 6)
    load tertile high n=35 load [0.59, 1.02] median gap +4.56% W/T/L (34, 0, 1)
    set OGC       n=40 median gap +0.14%, plan-view load median 0.30
    set calib     n=20 median gap +6.73%, plan-view load median 0.44
    set esicup    n=24 median gap +3.12%, plan-view load median 0.72
    set scale     n=20 median gap +7.36%, plan-view load median 0.60
- P3_E9_extension40_Full_K2_packed (n=40, median gap +3.62%):
    plan_view_load       rho +0.09 [-0.22, +0.38]
    share_3plus          rho +0.17 [-0.15, +0.46]
    overhang_pair_share  rho -0.07 [-0.37, +0.25]
    n_blocks             constant in this population
    lmax                 rho +0.30 [+0.00, +0.58]
    set extension n=40 median gap +3.62%, plan-view load median 0.87

## RA3. Instance size and computational behavior (EB, medians of instance medians)
| blocks | instances (changed) | iterations K2 / Full | queries/s K2 / Full | RSS MB K2 / Full | TTFI s K2 / Full | Full/K2 iteration ratio | Full–K2 gap (changed) |
|---|---|---|---|---|---|---|---|
| 100 | 17 (5) | 8100 / 7144 | 68320 / 65770 | 186 / 190 | 2.6 / 2.6 | 0.99 | +2.06% |
| 150 | 37 (25) | 5846 / 4615 | 126842 / 110110 | 211 / 229 | 3.9 / 5.2 | 0.85 | +2.52% |
| 200 | 17 (9) | 5203 / 4999 | 87296 / 81182 | 240 / 242 | 4.7 / 5.1 | 0.98 | +3.33% |
| 250 | 13 (4) | 5182 / 6360 | 88917 / 80967 | 258 / 258 | 5.3 / 5.4 | 0.99 | +1.28% |
| 300 | 12 (4) | 3490 / 3263 | 78414 / 74002 | 277 / 280 | 6.7 / 6.7 | 1.00 | +2.78% |
| 400 | 4 (4) | 1229 / 1107 | 110582 / 106640 | 330 / 375 | 9.7 / 11.6 | 0.83 | +3.97% |
| 500 | 4 (4) | 923 / 789 | 106078 / 92062 | 374 / 425 | 12.0 / 14.4 | 0.89 | +4.79% |

Scale set only:
- 100 blocks (n=4): iterations K2 7802 / Full 6996; queries/s 105067 / 90869; RSS 184 / 197 MB; Full/K2 iteration ratio 0.84; Full–K2 gap +2.82%
- 200 blocks (n=4): iterations K2 3030 / Full 2464; queries/s 96453 / 86450; RSS 242 / 267 MB; Full/K2 iteration ratio 0.92; Full–K2 gap +3.52%
- 300 blocks (n=4): iterations K2 2250 / Full 2063; queries/s 118731 / 103231; RSS 279 / 313 MB; Full/K2 iteration ratio 0.96; Full–K2 gap +2.78%
- 400 blocks (n=4): iterations K2 1229 / Full 1107; queries/s 110582 / 106640; RSS 330 / 375 MB; Full/K2 iteration ratio 0.83; Full–K2 gap +3.97%
- 500 blocks (n=4): iterations K2 923 / Full 789; queries/s 106078 / 92062; RSS 374 / 425 MB; Full/K2 iteration ratio 0.89; Full–K2 gap +4.79%

## RA5. Fixed-work subsets (instance-level medians; stratified bootstrap, 100,000 resamples)
- kernel_all_timed           instances 20 states 288 median 2.62 [2.15, 3.13]
- kernel_feasible            instances 20 states  65 median 7.15 [6.74, 9.78]
- kernel_timed_no_feasible   instances 20 states 223 median 1.95 [1.59, 2.26]
- complete_all               instances 20 states 480 median 37.26 [28.95, 46.01]
- complete_with_candidates   instances 20 states 288 median 70.71 [67.40, 83.88]
- complete_feasible          instances 20 states  65 median 38.72 [29.61, 47.25]
- cache-hit fields in run records: none (not recorded)

## RA6. Convex-hull replacement (transforms.py rule: MultiPolygon or holes -> convex hull)
- extension K2 terminal band replaced: 1 of 4063 blocks with >=3 layers (0.0%), added area median 28.9%; union of all layers replaced: 9 of 5826 multi-layer blocks (0.2%), added area median 30.1%
- OGC       K2 terminal band replaced: 0 of 866 blocks with >=3 layers (0.0%), added area median —; union of all layers replaced: 0 of 6505 multi-layer blocks (0.0%), added area median —
- calib     K2 terminal band replaced: 0 of 561 blocks with >=3 layers (0.0%), added area median —; union of all layers replaced: 0 of 3459 multi-layer blocks (0.0%), added area median —
- scale     K2 terminal band replaced: 4 of 3765 blocks with >=3 layers (0.1%), added area median 31.0%; union of all layers replaced: 9 of 5816 multi-layer blocks (0.2%), added area median 32.5%
- esicup    K2 terminal band replaced: 0 of 2267 blocks with >=3 layers (0.0%), added area median —; union of all layers replaced: 1 of 3469 multi-layer blocks (0.0%), added area median 19.9%
- auxiliary K2 terminal band replaced: 0 of 1249 blocks with >=3 layers (0.0%), added area median —; union of all layers replaced: 0 of 7887 multi-layer blocks (0.0%), added area median —
