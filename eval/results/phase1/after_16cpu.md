# Model benchmark, 2026-12-09 15:07 UTC

Command: `python -m model_service.bench eval/photos --repeat 5 --output eval/results/phase1/after_16cpu.md`

| Metric | Value |
| --- | --- |
| model | google/siglip2-base-patch16-224 |
| photos x repeat | 10 x 5 |
| torch threads | 8 |
| CPU | AMD Ryzen 7 8845HS w/ Radeon 780M Graphics |
| usable CPUs | 16 of 16 |
| load time | 2.3 s |
| first image | 94.7 ms |
| median (warm) | 68.5 ms (n=49) |
| p95 (warm) | 82.9 ms (n=49) |
| peak RSS after load | 359 MB |
| peak RSS total | 754 MB |
| current RSS at end | 739 MB |
