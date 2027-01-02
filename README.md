# Igeo Cards

[![CI](https://github.com/Skydish05/igeo-cards/actions/workflows/ci.yml/badge.svg)](https://github.com/Skydish05/igeo-cards/actions/workflows/ci.yml)

**Point your phone at something, ask _“이거 뭐예요?”_ (“what is this?”), and get a Korean vocabulary card for it.**

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL-pgvector-4169E1?logo=postgresql&logoColor=white)
![Hugging Face](https://img.shields.io/badge/SigLIP_2-Hugging_Face-FFD21E?logo=huggingface&logoColor=black)
![Gemini](https://img.shields.io/badge/Gemini-API-4285F4?logo=googlegemini&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![AWS](https://img.shields.io/badge/AWS-EC2%20%C2%B7%20S3%20%C2%B7%20ECR-FF9900?logo=amazonwebservices&logoColor=white)
![Terraform](https://img.shields.io/badge/Terraform-844FBA?logo=terraform&logoColor=white)

> **Status: live at [igeocards.com](https://igeocards.com), in invite-only testing for now.**
> Deployed on AWS with automatic deploys and monitoring (phase 2 done). The Gemini fallback and lazy example sentences are live; a photo-first redesign is under way (phase 3b), then the rest of phase 3. See [what's built](#whats-built) and the [build plan](docs/PLAN.md).

## What it does

You photograph an everyday object (a cup, a charger, a banana) and get a flashcard with:

- the **Korean word**, its **romanization** and **TOPIK level** (the official Korean proficiency scale),
- a beginner **example sentence**, with its **English translation** hidden until you tap,
- **pronunciation** of the word and the sentence, read aloud by your browser,
- **your own photo** of the object.

Every day there's a **hunt**: three things to find and photograph, two at home and one outside.

Cards go into your deck. The review screen shows your photo, you try to recall the Korean word, then grade yourself. Cards move through **Leitner boxes**, a simple spaced-repetition system: a correct answer means you see the card later, a wrong one brings it back tomorrow.

When the app isn't sure what it's looking at, it asks Gemini. If Gemini isn't sure either, it shows its top three guesses and lets you pick. Any card can be reported with **"This is wrong"**, and those reports become evaluation data.

## How it works

![Igeo Cards system architecture: phone browser, Nginx, FastAPI API, model service, Postgres with pgvector and the embed_words job on one EC2 instance; S3, ECR, SSM and monitoring in AWS; Gemini and Google sign-in at Google; GitHub Actions and Terraform for deploys](docs/architecture.svg)

1. **Upload.** The API checks the file type and size, the user's daily limit and the global daily limit, then resizes the photo to 1024 px and stores it in S3.
2. **Recognize on our own server.** A separate model service runs [SigLIP 2](https://huggingface.co/google/siglip2-base-patch16-224) and turns the photo into an embedding. The API finds the nearest words in **pgvector**. The vocabulary is 308 everyday objects (`model_service/labels_ko.csv`), each with a hand-checked Korean word, romanization and TOPIK level. This path costs nothing per photo and takes a few hundred milliseconds on CPU (see [Measured so far](#measured-so-far)).
3. **Ask Gemini only when unsure.** When the top score is low, Gemini looks at the photo and the 10 nearest words. It picks one of them, proposes a new word, or says it can't tell. A new word is saved as **unverified** and shown with a badge until an admin reviews it. Once approved and embedded, the fast path recognizes it too, so the share of photos that need the paid fallback should fall over time.
4. **Write the example sentence once per word.** The card appears as soon as the word is known. The page then asks for the sentence in a second request, so the photo never waits for the slowest LLM call. Gemini writes a Korean sentence and its translation; Pydantic validates it (Korean only, contains the word; the translation has no Korean) with at most 2 retries. A Postgres advisory lock means that when two users open the same new word at once, only one Gemini call is made.
5. **Review.** A correct answer moves the card up a box (next review after 1, 2, 4, 8, then 16 days); a wrong answer sends it back to box 1.

**Grounding rule:** the LLM never invents or changes the vocabulary of an existing word. The Korean word, romanization and level always come from the `words` table. Gemini only writes sentences, and any word it proposes stays visibly unverified until a person checks it.

**Every Gemini call is logged** to an `llm_calls` table (purpose, model, tokens, latency, success), failed and retried calls included. Cost and latency numbers come from that data, and the daily caps count it.

## Running in production

- **One EC2 instance** (t3.medium, Seoul) runs Docker Compose: Nginx (HTTPS with Let's Encrypt), the FastAPI API, the model service and Postgres with pgvector. Images are built in CI and pulled from ECR.
- **Infrastructure as code:** S3, ECR, EC2, IAM, DNS, the GitHub OIDC role, budgets and alarms are all in [Terraform](infra/terraform/).
- **CI/CD:** every push runs Ruff, the pytest suite against real Postgres + pgvector, both image builds, a gitleaks secret scan over the full history and `terraform validate`. A push to `main` then deploys through **SSM Run Command** (no SSH port open) using short-lived **OIDC** credentials (no AWS keys in GitHub), and a smoke test checks that `/health` reports the new commit. Rolling back is one workflow run with an older commit.
- **Secrets** live in SSM Parameter Store and never touch the repository.
- **Monitoring:** CloudWatch alarms email on site down (checked from the server every 5 minutes), failed EC2 status checks, low CPU credits, disk and memory use, and a TLS certificate close to expiry.
- **Abuse and cost guards:** invite-only sign-up with a daily cap on new accounts; per-user and global daily limits on uploads and on Gemini calls; per-IP rate limits in Nginx; kill switches for sign-up and Gemini; a Gemini key that only works from the server's IP, on prepaid credit; an AWS budget alert, and a budget action that stops the instance if spend runs away.

The full design (request flows, limits, security, failure modes, costs, scaling path and the alternatives considered) is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What's built

| Phase | What | State |
| --- | --- | --- |
| Core | Photo upload, recognition, example sentences, the "pick the right word" screen, register and login (Argon2, JWT), deck with paging and filters, Leitner review, "This is wrong" reports, browser text-to-speech | ✅ Done |
| 1. Recognition on pgvector | Word embeddings in Postgres; the model service loads only SigLIP's image half; regression test against the old classifier; before/after benchmark | ✅ Done |
| 2. First deploy | Limits and kill switches, Terraform, production Compose and Nginx, CI/CD with OIDC and SSM, alarms and uptime checks, tested on a phone over HTTPS | ✅ Done, live |
| 3. Gemini fallback | Vision fallback with unverified words and a per-user limit; lazy sentences with translations | 🔄 2 of 5 items |
| | After the redesign: Gemini circuit breaker, admin review queue, showing the picker only when it's really needed | ⏳ |
| 3b. Redesign | Your photo on every card, a new look, a daily hunt, a streak and a listening round | 🔄 5 of 6 items |
| 4. Ready for testers | Google sign-in, account deletion, installable PWA, mobile polish, Sentry and backups | ⏳ |
| 5. Measure | Evaluation on about 50 labeled photos (top-3 accuracy, cost per card, threshold sweep), native-speaker check of sentences, usage report | ⏳ |

About 300 automated tests cover the API, the recognizer, LLM validation and retries, limits, migrations and the server scripts. They run against a real Postgres, not a mock of it.

**Limitations today:** recognition accuracy hasn't been measured yet (that's phase 5), so the low-score threshold that sends photos to Gemini is still set very low and the fallback rarely runs. Gemini-proposed words wait for an admin review screen that isn't built yet, and generated Korean hasn't had a native-speaker review (validation can't catch a real word used wrongly). Everything runs on one server, so there's no failover.

## Measured so far

**Model service before and after phase 1.** Before: the full SigLIP 2 model, scoring the photo against all 308 words in memory. After: only the image half; the word embeddings live in Postgres (pgvector). Measured with [`model_service.bench`](model_service/bench.py) on 10 test photos × 5 repeats, on a laptop CPU (AMD Ryzen 7 8845HS) limited to 2 or 4 cores with `taskset`, before and after runs alternating on the same day. Full reports are in [`eval/results/phase1/`](eval/results/phase1/).

| SigLIP 2 base, CPU only | 2 cores, before | 2 cores, after | 4 cores, before | 4 cores, after |
| --- | --- | --- | --- | --- |
| Peak memory (RSS) | 1684 MB | 753 MB | 1684 MB | 749 MB |
| Memory while serving (RSS at end) | 1360 MB | 741 MB | 1360 MB | 736 MB |
| Model load time | 36.3 s | 2.6 s | 22.6 s | 2.5 s |
| Median latency per photo (warm) | 334.0 ms | 351.2 ms | 214.4 ms | 208.2 ms |
| p95 latency (warm) | 353.1 ms | 382.0 ms | 224.0 ms | 230.7 ms |

- **Memory roughly halved** because most of SigLIP's weights are in its text half (it has a 256k-token vocabulary), which the server no longer loads. A one-off job embeds the words instead.
- **Startup dropped from about 36 s to under 3 s** at 2 cores: the old service embedded every word on each start.
- **Latency is about the same**, since the photo goes through the same image model. At 2 cores the new path is a few percent slower (it was in two more runs too); at 4 and 16 cores it was slightly faster.
- **Same answers:** [a regression test](tests/test_recognition_regression.py) checks that the pgvector search returns the same top 3 as the old classifier on these photos, with scores within 0.1%.

Recognition accuracy, Gemini cost per card and real-use numbers will come from the evaluation in phase 5. **Nothing here is an estimate.**

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| API | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic | Typed request and response schemas, auto-generated docs at `/docs`, and the same schemas validate LLM output |
| Frontend | Jinja2 + HTMX + Tailwind/DaisyUI | Server-rendered pages keep the project focused on the backend; HTMX swaps in fragments from the same routes as the JSON API. The CSS is compiled in the Docker build, without Node |
| Database | PostgreSQL + pgvector | One database for users, cards, the vocabulary and its embeddings: a new word is one row and one vector, with no extra service |
| Recognition | SigLIP 2 (Hugging Face `transformers`) in its own container | Free per photo and fast on CPU; resized or replaced without touching the API |
| LLM | Gemini (`google-genai`) | A cheap fallback for objects the fast path doesn't know, and example sentences; structured output plus Pydantic validation |
| Storage | S3 | Photos in a private bucket; originals expire after 30 days |
| Infra | Docker Compose on EC2, ECR, Terraform, SSM | One small server for the test period, reproducible infrastructure, no SSH port open |
| CI/CD | GitHub Actions with OIDC | Tests against real Postgres, image builds, deploys with no long-lived AWS keys |

## Run it locally

You need Python 3.12 and Docker.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env    # fill in JWT_SECRET, S3_BUCKET and GEMINI_API_KEY
```

Lint and test. The tests use their own `igeo_test` database, which is created and migrated automatically.

```bash
docker compose -f infra/docker-compose.yml up -d --wait db
ruff check . && ruff format --check .
pytest -q
```

Run the whole stack in Docker (Postgres, model service and API on http://127.0.0.1:8000):

```bash
docker compose -f infra/docker-compose.yml up --build
```

<details>
<summary>Try the web UI without an AWS account</summary>

This uses an in-memory fake S3, so photos disappear on restart. Postgres and the model service must be running.

```bash
pip install -r model_service/requirements.txt   # CPU torch; large
uvicorn model_service.main:app --port 8001 &
moto_server -p 5050 &
export S3_BUCKET=igeo-cards-local AWS_ENDPOINT_URL=http://127.0.0.1:5050 AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local
python -c "import boto3; boto3.client('s3', region_name='ap-northeast-2').create_bucket(Bucket='igeo-cards-local', CreateBucketConfiguration={'LocationConstraint': 'ap-northeast-2'})"
uvicorn app.main:app --reload --port 8010   # open http://localhost:8010
```

</details>

## Repository layout

```text
app/              FastAPI service: routers, services, Jinja2 templates
model_service/    Separate container: SigLIP 2 image embeddings, the vocabulary (labels_ko.csv), embed_words job, benchmark
migrations/       Alembic migrations
tests/            pytest suite (API, recognition, LLM validation, limits, migrations, server scripts, ...)
eval/             Evaluation photos (not committed) and saved results
infra/            Docker Compose (local and production), Nginx, server scripts, terraform/
.github/          CI and deploy workflows
docs/             Plan, architecture, and AWS / deploy / Gemini setup notes
```

## Documents

- [Architecture](docs/ARCHITECTURE.md): how the system works, limits, security, what can go wrong, costs and scaling
- [Build plan](docs/PLAN.md): goals, scope and the phased checklist
- [Deploy](docs/DEPLOY.md), [AWS setup](docs/AWS_SETUP.md) and [Gemini setup](docs/GEMINI_SETUP.md): how production was set up, step by step

## Privacy

User photos and evaluation photos are never committed to this repository. In the deployed app, photos are stored in a private S3 bucket and originals are deleted after 30 days. Account deletion arrives in phase 4. Gemini is used on its paid tier, where Google doesn't use prompts or photos to improve its products.
