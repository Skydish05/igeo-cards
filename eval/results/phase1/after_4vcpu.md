# Model benchmark, 2026-12-09 15:06 UTC

Command: `python -m model_service.bench eval/photos --threads 4 --repeat 5 --output eval/results/phase1/after_4vcpu.md`

| Metric | Value |
| --- | --- |
| model | google/siglip2-base-patch16-224 |
| photos x repeat | 10 x 5 |
| torch threads | 4 |
| CPU | AMD Ryzen 7 8845HS w/ Radeon 780M Graphics |
| usable CPUs | 4 of 16 |
| load time | 2.5 s |
| first image | 237.9 ms |
| median (warm) | 208.2 ms (n=49) |
| p95 (warm) | 230.7 ms (n=49) |
| peak RSS after load | 360 MB |
| peak RSS total | 749 MB |
| current RSS at end | 736 MB |
