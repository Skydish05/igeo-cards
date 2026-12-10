# Phase 1 before/after benchmark

Model service memory, load time and latency before and after phase 1. Before, it loaded all of SigLIP 2 and scored each photo against every word in memory. After, it loads only the image tower, and the word embeddings live in Postgres.

- **before_\*.md:** the old classifier, run from commit `d31c1d7` (the last commit with `/classify`) on the same 308-word `labels_ko.csv`.
- **after_\*.md:** the image embedder at commit `e670631`.
- Run on 2026-12-10 on one laptop (AMD Ryzen 7 8845HS), alternating before and after runs so background load hit both sides alike. `2vcpu` pins cores 0 and 1 (one physical core, two hyperthreads, like a 2-vCPU EC2 instance); `4vcpu` pins cores 0-3.
- Each report's first line has the exact command. Every number comes from `python -m model_service.bench`.

The October reports (324 words, older library versions) were replaced by these, because only a same-day run on the same word list is a fair comparison. They are still in git history.
