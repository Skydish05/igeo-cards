# Model benchmark, 2026-12-09 15:06 UTC

Command: `python -m model_service.bench eval/photos --threads 4 --repeat 5 --output eval/results/phase1/before_4vcpu.md`

| Metric | Value |
| --- | --- |
| model | google/siglip2-base-patch16-224 |
| labels | 308 |
| photos x repeat | 10 x 5 |
| torch threads | 4 |
| CPU | AMD Ryzen 7 8845HS w/ Radeon 780M Graphics |
| usable CPUs | 4 of 16 |
| load time | 22.6 s |
| first image | 227.0 ms |
| median (warm) | 214.4 ms (n=49) |
| p95 (warm) | 224.0 ms (n=49) |
| peak RSS after load | 1684 MB |
| peak RSS total | 1684 MB |
| current RSS at end | 1360 MB |
