# Model benchmark, 2026-12-09 15:06 UTC

Command: `python -m model_service.bench eval/photos --threads 2 --repeat 5 --output eval/results/phase1/after_2vcpu.md`

| Metric | Value |
| --- | --- |
| model | google/siglip2-base-patch16-224 |
| photos x repeat | 10 x 5 |
| torch threads | 2 |
| CPU | AMD Ryzen 7 8845HS w/ Radeon 780M Graphics |
| usable CPUs | 2 of 16 |
| load time | 2.6 s |
| first image | 402.7 ms |
| median (warm) | 351.2 ms (n=49) |
| p95 (warm) | 382.0 ms (n=49) |
| peak RSS after load | 360 MB |
| peak RSS total | 753 MB |
| current RSS at end | 741 MB |
