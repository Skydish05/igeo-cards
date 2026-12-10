# Model benchmark, 2026-12-09 15:05 UTC

Command: `python -m model_service.bench eval/photos --threads 2 --repeat 5 --output eval/results/phase1/before_2vcpu.md`

| Metric | Value |
| --- | --- |
| model | google/siglip2-base-patch16-224 |
| labels | 308 |
| photos x repeat | 10 x 5 |
| torch threads | 2 |
| CPU | AMD Ryzen 7 8845HS w/ Radeon 780M Graphics |
| usable CPUs | 2 of 16 |
| load time | 36.3 s |
| first image | 353.8 ms |
| median (warm) | 334.0 ms (n=49) |
| p95 (warm) | 353.1 ms (n=49) |
| peak RSS after load | 1684 MB |
| peak RSS total | 1684 MB |
| current RSS at end | 1360 MB |
