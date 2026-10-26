# EB summary (eb_broad_complete_strict180)

Status: prespecified broad complete-configuration follow-up; designed after earlier results on the same instances (Table 2) and after E9.

## Availability

- K2_packed: accepted 1040 of 1040 planned; failures none; median iterations 4556; median peak RSS 222 MB
- Full_packed: accepted 1040 of 1040 planned; failures none; median iterations 4086; median peak RSS 240 MB
- F2D_packed: accepted 1040 of 1040 planned; failures none; median iterations 6111; median peak RSS 201 MB
- FS_packed: accepted 1040 of 1040 planned; failures none; median iterations 4527; median peak RSS 242 MB

## Primary (decision rule in protocol_EB.md)

- P1 Full vs K2, 55 changed-geometry instances: median 2.71% (95% CI 2.16, 3.51), W/T/L [46, 1, 8], p = 0.0000, n = 55, excluded 0, undefined cells 0
- decision: supported; per-instance Holm outcomes {'not_significant': 55}
  - OGC: median 1.02%, n = 7
  - calib: median 4.47%, n = 4
  - esicup: median 2.45%, n = 24
  - scale: median 3.65%, n = 20

## Secondary (Holm over S1 and S2)

- S1 Full vs F2D, all 104: median 3.62% (95% CI 2.77, 4.62), W/T/L [81, 7, 16], p = 0.0000, n = 104, excluded 0, undefined cells 0; Holm p = 0.0000; reading supported
  - changed geometry: median 4.68%, n = 55
  - identical geometry: median 2.53%, n = 49
- S2 Full vs FS, all 104: median 4.37% (95% CI 3.40, 5.14), W/T/L [81, 5, 18], p = 0.0000, n = 104, excluded 0, undefined cells 0; Holm p = 0.0000; reading supported
  - changed geometry: median 5.27%, n = 55
  - identical geometry: median 2.35%, n = 49

## Negative control and supporting

- N1 Full vs K2, 49 identical-geometry instances: median -0.12% (95% CI -0.38, 0.01), W/T/L [18, 5, 26], p = 0.3510, n = 49, excluded 0, undefined cells 0
- Full vs K2, all 104 (supporting): median 1.03% (95% CI 0.09, 1.82), W/T/L [64, 6, 34], p = 0.0000, n = 104, excluded 0, undefined cells 0
- F2D vs FS, all 104 (positive favors F2D): median 0.20% (95% CI 0.08, 0.49), W/T/L [68, 9, 27], p = 0.0003, n = 104, excluded 0, undefined cells 0

This experiment measures the complete configuration on the broad benchmark. Differences from Table 2 (reference configuration, nominal 60 s) are not attributed to faster checking.
