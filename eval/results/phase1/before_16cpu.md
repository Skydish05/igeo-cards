# Model benchmark, 2026-12-09 15:07 UTC

Command: `python -m model_service.bench eval/photos --repeat 5 --output eval/results/phase1/before_16cpu.md`

| Metric | Value |
| --- | --- |
| model | google/siglip2-base-patch16-224 |
| labels | 308 |
| photos x repeat | 10 x 5 |
| torch threads | 8 |
| CPU | AMD Ryzen 7 8845HS w/ Radeon 780M Graphics |
| usable CPUs | 16 of 16 |
| load time | 12.4 s |
| first image | 93.1 ms |
| median (warm) | 70.1 ms (n=49) |
| p95 (warm) | 84.4 ms (n=49) |
| peak RSS after load | 1690 MB |
| peak RSS total | 1690 MB |
| current RSS at end | 1368 MB |
