# EA summary (ea_main_k2_full_strict180)

Status: exploratory and post hoc; designed after all E9 outcomes were known. Descriptive only; no hypothesis is tested.

## Runs

- K2_packed: accepted 200 of 200 terminal (planned 200); failures none
- Full_packed: accepted 200 of 200 terminal (planned 200); failures none
- analysed blocks: 200; blocks with validation problems: 0; excluded instances: none

## Instance medians over seeds, summarized over instances

- Full-only placements per Full schedule: median 10.00 (95% CI 9.00, 11.00; n = 40); four-layer 7.50, six-layer 11.00
- blocks involved in K2 conflicts: median 20.00 (95% CI 19.50, 23.00; n = 40); four-layer 15.50, six-layer 23.50
- share of blocks in Full-only placements: median 0.07 (95% CI 0.06, 0.07; n = 40); four-layer 0.05, six-layer 0.07
- share of deep blocks involved: median 0.16 (95% CI 0.14, 0.16; n = 40); four-layer 0.14, six-layer 0.17
- conflict pairs at the same K2 level: median 11.00 (95% CI 10.00, 11.50; n = 40); four-layer 8.50, six-layer 12.00
- conflict pairs on the crane path: median 0.00 (95% CI 0.00, 0.00; n = 40); four-layer 0.00, six-layer 0.00
- Full-K2 gap in this rerun (%): median 3.50 (95% CI 3.08, 3.98; n = 40); four-layer 3.21, six-layer 3.82
- repair under K2, objective increase (%): median 21.24 (95% CI 18.41, 22.77; n = 40); four-layer 18.49, six-layer 22.21
- control under Full, objective increase (%): median 8.82 (95% CI 7.68, 9.29; n = 40); four-layer 6.08, six-layer 9.72
- attributable increase, repair - control (%): median 11.79 (95% CI 10.21, 14.87; n = 40); four-layer 11.26, six-layer 12.42
- attributable increase in total tardiness (days): median 200.00 (95% CI 159.00, 245.00; n = 40); four-layer 166.00, six-layer 280.50
- block-level tardiness gain, involved minus other deep blocks (days): median 3.32 (95% CI 2.49, 3.96; n = 40); four-layer 3.32, six-layer 3.26

## Reading rule (fixed in protocol_EA.md)

- instances whose median Full schedule has at least one Full-only placement: 40 of 40 -> observed: True
- attributable increase above zero (median and CI lower bound): True
- branch 1 (applies to the full suite only)

## Association and reproduction (descriptive)

- Spearman, share of Full-only placements vs E9 instance gap: 0.40 (95% CI ['0.08', '0.67'])
- Spearman, share vs this rerun's gap: 0.20
- Full-K2 gap: this rerun 3.50%, E9 3.62% (median instance difference -0.44)
