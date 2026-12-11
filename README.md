# Igeo Cards

[![CI](https://github.com/Skydish05/igeo-cards/actions/workflows/ci.yml/badge.svg)](https://github.com/Skydish05/igeo-cards/actions/workflows/ci.yml)

**Point your phone at something, ask _“이거 뭐예요?”_ (“what is this?”), and get a Korean vocabulary card for it.**

Each card has the Korean word, its romanization, a beginner example sentence, audio, and your own photo. Cards go into a personal deck that you review with Leitner boxes (a simple spaced-repetition system).

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL-pgvector-4169E1?logo=postgresql&logoColor=white)
![Hugging Face](https://img.shields.io/badge/SigLIP_2-Hugging_Face-FFD21E?logo=huggingface&logoColor=black)
![Gemini](https://img.shields.io/badge/Gemini-API-4285F4?logo=googlegemini&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![AWS](https://img.shields.io/badge/AWS-EC2%20%C2%B7%20S3%20%C2%B7%20ECR-FF9900?logo=amazonwebservices&logoColor=white)
![Terraform](https://img.shields.io/badge/Terraform-844FBA?logo=terraform&logoColor=white)

> **Status: in active development.** The core app works locally. Deployment to AWS and the Gemini fallback are next. See [Status](#status) and the [build plan](docs/PLAN.md).

## Architecture

![Igeo Cards system architecture: phone browser, Nginx, FastAPI API, model service, Postgres with pgvector and the embed_words job on one EC2 instance; S3, ECR, SSM and monitoring in AWS; Gemini and Google sign-in at Google; GitHub Actions and Terraform for deploys](docs/architecture.svg)

The full design is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): request flows, limits and abuse protection, security, failure modes, costs, the scaling path, and the alternatives that were considered.

## How it works

This is the target design. Steps 2, 4 and 5 work today; the rest arrive in phases 1–4 (see [Status](#status)).

1. **Upload.** The phone resizes the photo and sends it to the API (FastAPI). The API checks the file and the user's daily limit, then stores the photo in S3.
2. **Recognize on our own server.** A separate model service runs [SigLIP 2](https://huggingface.co/google/siglip2-base-patch16-224) and compares the photo with a curated vocabulary of everyday objects (`model_service/labels_ko.csv`, 308 words). Each word has a hand-checked Korean word, romanization and TOPIK level.
3. **Ask Gemini only when unsure.** When the match score is low, Gemini looks at the photo and either picks one of the top candidates or proposes a new word. New words are marked **unverified** until an admin reviews them. After approval, the fast path learns them, so the share of photos that need Gemini should fall over time.
4. **Write the example sentence once.** Gemini writes one beginner Korean sentence and its English translation, which stays hidden until tapped. The card appears first; the sentence loads in a second request, so the photo never waits for it. The output is validated against a Pydantic schema, retried at most twice, and stored on the word under a Postgres lock, so every user who photographs a cup shares one generated sentence and one Gemini call.
5. **Review.** Cards go into the user's deck. A correct answer moves a card up a box (review after 1, 2, 4, 8, then 16 days); a wrong answer sends it back to box 1.

**Grounding rule:** the LLM never invents or changes the vocabulary. The Korean word, romanization and level come from the reviewed word list; the LLM only writes the sentence, and any word it proposes stays visibly unverified until a human checks it.

## Status

| Area | State |
| --- | --- |
| Photo upload: type and size checks, resizing, S3 storage | ✅ Built |
| Recognition: SigLIP 2 image embeddings from a separate model service, matched to words in pgvector | ✅ Built (same top 3 as the old classifier on the bench photos; before/after benchmark next) |
| Example sentences with a hidden English translation, written once per word on first view (schema validation, retries, a Postgres advisory lock) | ✅ Built |
| "Pick the right word" screen when recognition is unsure | ✅ Built |
| Register and login (Argon2, JWT), `GET /me` | ✅ Built |
| Deck with paging and box filter, card deletion | ✅ Built |
| Leitner review flow | ✅ Built |
| "This is wrong" feedback | ✅ Built |
| Browser text-to-speech for the word and sentence | ✅ Built |
| Dockerfiles and local Docker Compose | ✅ Built |
| Daily photo limit (429 with `Retry-After`), global daily Gemini cap, kill switches, every Gemini call logged to `llm_calls` | ✅ Built |
| CI on every push and pull request: Ruff, tests against pgvector, both image builds, secret scan (gitleaks) | ✅ Built |
| Terraform, deploy pipeline, first deploy on AWS | ⏳ Phase 2 |
| Gemini vision fallback, translations, admin review queue | ⏳ Phase 3 |
| Google sign-in, photo on the review card, PWA, account deletion | ⏳ Phase 4 |
| Evaluation on about 50 labeled photos, usage dashboard | ⏳ Phase 5 |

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

The full stack as planned; [Status](#status) shows what's built.

| Layer | Choice | Why |
| --- | --- | --- |
| API | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic | Typed request and response schemas, auto-generated docs at `/docs`, and the same schemas validate LLM output |
| Frontend | Jinja2 + HTMX + Tailwind/DaisyUI | Server-rendered pages keep the project focused on the backend; HTMX swaps in fragments from the same routes as the JSON API |
| Database | PostgreSQL + pgvector | One database for users, cards, the vocabulary and its embeddings: a new word is one row and one vector, with no extra service |
| Recognition | SigLIP 2 (Hugging Face `transformers`) in its own container | Free per photo and fast on CPU; resized or replaced without touching the API |
| LLM | Gemini (`google-genai`) | Cheap fallback for objects the fast path doesn't know, and example sentences; every call is logged with tokens and latency, so cost comes from data |
| Storage | S3 | Original photos for 30 days, thumbnails while the card exists, database backups |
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
model_service/    Separate container: SigLIP 2, the vocabulary (labels_ko.csv), benchmark script
migrations/       Alembic migrations
tests/            pytest suite (API, recognition client, Leitner logic, migrations, ...)
eval/             Evaluation photos (not committed), results (committed)
infra/            Docker Compose (Terraform and Nginx config coming in phase 2)
docs/             PLAN.md (checklist), ARCHITECTURE.md (design), architecture.svg
```

## Documents

- [Architecture](docs/ARCHITECTURE.md): how the system works, limits, security, what can go wrong, costs and scaling
- [Build plan](docs/PLAN.md): goals, scope and the phased checklist

## Privacy

User photos and evaluation photos are never committed to this repository. In the deployed app, original photos are deleted after 30 days, thumbnails are deleted with their card, and deleting an account removes all of its data.
