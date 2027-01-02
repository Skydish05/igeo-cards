# Igeo Cards: Build Plan

Dec 9, 2026 · @Pavel · replaces the Oct 27 14-day plan · redesign (phase 3b) added Jan 1, 2027

The design details (limits, security, failure modes, costs, scaling) are in [`ARCHITECTURE.md`](ARCHITECTURE.md). This file is the plan and the checklist.

**Igeo Cards** (이거, "this one"): point your phone at something, ask *이거 뭐예요?*, and get a Korean vocabulary card for it. The card has the word, its romanization, a beginner example sentence with a hidden English translation, audio, and your own photo on the review side.

## Goals and scope

**Goal:** finish the app with its full feature set, deploy it on AWS, and let a group of real testers (classmates, international students) use it. The project anchors a Backend / AI Engineer CV, so every technology in it needs a reason that holds up in an interview. Making money from it is a possible later step and out of scope for now.

**In scope**

- Photo to card, with a fast path (SigLIP 2 + pgvector) and a Gemini vision fallback for objects the fast path doesn't know
- A vocabulary that grows from real use: new words proposed by Gemini, reviewed by an admin, then learned by the fast path
- Email/password and Google sign-in, personal decks, Leitner review, "this is wrong" feedback
- A photo-first design, and reasons to come back: a daily hunt (three things to find), a streak, and a listening round
- Per-user daily limits and a global daily Gemini cap
- Admin pages: word review queue and a usage dashboard
- Installable PWA, privacy notice, account deletion
- FastAPI + PostgreSQL/pgvector + S3, Docker Compose on EC2, Terraform, GitHub Actions with OIDC
- An offline evaluation on about 50 of your own photos, plus metrics from real use

**Out of scope for now**

- Redis, Celery or any job queue; Kubernetes/ECS; RDS; React; LangChain
- A native mobile app; a full SM-2 spaced-repetition algorithm; custom-trained models
- Payments, subscriptions, marketing
- Leaderboards, friends, chat (until testers ask for them)
- Load testing (add later only if there's time)

**Assumptions**

- About 3-4 hours per day; no fixed calendar dates this time, phases are done in order. One exception: phase 3b (the redesign) comes before the rest of phase 3, while nobody is testing yet
- One EC2 instance is enough for the testers; its size is decided by measurement in phase 1

## What's already built

These stay. The phases below change some of them.

- Register/login with Argon2 and JWT, `GET /me`
- `POST /cards/from-photo`: type and size checks, resizing, S3 upload, the `words` cache, SigLIP 2 zero-shot recognition through the model service, and Gemini example sentences validated with Pydantic and retried
- Low-score picker: `POST /photos/{id}/label` when the recognition score is below `RECOGNITION_MIN_SCORE`
- Deck (`GET /cards` with paging and a box filter), `GET /cards/{id}`, `DELETE /cards/{id}`
- Leitner review (`/review/next`, `/review/{card_id}`)
- "This is wrong" feedback (`POST /feedback`)
- Browser text-to-speech for the word and sentence
- Upload page with Jinja2 + HTMX + DaisyUI
- Dockerfiles for both services and a local `infra/docker-compose.yml`
- Model benchmarks at 2 and 4 vCPU (October: peak RSS 2102 MB with 324 words; the text tower is most of the weights). Replaced by the phase 1 before/after reports in `eval/results/phase1/`
- Tests for all of the above

## Architecture

The API is still the only service the browser talks to. The change from the old plan: the model service no longer classifies. It only turns a photo into an embedding, and the vocabulary (with its embeddings) lives in Postgres, so adding a word never means redeploying the model.

```mermaid
flowchart LR
  phone["Phone browser (PWA, HTMX)"] -->|HTTPS| nginx["Nginx + Let's Encrypt"]
  nginx --> api["API (FastAPI)"]
  api -->|"originals, thumbnails"| s3[("S3")]
  api -->|"POST /embed/image"| ms["Model service (SigLIP 2 image tower)"]
  api -->|"nearest words"| db[("Postgres + pgvector")]
  api -->|"name the object; write the sentence"| gemini["Gemini API"]
  api -->|"sign-in"| google["Google OIDC"]
  job["embed_words job (SigLIP 2 text tower)"] -->|"word embeddings"| db
```

**Why it's built this way (interview answers)**

- **Separate model service:** the ML dependencies and memory live in one container that can be resized or replaced without touching the API.
- **Embeddings in pgvector, not inside the model service:** the vocabulary becomes data instead of a file baked into an image. A new word is one row plus one vector. Postgres is already there, so this adds no new service.
- **The text tower only runs in a job:** label embeddings change only when words change, so loading the text half of SigLIP for every request wastes memory. The serving process loads only the image tower.
- **Gemini only as a fallback:** the fast path costs nothing per photo. Gemini is paid per call, so it only runs when the fast path isn't confident.
- **A growing vocabulary:** words Gemini proposes are reviewed, embedded, and then recognized by the fast path, so the share of photos that need Gemini should fall over time. That trend is measured (see "Metrics").

## Recognition pipeline

**`POST /cards/from-photo`, step by step**

1. The browser downscales the photo to 1024 px before uploading (fast on mobile data). The server still checks the file type (JPEG/PNG/WebP) and size (5 MB cap), re-encodes it, and checks the user's daily upload limit (429 when it's used up).
2. Store the original and a thumbnail (800 px on the long side, because the card and review screens show the photo at full phone width) in S3.
3. The model service returns the normalized image embedding plus SigLIP's logit scale and bias.
4. pgvector returns the 10 nearest **verified** words. The API turns cosine similarity into the same sigmoid score `/classify` gives today (`sigmoid(scale * cos + bias)`), so the threshold keeps its meaning.
5. **Fast path:** if the top score is at or above `RECOGNITION_MIN_SCORE`, use that word. No LLM call for recognition.
6. **Fallback:** otherwise, if the user's daily fallback limit and the global Gemini cap allow it, send the photo (at Gemini's `low` media resolution, about 280 tokens) and the 10 candidates to Gemini with a structured-output schema. Gemini answers one of three ways:
   - **one of the candidates:** use it;
   - **a new object:** normalize its English name and look it up in `words` (including unverified words, so two users photographing the same new thing share one row). If it isn't there, insert it as `unverified` with Gemini's Korean word and romanization;
   - **can't tell:** show the existing "Is it one of these?" picker.

   The answer is validated with Pydantic (a candidate answer must be in the candidate list, `korean` must be Hangul, `romanization` must be Latin letters), with at most 2 retries.
7. Create the `user_cards` row (one per user per word) and return the card right away. Unverified words show an "unverified" badge.
8. **The sentence loads lazily:** the card fragment calls `GET /words/{id}/sentence` on load. If the word has no sentence yet, that route takes a Postgres advisory lock on the word (so two users hitting the same new word cause one Gemini call, not two), generates `example` and `example_en` in one call, validated and retried the same way, and caches them on the word. The slowest LLM call is never part of the photo request.

Every Gemini call is written to `llm_calls` (model, tokens, latency, success), so cost and latency come from data, not estimates.

**When a limit is reached:** with the user's fallback limit or the global Gemini cap used up, step 6 goes straight to the picker, and step 8 answers "sentence coming later" until the cap resets. The full set of limits (per-IP in Nginx, per user, global, kill switches) is in `ARCHITECTURE.md` section 5.

**Growing the vocabulary**

1. `labels_ko.csv` stays as the seed: the first migration's data load marks those rows `verified`, `source = seed`.
2. The admin review queue lists unverified words with their photos. The actions:
   - **approve**, optionally after editing the Korean word, romanization or TOPIK level (editing the word clears the sentence so it's regenerated);
   - **merge** into an existing word (moves users' cards; this fixes synonyms like "mug" vs "cup");
   - **reject** (for junk such as "blurry photo"; removes its cards).
3. `python -m model_service.embed_words` embeds every verified word whose embedding is missing or was made by a different model (`embedding_model` column), then exits. Deploys run it after migrations, and the admin runs it after a review session.

**Card generation**

- One Gemini call writes `example` (Korean only, beginner level, uses the word) and `example_en` (its English translation). The existing "Korean only" validator stays on `example`; `example_en` must contain no Hangul.
- The sentence generator never changes the word, romanization or TOPIK level.
- The translation is hidden on the card until tapped.

**Pronunciation:** browser speech synthesis (`ko-KR`), as built.

## Data model changes

The five existing tables stay. Three tables are added.

| Table | Change | Why |
| --- | --- | --- |
| words | + `embedding vector(768)` (SigLIP 2 base's size; confirm from the model config), + `embedding_model` | Fast-path recognition in pgvector; re-embed after a model change |
| words | + `status` (verified / unverified / rejected); `source` values become `seed` / `vlm` | New words from Gemini are kept apart until reviewed |
| words | + `example_en`; `topik_level` becomes nullable | Translation; Gemini-proposed words get a level at review |
| words | + `hunt` (home / outside, from a new column in `labels_ko.csv`) | Only hand-picked words go in the daily hunt: easy to find, no near-synonyms (cup / mug), and never anything private such as an ID card or a key |
| users | `password_hash` nullable, + `google_sub` (unique), + `is_admin` | Google sign-in; admin pages |
| photos | + `thumb_key`, + `route` (fast / vlm / user) | The photo on the card, in the deck and in review; fallback rate becomes a simple query |
| llm_calls (new) | id, user_id, purpose (vision / sentence), model, input_tokens, output_tokens, latency_ms, ok, created_at | Cost per card, latency, the global daily cap |
| daily_hunt_words (new) | day, word_id (primary key: both) | Today's three words, the same for everyone. Stored, so a vocabulary change can't swap them halfway through the day |
| reviews (new) | id, user_id, word_id, kind (recall / listen), correct, created_at | One row per answer. `user_cards` only keeps totals, and the streak and "reviews per active user" need dates |

The Postgres image becomes `pgvector/pgvector:pg17` (same major version, plus the extension). With a vocabulary of a few thousand words an exact scan is fast enough; add an HNSW index only when `EXPLAIN ANALYZE` shows the need.

## API and pages

Only changes are listed; the existing routes stay.

| Method | Route | Auth | Change |
| --- | --- | --- | --- |
| POST | /cards/from-photo | yes | pgvector fast path + Gemini fallback; 429 on the daily limit |
| POST | /photos/{id}/label | yes | Stays: used from "This is wrong" and when Gemini can't tell |
| GET | /words/{id}/sentence | yes | New: returns the example sentence, generating it once if missing |
| GET | /today | yes | New: today's hunt and what's found, cards due, the streak and this week |
| POST | /review/{card_id} | yes | Also writes a `reviews` row |
| GET, POST | /practice/listen | yes | New: a listening question (one word, four of the user's photos) and its answer |
| GET | /auth/google/login, /auth/google/callback | no | New: Google sign-in (OIDC via Authlib) |
| POST | /auth/logout | yes | New: clears the session cookie |
| DELETE | /me | yes | New: deletes the account, its rows and its S3 objects |
| GET | /admin/words | admin | New: review queue, filtered by status |
| POST | /admin/words/{id}/approve, /merge, /reject | admin | New: review actions |
| GET | /admin/stats | admin | New: usage dashboard |
| POST | /embed/image (model service) | internal | Replaces `/classify` |

**Session decision:** the web UI moves from a JWT in `localStorage` to the same JWT in an `HttpOnly`, `Secure`, `SameSite=Lax` cookie. Page scripts can't read it, which protects it from XSS, and the Google callback (a redirect) can set it. The JSON API still accepts `Authorization: Bearer` for `/docs` and tests.

**Pages:** the user's photo is the card, and the Korean word is a yellow label stuck onto it. A bottom menu has Today, My cards and Review, plus a Photo button that is always within reach.

- **Today** (home): three things to find, cards due, this week's streak
- **New card:** the photo fills the top and the word label drops onto it
- **My cards:** a photo grid, with five squares for the Leitner box
- **Review:** the photo and "이거 뭐예요?", with the word on the back. A card without a photo asks with the English word, as today
- **Listening round:** plays a word; the user taps the matching photo
- **Welcome:** what the app does, and sign-in

The app gets a web manifest and a service worker that caches only static files, never API responses, so it can be installed on a phone's home screen.

## Infrastructure and deployment

**By hand, once** (steps in [AWS_SETUP.md](AWS_SETUP.md)): put MFA on the AWS Builder ID, upgrade to the Paid plan and activate advanced features, put MFA on the management account's root user, allow Seoul in the org's region SCP, sign in to the CLI, create the S3 bucket for Terraform state, and buy the domain. Everything is built in the **Igeo Cards** member account of the AWS Organization, in Seoul (`ap-northeast-2`); ARCHITECTURE.md open question 2 says why. Day to day you sign in with the Builder ID, which assumes a role in each account; there are no IAM users. The CLI signs in with `aws login` (short-lived credentials), so there are no access keys.

**Terraform (`infra/terraform/`)**, with state in S3 (`use_lockfile = true`):

- S3 bucket for photos: private, with lifecycle rules that delete originals under `photos/` after 30 days and backups under `backups/` after 14 days; thumbnails under `thumbs/` live as long as the card
- ECR repositories for the API and model-service images, with a lifecycle policy that keeps the last 5 images (each model-service image is several GB)
- EC2 instance with an Elastic IP and an instance role (S3 access, ECR pull, SSM), `cpu_credits = "standard"` so a busy CPU slows down instead of billing extra
- Daily EBS snapshots through Data Lifecycle Manager, 7 kept
- Security group: 80 and 443 only. No port 22: access goes through SSM Session Manager.
- GitHub OIDC provider and a deploy role limited to pushing to ECR and sending SSM commands to this instance
- An uptime check on `/health` (from the server through its public address; a Route 53 check would need us-east-1, which the org's region policy blocks), and CloudWatch alarms for site down, disk, memory, CPU credits, EC2 status checks and certificate expiry, all emailing through SNS
- AWS Budgets alert at a low monthly amount

**Secrets** (Gemini key, JWT secret, Google client secret, DB password) live in SSM Parameter Store, created by hand, never in Terraform state or the repo. The deploy step writes them to an env file on the instance readable only by its owner.

**Docker:** `infra/docker-compose.prod.yml` runs Nginx, the API, the model service and Postgres from ECR images. Multi-stage builds, non-root users, and the Hugging Face cache in a volume, as already built. On a single box, out-of-memory and a full disk are the likeliest outages, so: a memory limit per container, a 2 GB swap file, Docker log rotation, `docker image prune` on every deploy, and the model revision pinned to a commit hash.

**Nginx:** `client_max_body_size 6m` (the default 1 MB would reject phone photos), per-IP `limit_req` on `/auth/*` and `/cards/from-photo`, and uvicorn trusts `X-Forwarded-For` only from Nginx.

**GitHub Actions**

- `ci.yml` on every push and pull request: Ruff, pytest against a `pgvector/pgvector:pg17` service container, both image builds, gitleaks, `terraform fmt -check` and `terraform validate`
- `deploy.yml` on pushes to `main`: assume the deploy role through OIDC, push images tagged with the commit SHA to ECR, then send an SSM command to the instance that pulls, runs `alembic upgrade head`, runs `embed_words`, and restarts the stack. Finish with a smoke test of `https://<domain>/health` and fail the workflow if it doesn't answer.
- **Rollback:** the same workflow, run by hand with an older SHA. It only works if every migration is backward compatible with the previous release (expand first, contract one release later), and going back past a migration needs a downgrade first ([DEPLOY.md](DEPLOY.md), Rollback).

**Operations**

- JSON logs with a request ID; Sentry for exceptions in both services
- Nightly `pg_dump` to `s3://.../backups/` from a host cron job, and one restore into a scratch database to prove the backup works
- Instance size: the smallest one where `docker stats` shows headroom with the full stack running **and** the `embed_words` job running

**Privacy**

- The upload page says what is kept: originals for 30 days (for "this is wrong" reports and evaluation), thumbnails until the card is deleted, everything when the account is deleted.
- The notice also says the admin may see photos of unrecognized objects in the review queue.
- Photos are sent to Google (Gemini) when the fast path isn't sure. Check the current Gemini API terms: free-tier prompts may be used to improve Google's products, so use a billing-enabled key before testers' photos go to Gemini, and say so in the notice.
- Read the basics of Korea's Personal Information Protection Act (PIPA) before inviting outside users.

## Evaluation and metrics

**Offline evaluation (`eval/run_eval.py`)**

1. About 50 photos of everyday objects, with no people or personal information, labeled in `eval/labels.csv` (`filename, label_en, in_vocab`). Include hard cases: bad lighting, clutter, and objects that aren't in the vocabulary.
2. Run three configurations: fast path only, Gemini only, and the hybrid. For Gemini, compare `low` and default media resolution (cost vs accuracy).
3. Record top-1 and top-3 accuracy (top-1 for Gemini), median and p95 latency, cost per card (from `llm_calls` token counts and the current price list, with its date), and the fallback rate.
4. Sweep `RECOGNITION_MIN_SCORE` and pick the value with the best accuracy/cost trade-off; save every run to `eval/results/`.
5. Korean quality: a native speaker reviews a sample of generated sentences and Gemini-proposed words. Optional: an LLM judge scores the same sample, and you report how often it agrees with the human.

**Before/after for the model service:** run `model_service.bench` before and after the phase 1 change and keep both reports. A regression test must show that the pgvector path gives the same top-3 as the old `/classify` on the 10 bench photos.

**Real-use metrics:** one module of SQL queries feeds both `/admin/stats` and a report script that saves markdown to `eval/results/`:

- users, weekly active users, photos per day
- fallback rate per week (the "growing vocabulary" trend)
- cache hit rate (cards served from an existing sentence vs newly generated)
- Gemini cost per day and per card
- "this is wrong" reports per 100 cards
- reviews per active user (from `reviews`)
- share of active users who find at least one hunt word per week

## Checklist

One item at a time, one commit per item. Each phase ends with lint and tests passing.

**Phase 0: rename to Igeo Cards**

- [x] Rename in code and config: `pyproject.toml` (`igeo-cards`), `.env.example` and `app/config.py` (DB `igeo`, test DB `igeo_test`), compose project name, test bucket names, FastAPI titles, page title/header and the `localStorage` key, Dockerfile comments, README, CLAUDE.md commands. The compose project name change starts a fresh local DB volume.

**Phase 1: recognition on pgvector**

- [x] Postgres image to `pgvector/pgvector:pg17`; migration for the extension and the `words` columns (`embedding`, `embedding_model`, `status`, source values, `example_en`, nullable `topik_level`)
- [x] Words in Postgres: `python -m app.seed_words` syncs `labels_ko.csv` into `words` on every API start; `embed_words` job (text tower only) fills missing or outdated embeddings; save the `/classify` top-3 baseline
- [x] Switch-over in one step, so recognition never breaks: model service `POST /embed/image` (image tower only) replaces `/classify`; API recognizer: embedding + pgvector query + sigmoid score; regression test against the saved top-3
- [x] Re-run the benchmark; save the before/after memory and latency

**Phase 2: first deploy**

- [x] Limits before the URL is public: `llm_calls` written by every Gemini call (moved up from phase 3: the global cap counts it), per-user daily uploads, the global daily Gemini cap, 429 with `Retry-After`, and the `REGISTRATION_OPEN` / `GEMINI_ENABLED` kill switches
- [x] AWS by hand: Builder ID and root MFA, Paid plan and organization, Seoul in the region SCP, CLI sign-in, Terraform state bucket, domain ([AWS_SETUP.md](AWS_SETUP.md))
- [x] `ci.yml`: Ruff, pytest against `pgvector/pgvector:pg17`, both image builds, gitleaks over the full history; actions pinned to commits, Dependabot for the pins (moved ahead of Terraform: it needs no AWS)
- [x] Terraform: S3 + lifecycle, ECR, EC2 + role, security group, GitHub OIDC role, budget alert; add `terraform fmt -check` and `terraform validate` to `ci.yml`
- [x] `docker-compose.prod.yml`, Nginx (HTTPS, body size, per-IP limits), secrets from SSM Parameter Store; first deploy by hand
- [x] Single-box hardening: memory limits, swap, log rotation, alarms, health check (alarms in `monitoring.tf`; uptime, disk, memory and certificate metrics from `put_metrics.py`)
- [x] `deploy.yml` with the `/health` smoke test
- [x] Test the camera upload from your phone over HTTPS

**Phase 3: Gemini fallback and a growing vocabulary** (the open items come after phase 3b, before any tester is invited)

- [x] Gemini vision fallback with candidates, the three answer types, and unverified words; the per-user daily fallback limit (`USER_DAILY_FALLBACKS`) comes with it
- [x] Lazy sentence loading (`GET /words/{id}/sentence` with an advisory lock) and the `example_en` translation, hidden until tapped
- [ ] Gemini circuit breaker, and falling back to Gemini when the model service is down
- [ ] Admin role and the review queue (approve / edit / merge / reject), then `embed_words`
- [ ] The picker only appears from "This is wrong" and when Gemini can't tell

**Phase 3b: redesign and reasons to come back** (next)

Six screens are mocked up: Today, New card, My cards, Review, Listening round, Welcome. The camera, the picker, the "Unverified" badge, and empty and error states weren't; they got their design in item 2.

- [x] Keep each card's photo: an 800 px thumbnail under `thumbs/` and `photos.thumb_key`, deleted with the card. `app.sync_thumbnails` runs on every deploy: it makes missing copies (photos already in S3, or a moment when S3 failed) and deletes leftovers. **Deploy before Jan 10, 2027, 09:00 KST:** the 30-day rule on originals is already live, and that's when it deletes the first 7 photos
- [x] The new look: compiled Tailwind/DaisyUI theme instead of the in-browser build, self-hosted Korean fonts, bottom menu, Photo button that opens the camera, Welcome screen (email sign-in for now). `GET /today` so far holds only the cards due; the camera, picker, "Unverified" badge, empty and error states are designed too
- [x] The photo on the new card, in the deck grid and on the review card, through presigned URLs that are reused for 10 minutes so the phone can keep the pictures. A tile opens the card's own screen (`GET /cards/{id}`), which has the sentence, the sound and "This is wrong"
- [x] Daily hunt: `hunt` column in `labels_ko.csv` (54 words), `daily_hunt_words`, and the Today screen. Two words found at home and one outside each day, none repeated within a week; a new card says "2 of 3 found"
- [x] Review history (`reviews`) and the streak: every answer is saved with its date, and Today shows the days in a row and the current week
- [ ] Listening round

**Phase 4: ready for testers**

- [ ] Google sign-in and the session cookie
- [ ] `DELETE /me` (account deletion)
- [ ] PWA: manifest, icons, service worker for static files
- [ ] Downscale photos in the browser before upload; test on a real iPhone and Android phone
- [ ] Mobile polish, empty states, error messages, privacy notice
- [ ] Structured logs, Sentry, nightly backup with one restore test

**Phase 5: measure**

- [ ] About 50 eval photos and `eval/labels.csv`
- [ ] `run_eval.py` with the three configurations and the threshold sweep
- [ ] Native-speaker check of sentences and proposed words (optional: LLM judge and agreement rate)
- [ ] `/admin/stats` and the usage report script
- [ ] Stretch: export the image tower to ONNX Runtime (optionally int8) and compare memory, latency and accuracy

**Phase 6: ship**

- [ ] README: pitch, live link, demo GIF, architecture diagram, eval table, design decisions, limitations
- [ ] Invite 10-20 testers and collect feedback
- [ ] After a few weeks, run the usage report and put the real numbers on your CV and LinkedIn

**If you fall behind, cut in this order:** ONNX stretch, LLM judge, the listening round, PWA, `/admin/stats` page (keep the report script), Sentry. Don't cut the deployment, the tests, the limits, the Gemini fallback or the evaluation.

## README, CV bullets and risks

**README outline**

1. One-sentence pitch, live link, demo GIF
2. Architecture diagram and the "why it's built this way" answers above
3. Tech stack
4. Evaluation table and the main trade-off
5. Real-use numbers and the fallback-rate trend
6. Run locally with one `docker compose up`
7. Limitations and what you'd build next

**CV bullets (fill in with measured numbers only)**

- Built and deployed Igeo Cards, a photo-to-Korean-vocabulary web app (FastAPI, PostgreSQL/pgvector, Docker, AWS EC2/S3/ECR via Terraform) used by N testers
- Designed a hybrid recognition pipeline: SigLIP 2 embeddings searched in pgvector, with a Gemini vision fallback; on a 50-image labeled set it reached X% top-3 accuracy at Y% lower cost per card than Gemini-only
- Built a reviewed vocabulary that grows from real use; the share of photos needing the paid fallback fell from A% to B% over N weeks
- Cut model-service memory from 1.7 GB to 0.75 GB and startup from 36 s to 3 s by moving label embeddings into Postgres and loading only the image tower, with a regression test proving identical top-3 results
- Set up CI/CD with GitHub Actions (tests against Postgres, image builds, OIDC deploys to AWS via SSM, post-deploy health check); Google sign-in, rate limits, structured logging, automated tests

**Risks and fallbacks**

| Risk | What to do |
| --- | --- |
| Gemini bill from abuse or a bug | Per-IP and per-user limits, global daily cap, kill switches, AWS and Google billing alerts |
| Gemini model retired or repriced | `GEMINI_MODEL` is configurable; re-run the eval before switching; the fast path works without Gemini |
| Wrong Korean from Gemini | Unverified badge, admin review, native-speaker check |
| Model service too big for the instance | Measure in phase 1; ONNX stretch; a bigger instance for the test period |
| Google sign-in blocked for testers | In the consent screen's "Testing" mode only listed test users can sign in; check Google's current rules and publish it with basic scopes only (openid, email, profile). Email/password keeps working. |
| AWS cost surprise | Budget alert, one small instance, Terraform makes teardown one command |
| Privacy concerns with photos | Retention rules, a visible notice, account deletion, billing-enabled Gemini key, no photos in the repo |
| Scope creep | Follow the cut order; finish a phase before starting the next. Phase 3b is the one exception, and its list is closed: new ideas wait for tester feedback |
