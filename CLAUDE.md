# Igeo Cards (Korean photo vocab app)

Web app where a user photographs an everyday object and gets a Korean vocabulary card (word, romanization, one Korean example sentence with a hidden English translation, audio, and their own photo). Cards go into a personal deck reviewed with Leitner boxes. Recognition is SigLIP 2 embeddings searched in pgvector, with a Gemini vision fallback that proposes new words for admin review. The goal is a fully featured, deployed app used by real testers, as a portfolio project for Backend / AI Engineer internship applications, so it must be deployed, tested, and evaluated with real numbers.

The full plan (architecture, schema, endpoints, phased checklist) is in `docs/PLAN.md`. Follow it. Work on ONE checklist item at a time and tell me which item you are on. Design details (limits, security, failure modes, costs, scaling) are in `docs/ARCHITECTURE.md`; keep it in sync when a design decision changes.

## Stack
- Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, PostgreSQL with pgvector
- Pydantic v2 for all request, response, and LLM-output schemas
- Frontend: Jinja2 templates + HTMX + Tailwind (DaisyUI), installable as a PWA. No React.
- Model service (separate container): Hugging Face `transformers`, SigLIP 2 image embeddings; label embeddings come from the `embed_words` job
- LLM: Google Gemini (`google-genai`) for the vision fallback and example sentences
- Auth: Argon2 + JWT, Google sign-in (OIDC)
- Storage: S3 (boto3). Deploy: Docker Compose on EC2, images in ECR, AWS resources in Terraform, GitHub Actions with OIDC, SSM instead of SSH
- Tooling: Ruff (lint + format), pytest, pydantic-settings for config

## Layout
- `app/` FastAPI service (routers/, services/, templates/, static/)
- `model_service/` separate container; `labels_ko.csv` is the seed vocabulary, loaded into the `words` table
- `eval/` evaluation photos, ground-truth labels, `run_eval.py`, saved results
- `infra/` compose files, Nginx config, `terraform/`
- `migrations/`, `tests/`, `.github/workflows/`, `docs/`

## Commands
Update these as they become real; keep them accurate.
- Setup: `python3.12 -m venv .venv && source .venv/bin/activate` (system pip is PEP 668-locked)
- Install: `pip install -e ".[dev]"`
- Install model service deps (CPU torch, large): `pip install -r model_service/requirements.txt`
- Lint/format: `ruff check . && ruff format --check .` (Ruff is pinned in `pyproject.toml`, so the install above gives the same version as CI)
- Start Postgres (needed by the app and DB tests): `docker compose -f infra/docker-compose.yml up -d --wait db`
- Test: `pytest -q` (DB tests use a separate `igeo_test` database, created and migrated automatically)
- Secret scan, the same check CI runs (scans the git history; `.env` is git-ignored, so not scanned): `docker run --rm -v "$PWD:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.30.1 git /repo --redact --no-banner`
- Lint the GitHub workflows: `docker run --rm -v "$PWD:/repo:ro" --workdir /repo rhysd/actionlint:1.7.12`
- CI (`.github/workflows/ci.yml`) runs lint, tests, both image builds, the secret scan and `terraform fmt -check` / `validate` on every push to `main` and every pull request, then deploys pushes to `main`
- AWS sign-in (Builder ID, short-lived credentials; see `docs/AWS_SETUP.md`): `aws login --profile igeo` (the Igeo Cards account, where everything is built) or `--profile igeo-mgmt` (the org's management account, read-only use)
- Terraform, in `infra/terraform/` (state in S3; `terraform.tfvars` is git-ignored, copy `terraform.tfvars.example`; the provider refuses any account but Igeo Cards):
  `AWS_PROFILE=igeo terraform -chdir=infra/terraform init`, then `plan -out=x.tfplan`, read it, then `apply x.tfplan`.
  Format and check like CI: `terraform -chdir=infra/terraform fmt -check -recursive && terraform -chdir=infra/terraform validate`
- Shell on the server (no SSH): `aws ssm start-session --profile igeo --target $(terraform -chdir=infra/terraform output -raw instance_id)` (needs the Session Manager plugin for the AWS CLI)
- Deploy: automatic on every push to `main` once CI passes (`.github/workflows/deploy.yml`, called by `ci.yml`). Roll back: `gh workflow run deploy.yml --repo Skydish05/igeo-cards --ref main -f sha=<full sha>`
- Deploy by hand, if the workflow can't run (images must already be in ECR; first deploy and certificate steps in `docs/DEPLOY.md`):
  `aws ssm send-command --profile igeo --instance-ids <instance_id> --document-name AWS-RunShellScript --parameters 'commands=["cd /opt/igeo-cards/repo && git fetch -q origin && git checkout -q --detach <sha> && bash infra/server/deploy.sh <sha>"]'`
- Alarms that are firing: `aws cloudwatch describe-alarms --profile igeo --state-value ALARM --query 'MetricAlarms[].AlarmName'`
- Check the server scripts: `docker run --rm -v "$PWD:/mnt:ro" -w /mnt koalaman/shellcheck:v0.11.0 infra/server/*.sh`
- Recognition regression test, same top 3 as `eval/results/classify_top3_before.json` (real model + local eval photos; needs the model service deps): `pytest -m model`
- Compile the CSS (`app/styles/app.css` into `app/static/app.css`, git-ignored). Needed once before running locally, and again after using a new class in a template or script; the API image does it itself: `docker build --target css-out --output app/static .`
- Run locally (no Docker yet): `uvicorn app.main:app --reload` (needs `JWT_SECRET`, `S3_BUCKET`, `GEMINI_API_KEY` in `.env`; see `.env.example`)
- Run model service locally: `uvicorn model_service.main:app --port 8001`
- Try the web UI locally without AWS (fake in-memory S3; photos vanish on restart), with Postgres and the model service running:
  `moto_server -p 5050 &` then
  `export S3_BUCKET=igeo-cards-local AWS_ENDPOINT_URL=http://127.0.0.1:5050 AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local`,
  `python -c "import boto3; boto3.client('s3', region_name='ap-northeast-2').create_bucket(Bucket='igeo-cards-local', CreateBucketConfiguration={'LocationConstraint': 'ap-northeast-2'})"`,
  `uvicorn app.main:app --reload --port 8010`, open http://localhost:8010
- Benchmark the model service's image embedder (latency, peak memory): `python -m model_service.bench eval/photos`
- Benchmark as a 2-vCPU box (cores 0 and 1 are one physical core on the dev laptop), saved to eval/results: `taskset -c 0,1 python -m model_service.bench eval/photos --threads 2 --repeat 5 --output eval/results/phase1/after_2vcpu.md`
- Run locally with Docker (Postgres, model service, API on 127.0.0.1:8000): `docker compose -f infra/docker-compose.yml up --build`
- Migrate: `alembic upgrade head`
- Sync `labels_ko.csv` into the `words` table (the Docker image does this on start): `python -m app.seed_words`
- Embed verified words that have no embedding yet (run after the sync above): `python -m model_service.embed_words`, or in Docker `docker compose -f infra/docker-compose.yml run --rm embed_words`
- Make missing card thumbnails in S3 and delete leftover ones (every deploy runs it; safe to repeat): `python -m app.sync_thumbnails`
- New migration after a model change: `alembic revision --autogenerate -m "..."`, then review the file by hand
- Eval (not yet available): `python eval/run_eval.py`

## Rules
1. Korean word, romanization, and TOPIK level ALWAYS come from the `words` table. Verified rows come from `labels_ko.csv` or from admin review. Only the Gemini vision fallback may propose a new word: it is saved as `unverified`, shown with a badge, and never overwrites an existing word. The sentence generator writes only `example` and `example_en` and must never change the vocabulary fields. The fast path only matches verified words.
2. All LLM output is validated against a Pydantic schema, with at most 2 retries.
3. Every behavior change comes with a test. Run lint and tests before saying a task is done.
4. No secrets in the repo. Config comes from environment variables; keep `.env.example` current.
5. Never commit user photos or eval photos that show people or personal information.
6. Do not add Redis, a job queue, or new services unless `docs/PLAN.md` says so or I ask.
7. Never state a metric (accuracy, latency, cost, cache hit rate) that was not produced by a script in this repo.
8. Keep changes small. Propose a short plan first for anything touching more than 3 files, and wait for my go-ahead.
9. Write short comments explaining WHY for non-obvious decisions. I need to explain every design choice in interviews.
10. Every Gemini call is logged to `llm_calls` (purpose, model, tokens, latency, success), failed ones included, so cost and latency numbers come from data.

## Git
Small commits, one per checklist item, message format `feat: ...`, `fix: ...`, `test: ...`, `chore: ...`.
