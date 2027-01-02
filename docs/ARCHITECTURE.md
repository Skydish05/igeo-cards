# Igeo Cards: System Architecture

Dec 9, 2026 · draft for review · companion to [`PLAN.md`](PLAN.md), which has the checklist

This document explains how Igeo Cards works, why it's built this way, what it costs, how it scales, and what can go wrong. Every number marked **estimate** comes from public price lists or assumptions, not from measurements. Replace each one with measured data (from `llm_calls`, `eval/results/` and AWS Cost Explorer) before it goes into the README or a CV (CLAUDE.md rule 7).

![Igeo Cards system architecture: phone browser, Nginx, FastAPI API, model service, Postgres with pgvector and the embed_words job on one EC2 instance; S3, ECR, SSM and monitoring in AWS; Gemini and Google sign-in at Google; GitHub Actions and Terraform for deploys](architecture.svg)

## 1. Context and goals

| | |
| --- | --- |
| **What** | Photograph an everyday object and get a Korean vocabulary card (word, romanization, example sentence with translation, audio, your photo), reviewed with Leitner boxes |
| **Who** | 10-50 invited testers (classmates, international students), plus recruiters clicking the live link |
| **Goals** | Full feature set, deployed on AWS, safe to leave running, every design choice explainable in an interview |
| **Non-goals now** | High availability, multi-region, payments, a native app |
| **Hard constraints** | Low fixed monthly cost; a Gemini bill that can't run away; no user photos in the repo; the Korean word always comes from a reviewed vocabulary unless clearly marked unverified |

## 2. Components

| Component | Runs as | Responsibility | State it holds |
| --- | --- | --- | --- |
| Nginx | container on EC2 | HTTPS (Let's Encrypt), per-IP rate limits, upload size limit, reverse proxy | None. Certificates live on the host (`/etc/letsencrypt`, mounted read-only): Certbot runs there from Ubuntu's package, with its renewal timer and a hook that reloads Nginx, so no container needs the Docker socket. |
| API | container on EC2 (FastAPI, uvicorn) | Pages (Jinja2 + HTMX), JSON API, auth, limits, recognition orchestration, Gemini calls | None. All state is in Postgres and S3, so it can be scaled out later. |
| Model service | container on EC2 (transformers, SigLIP 2 image tower) | `POST /embed/image`: photo to normalized embedding | Model weights (volume) |
| `embed_words` job | one-off container run (SigLIP 2 text tower) | Embeds verified words that have no embedding for the current model, then exits | None |
| Postgres + pgvector | container on EC2 | Users, words and their embeddings, photos, cards, feedback, `llm_calls` | Everything durable except photos |
| S3 | AWS | Original photos (30 days), thumbnails (lifetime of the card), nightly DB backups (14 days) | Photos, backups |
| Gemini API | Google | Vision fallback and example sentences | None of ours (paid tier) |
| Google OIDC | Google | Sign-in | None of ours |

## 3. Main flows

### 3.1 Photo to card

```mermaid
sequenceDiagram
  participant B as Browser
  participant N as Nginx
  participant A as API
  participant M as Model service
  participant P as Postgres
  participant S as S3
  participant G as Gemini
  B->>B: Downscale to 1024 px JPEG in the browser
  B->>N: POST /cards/from-photo
  N->>N: Per-IP limit, body size cap
  N->>A: forward
  A->>P: Count today's uploads (KST); 429 if over the limit
  A->>A: Validate type, decode, re-encode, make thumbnail
  A->>S: Put original and thumbnail
  A->>M: POST /embed/image
  M-->>A: embedding, logit scale, bias
  A->>P: 10 nearest verified words (pgvector)
  alt top score >= threshold (fast path)
    A->>A: Use the top word
  else low score, fallback allowed
    A->>G: Photo (low media resolution) + 10 candidates
    G-->>A: candidate / new object / can't tell
    A->>P: Match or insert an unverified word
  else can't tell, or fallback not allowed
    A-->>B: "Is it one of these?" picker
  end
  A->>P: Insert photo row and user_card
  A-->>B: Card (word, romanization, badge if unverified)
  B->>A: GET /words/{id}/sentence (HTMX, on load)
  A->>P: Advisory lock on the word; generate the sentence only if missing
  A->>G: Sentence + translation (only on a cache miss)
  A-->>B: Sentence fragment
```

Design points:

- **The browser downscales the photo before upload.** A 4-12 MB phone photo becomes a few hundred KB, so uploads are fast on mobile data. The server still validates and re-encodes everything; the client step is only an optimization.
- **Sentences load lazily.** The card appears as soon as the word is known. The sentence comes in a second request, so the slowest LLM call is never in the photo request. When two users hit the same new word at once, `pg_advisory_xact_lock(1, word_id)` makes sure only one Gemini call happens; the second request waits, re-reads the word and returns the first one's sentence (`app/services/sentences.py`; the first key keeps these locks apart from any later advisory lock on other ids). The cost: the lock lives in a transaction, so one pooled database connection stays busy for the length of the Gemini call. That's fine at tester scale; stage 2 below moves generation to a queue. The same route also covers every "no sentence yet" case: the Gemini cap was reached, Gemini was down, or an admin changed the word. It answers 200 with no sentence ("coming later") in all of them, since the card already exists, and logs every attempt to `llm_calls`.
- **The sentence is stored only if the word is unchanged.** The write is `UPDATE ... WHERE korean = <the Korean it was written for>`, so an admin edit during the call isn't overwritten with a sentence about the old word. The route writes only `example` and `example_en` (rule 1).
- **Which pages ask for a sentence.** A new card and a review card ask once, on load (the review card while the answer is still hidden, so it's usually ready). The deck page only shows what exists: a page of 20 new words would otherwise start 20 Gemini calls at once. The route's own "coming later" reply doesn't ask again, so a down Gemini can't cause a request loop.
- **The scores mean the same thing as before.** The model service returns SigLIP's logit scale and bias, and the API computes `sigmoid(scale * cos + bias)`, so `RECOGNITION_MIN_SCORE` keeps its meaning and the eval's threshold sweep applies directly.
- **Gemini gets a low-resolution image.** Gemini 3 bills an image at about 280 tokens at `low` media resolution and 1120 at the default `high` ([docs](https://ai.google.dev/gemini-api/docs/media-resolution)). Naming an everyday object should not need high resolution; the eval compares both settings to confirm this.
- **Gemini's answer is constrained.** Structured output (a flat JSON schema: Gemini follows it more reliably than a union of three shapes), then Pydantic (`app/services/vision.py`): a candidate answer must be one of the 10 candidates, a new label must be short lowercase English (so text written in the photo can't become a word), `korean` must be Hangul, `romanization` must be Latin letters. At most 2 retries (CLAUDE.md rule 2), and the photo goes with every attempt.
- **A Gemini problem never fails the upload.** Unsure, still invalid after the retries, a timeout or an error: the photo is stored and the user gets the picker. Every attempt is written to `llm_calls` (`purpose = vision`), so both daily limits count it.
- **What the photo row records:** `route` (`fast` / `vlm` / `user`, NULL while the picker waits), SigLIP's top score in `confidence` on every path (the threshold sweep needs it), and in `model_used` the Gemini model only when Gemini named the word.

### 3.2 Growing the vocabulary

1. A Gemini "new object" answer is checked against `labels_ko.csv` first (a seed word Gemini didn't find among the candidates is still the seed word), then looked up in `words` by normalized label in any status. Only if neither has it does it create `words(status = unverified, source = vlm, topik_level = NULL)`. The insert is `ON CONFLICT DO NOTHING` followed by a read, so two users adding the same object at once share one row. A label that was rejected at review gives the picker. An existing row is never changed by a proposal (rule 1), whatever Korean Gemini suggests this time.
2. The card shows an "unverified" badge. Other users who photograph the same object reuse that row through the fallback.
3. The admin queue (`/admin/words`) shows unverified words with their photos. The admin can approve (optionally after editing), merge into an existing word, or reject.
4. After review, `embed_words` embeds the newly verified words. From then on the fast path recognizes them, and the fallback rate for that object drops to zero.

`embedding_model` is stored with each vector as `model_id@revision` (for example `google/siglip2-base-patch16-224@75de2d55…`), and the query only matches rows whose key is the current one. The revision is a pinned Hub commit (`MODEL_REVISION`), so a new upload to the model repository can't silently change the weights under a deploy. Changing the model id or the revision makes the job re-embed everything, and the fast path never compares vectors from two different sets of weights. Between the model service restarting with a new key and `embed_words` finishing during a deploy, no word matches, so photos take the low-confidence path.

### 3.3 Sign-in and sessions

- **Email and password:** Argon2 hashes (as built).
- **Google sign-in:** OIDC through Authlib. Authlib keeps `state` and `nonce` in a signed session cookie, so the app needs Starlette's `SessionMiddleware` with its own secret. A Google account is linked to an existing email/password account only when Google reports `email_verified`.
- **Sessions:** the app's JWT goes in an `HttpOnly`, `Secure`, `SameSite=Lax` cookie with a 60-minute expiry. Page scripts can't read it.
- **CSRF:** `SameSite=Lax` already stops cross-site POSTs from sending the cookie. As a second layer, requests that use cookie auth and change state must carry the `HX-Request` header. HTMX adds it automatically, and another site can't add it without a CORS preflight that we never allow.
- **Trade-off:** a JWT can't be revoked before it expires. The short expiry limits the damage, and a deleted account fails on its next request because the user lookup fails. A `token_version` column can be added if "log out everywhere" is ever needed.

### 3.4 Review

As built: `GET /review/next` picks the earliest due card using the index on `(user_id, next_review_at)`. A correct answer moves the card up one box (intervals 1, 2, 4, 8, 16 days). A wrong answer sends it back to box 1. The card's front shows the user's own photo and asks "이거 뭐예요?", so the prompt is the thing itself and not an English word to translate. The English and Korean words, the level and the Listen button are only in the answer, and the photo's alt text doesn't name the object either. A card without a photo, or whose photo doesn't load, asks with the English word. The photo is the card's 800 px thumbnail, through a presigned link (section 4).

Each answer also writes a `reviews` row in the same transaction as the box change, so the history and the deck can't disagree. A refused answer (409 or 404) writes nothing.

### 3.5 Deploy and rollback

1. A push to `main` runs CI (Ruff, pytest against `pgvector/pgvector:pg17`, image builds, gitleaks, `terraform validate`).
2. `deploy.yml` assumes a GitHub OIDC role, pushes both images tagged with the commit SHA, and sends an SSM command that checks out that commit on the instance (compose file, Nginx config and the deploy script itself) and runs its `infra/server/deploy.sh <sha>`: write the env file from Parameter Store, pull, `docker compose up -d --wait` (the API runs `alembic upgrade head` on start), a check and reload of the Nginx config, `embed_words`, `sync_thumbnails`, `docker image prune`, and a `/health` check through Nginx. The first deploy ran the same script by hand ([DEPLOY.md](DEPLOY.md)).
3. A smoke test calls `https://igeocards.com/health` from GitHub's runner and fails the workflow unless the reported `version` is the deployed SHA. Liveness alone would pass while the old release kept serving.
   The deploy is CI's last job (`needs` every check, pushes to `main` only), not a separate `workflow_run` workflow: `workflow_run` runs with the default branch's context even when the CI run came from a fork's pull request, which would bring untrusted code next to the deploy role. Deploys never cancel each other halfway (one `deploy` concurrency group), and CI only cancels superseded runs on pull requests.
4. **Rollback:** run the Deploy workflow by hand (`workflow_dispatch`) with an older SHA on `main`; its images are still in ECR, so nothing is rebuilt. This only works if migrations are **backward compatible** with the previous release (expand first, contract in a later release). For example, add a nullable column, deploy, backfill, and drop the old column one release later.
   **Going back past a migration takes one more step.** The API runs `alembic upgrade head` on start, and an older image fails there when the database is at a revision it has never heard of. So the database is downgraded first, with the newer image ([DEPLOY.md](DEPLOY.md), Rollback).

### 3.6 Daily hunt, streak and listening round

These give people a reason to open the app again. None of them adds a service or a Gemini call of its own. The daily hunt (`app/services/hunt.py`) and the streak (`app/services/streak.py`) are built; the listening round is planned (phase 3b).

- **Daily hunt.** Three words per KST day, the same for everyone: two usually found at home and one outside, so two can be found on any day without going out. A word rests for 7 days before it can come again. The first request of the day draws them and stores them in `daily_hunt_words`, so a vocabulary change can't swap them halfway through the day, and there's no nightly job. The draw is seeded by the date, so two first requests at once pick the same three words and `ON CONFLICT DO NOTHING` keeps one set.
- **A word is found** when the user has a photo from today with that `word_id`. That's a query on `photos`, so nothing extra is stored. The Today screen shows that photo's original, not the card's copy: the card may have an older photo of the same thing, and today's original can't have expired. A word chosen in the picker counts too: with no leaderboard there is nothing to win by cheating, and refusing a real umbrella that SigLIP missed would only annoy people. Hunt photos count toward the normal upload and fallback limits.
- **The hunt words are picked by hand** (`hunt` in `labels_ko.csv`: 44 at home, 10 outside). The app must never ask anyone to photograph something private: documents, cards, medicine, beds, mirrors (they show a person) or keys (one can be copied from a photo). A test keeps those out. Words the model easily confuses with another one (cup / mug, sneakers / shoes) are left out too. That was judged from the words' embeddings, not from photos, so a word that often fails in real use should lose its mark.
- **Streak.** A day (KST) counts when the user took a photo that got a word, or answered a review (later also a listening question). A day that isn't over yet can't break it; a whole missed day ends it, and there are no "freezes". It's computed from `photos` and `reviews` each time Today opens, not kept in a counter: a counter needs a nightly reset job and can drift from the data. The database groups the rows into days, so even years of answers come back as one row per day. `reviews` points at the word, not the card, so deleting a card doesn't erase past days.
- **Listening round.** The phone reads a word aloud (browser speech, as on the cards) and the user picks one of four of their own photos. It needs at least four cards with photos and a Korean voice on the device; otherwise it isn't offered. Answers are stored as `reviews.kind = listen` but never move the Leitner box: a guess is right one time in four, and recognizing a word is easier than recalling it.

## 4. Data and storage

| Store | What | Retention | Notes |
| --- | --- | --- | --- |
| Postgres `users`, `user_cards`, `feedback` | Accounts and learning state | Until the user deletes the account | `ON DELETE CASCADE` from users |
| Postgres `words` | Shared vocabulary and sentences | Permanent | `embedding vector(768)`, `status`, `source` |
| Postgres `photos` | One row per upload: route (fast / vlm / user), score, latency, S3 keys | Row kept for evaluation; the original image expires | |
| Postgres `reviews` | One row per review answer (listening answers too, once that round is built). History starts on the day this was deployed: earlier answers were only kept as totals | Until the user deletes the account | Source of the streak and "reviews per active user" |
| Postgres `daily_hunt_words` | Three words per day, shared by everyone | Permanent (small) | |
| Postgres `llm_calls` | Every Gemini call: purpose, model, tokens, latency, ok | Permanent (small) | Source of cost metrics and the global cap |
| S3 `photos/{user_id}/` | Original, 1024 px | 30 days (lifecycle rule) | Kept for "this is wrong" reports and the eval |
| S3 `thumbs/{user_id}/` | 800 px thumbnail of a card's photo (`photos.thumb_key`) | While a card uses it | Deleted with the card (and with the account, once that exists). 800 px, not 320: the card and review screens show it at full phone width, and one size for every screen keeps the code simple. The cost is a heavier deck page, so the grid loads photos lazily |
| S3 `backups/` | Nightly `pg_dump` | 14 days (lifecycle rule) | Encrypted at rest (SSE-S3) |

The bucket has Block Public Access on. Nothing is served from S3 directly except through short-lived presigned URLs.

**Thumbnails** (`app/services/thumbnails.py`): only a photo that a card uses gets one, so a photo that made no card is really gone after 30 days. A second photo of the same object gets none either, because the card keeps its first photo. The copy is made after the card is committed, and a failure is logged instead of raised: an S3 hiccup costs the picture for a while, never the card. Deleting works the same way, and `thumb_key` is cleared only once S3 has deleted the file, so the database always knows what is left over. `app.sync_thumbnails` then repairs both cases on the next deploy.

**Photo links** (`PhotoStorage.link`): an `<img>` can't send the login token, so `GET /cards`, `GET /cards/{id}` and `GET /review/next` return a presigned URL for each card's thumbnail, and only for the signed-in user's own cards. Signing is local maths, with no request to S3. A link works for an hour at most, and whoever has it can open that one photo until then. Every signing gives a different URL, which a browser would download again, so the API hands out the same link for 10 minutes and the browser may keep the picture that long. Not longer: a link also dies with the instance role's temporary credentials that signed it, and boto3 may use those until about 10 minutes before they expire. The links are remembered in the API's memory; with a second API instance (section 9) the only loss is some repeated downloads. Links are signed for the bucket's regional address, because the global one redirects for a new bucket and a signature doesn't survive that. When a picture can't be loaded, `app.js` shows what a card without a photo shows.

**Vector search:** with a few thousand words an exact scan is fast enough. Add an HNSW index when `EXPLAIN ANALYZE` shows the scan matters (likely in the tens of thousands of rows). The index makes results approximate, so the eval would need to be re-checked after adding it.

## 5. Limits and abuse protection

Limits come in layers. Each layer protects something different, and each fails safe.

| Layer | Limit (default, configurable) | Protects | When hit |
| --- | --- | --- | --- |
| Nginx, per IP | `/auth/*`: 10 requests/min, burst 5 | Password guessing, signup spam | 429 from Nginx |
| Nginx, per IP | `/cards/from-photo`: 20 requests/min, burst 5 (a double tap or quick retake isn't refused) | CPU on the model service | 429 from Nginx |
| Nginx | `client_max_body_size 6m` | Memory, disk | 413. Nginx's default is 1 MB, which would reject ordinary phone photos. |
| API, sign-up | Invite code (`REGISTRATION_INVITE_CODE`, required in production, compared in constant time) and 20 new accounts per KST day across everyone (`GLOBAL_DAILY_SIGNUPS`) | Strangers and mass sign-ups: the repository is public, so every limit here is known | 403 / 429 with `Retry-After` |
| API, global | 300 uploads per KST day across all users (`GLOBAL_DAILY_UPLOADS`) | Model-service CPU and S3, however many accounts exist | 429 with `Retry-After`, checked after the per-user limit and before the file is read |
| API, per user | 30 uploads per KST day (`USER_DAILY_UPLOADS`; `users.daily_quota` overrides it for one user) | Model-service CPU, S3 | 429 with `Retry-After` set to KST midnight. Checked before the file is read; photos the model couldn't recognize count, picking a word for one doesn't |
| API, per user | 10 Gemini vision requests per KST day (`USER_DAILY_FALLBACKS`), counted from `llm_calls`; a validation retry counts, since it is billed | Gemini cost from one account, so one user can't spend the global cap alone | The fast path still works; low scores go straight to the picker |
| API, global | 500 Gemini calls per KST day (`GEMINI_DAILY_CAP`), counted from `llm_calls`, failed and retried calls included | The total Gemini bill, even with many fake accounts | Low scores go straight to the picker. Cards are still made, without a sentence ("coming later"); the next time the card is shown once Gemini is available, the sentence is written |
| Kill switches | `REGISTRATION_OPEN`, `GEMINI_ENABLED` env flags | Stopping abuse in one redeploy | 403 on signup (existing users still log in) / no Gemini calls at all, cards show "sentence coming later" |
| Gemini key and billing | Key restricted to the Gemini API and to the server's Elastic IP. Billing is prepaid credit with auto-reload off ([GEMINI_SETUP.md](GEMINI_SETUP.md)) | A leaked key; a bug that loops on Gemini | Requests from anywhere else are refused; when the credit runs out Gemini calls fail and nothing more is charged |
| AWS circuit breaker | A Budgets action stops the EC2 instance when actual monthly spend passes $80 (twice the alert budget). Its role may only stop this instance, through SSM's stop automation | A runaway AWS bill | Site down until started by hand; the disk and Postgres data are kept. Billing data lags by hours, so it caps a runaway rather than an exact amount. |
| Billing alerts | AWS Budgets ($40/month for the Igeo Cards account, credits excluded: emails at 50/80/100% of actual and 100% of forecast); a Google Cloud budget alert | The last line | Email. Neither one stops spending on its own, which is why the app-level cap exists. |

Details:

- **Day boundary:** limits reset at midnight Asia/Seoul. The counts are `COUNT(*)` queries on indexed `(user_id, created_at)` columns, so no counter table is needed.
- **Races:** two uploads at the same instant can both pass a limit at "limit minus one". The overshoot is at most the number of concurrent requests from one user. That's accepted rather than holding a row lock through a multi-second Gemini call.
- **Client IP:** the API sits behind Nginx, so uvicorn runs with `--proxy-headers --forwarded-allow-ips=<nginx>` and only trusts `X-Forwarded-For` from Nginx. Otherwise anyone could fake their IP.
- **Worst-case Gemini spend:** the global cap bounds the bill at about 500 calls × $0.0015 = **$0.75 per day (estimate)**, about $23 per month, even under abuse.
- **Registration stays open,** so recruiters can try the app in a few clicks. If abuse shows up, set `REGISTRATION_OPEN=false` and hand out invites.

## 6. Security

| Area | Decision |
| --- | --- |
| Network | Security group allows 80 and 443 only. No SSH port: admin access goes through SSM Session Manager. Postgres and the model service have no published ports. One instance in the account's default VPC, in `ap-northeast-2a`. |
| Server | Ubuntu 24.04 (Docker and the compose plugin come from Ubuntu's own repositories, the SSM agent is preinstalled, and it matches the dev laptop). IMDSv2 only, with a hop limit of 2 so the API container can reach the instance role. Encrypted gp3 disk. Terraform ignores newer images (`ignore_changes = [ami]`) and refuses to destroy the instance (`prevent_destroy`) while Postgres lives on its disk; security patches come from Ubuntu's unattended upgrades. |
| IAM | Instance role: S3 on this bucket, ECR pull, SSM agent. Deploy role (GitHub OIDC, this repo's `main` only): ECR push and `ssm:SendCommand` on this instance. The trust policy matches GitHub's immutable subject (`repo:owner@owner_id/name@repo_id:ref:refs/heads/main`), which this repository uses: numeric IDs are never reused, so a deleted or renamed repository recreated under the same name can't assume the role. No long-lived AWS keys anywhere. |
| Secrets | SSM Parameter Store under `/igeo-cards/`: secrets are SecureStrings created by hand, plain values (bucket, registry) come from Terraform. `deploy.sh` writes all of them into an env file with mode 600, used only for Compose interpolation, so each container gets just the variables it lists (the model service and Postgres never see the JWT secret or the Gemini key). Never in Terraform state, images or the repo. CI runs gitleaks. |
| Uploads | Type checked by decoding, not by file extension. Pillow's decompression-bomb limit stays on. Every image is re-encoded, which also strips EXIF (GPS location). Size is capped at Nginx and in the API. |
| Page content | Styles, scripts and fonts all come from our own server, so no other site sees the visitors and a hacked CDN can't read the login token. Tailwind and daisyUI run once, in a stage of the API image, pinned by version and checksum. `/static/` URLs carry a content hash and are cached for a year. Only static files are compressed: the size of a compressed response can leak a token in it (BREACH). |
| API surface | No `/docs`, `/redoc` or `/openapi.json` in production (`APP_ENV=production`). The code is public anyway; the schema just isn't served. |
| LLM output | Treated as untrusted data: schema-validated, never executed, rendered by Jinja2 with autoescaping. |
| Prompt injection | A photo can contain text like "ignore your instructions". The worst result is an unverified junk word, because Gemini can only pick a candidate or propose a new row; it can never change an existing word. Junk is caught by review. Gemini safety blocks are treated as "can't tell". |
| Privacy | The upload page says what is kept and for how long, that unrecognized photos go to Google (Gemini, paid tier), and that the admin may see photos of unrecognized objects in the review queue. Account deletion removes rows and S3 objects. Read the basics of PIPA before inviting outside users. |
| Gemini terms | Use a key from a Cloud project with billing enabled. Google's terms let it use free-tier prompts to improve its products, but not paid-tier ones ([terms](https://ai.google.dev/gemini-api/terms)). |

## 7. What can go wrong

| What fails | How we notice | What the user sees | Mitigation and recovery |
| --- | --- | --- | --- |
| Gemini slow, down or rate-limited | `llm_calls.ok = false`, Sentry | Picker instead of a fallback answer; "sentence coming later" | Timeouts and short retries (as built). A circuit breaker skips Gemini for 60 s after 5 failures in a row, so users don't wait on timeouts. |
| Gemini returns invalid output | Pydantic errors in logs | Same as above, after at most 2 retries | Schema plus retries |
| Gemini proposes wrong Korean | "This is wrong" reports, review queue | Word marked "unverified" | Admin edits or merges; editing the word clears and regenerates the sentence |
| Offensive or wrong example sentence (shared by everyone) | "This is wrong" with reason `wrong_korean` | Until fixed, everyone with that word sees it | Admin regenerates or edits it; the dashboard shows open reports |
| Gemini model retired or repriced | Google's deprecation notices; errors | Fallback stops working | `GEMINI_MODEL` is configurable and `llm_calls` records the model. Re-run the eval before switching. The fast path keeps working without Gemini. |
| Model service crashes or runs out of memory | Container healthcheck, Sentry | Low-confidence path for everyone (Gemini, if allowed) | `restart: unless-stopped`, a memory limit, and the API falls straight back to Gemini when the model service can't be reached (2 s connect timeout) |
| Model service overloaded | Latency in logs | Slow uploads | Inference runs one request at a time (more threads on 2 vCPUs only thrash). If the wait would exceed 5 s it returns 503, and the API treats that like "service down". |
| **Out of memory on the box** (the classic single-server failure: Linux kills the biggest process, which may be Postgres) | Memory alarm: over 90% for 20 minutes (`put_metrics.py`); `docker stats` | Anything | Memory limit per container, a 2 GB swap file, and the `embed_words` job runs with its own limit. Instance size is chosen with the job running. |
| **Disk full** (images, logs, Postgres) | Disk alarm at 80% (`put_metrics.py`) | Errors on upload or deploy | Docker log rotation (`max-size`), `docker image prune` on every deploy, ECR lifecycle policy, 30 GB gp3 volume |
| Postgres data loss (volume, instance or mistake) | | | Nightly `pg_dump` to S3 plus daily EBS snapshots (Data Lifecycle Manager). **Target RPO: 24 h. Target RTO: about 2 h** (`terraform apply`, restore the dump, `embed_words`). Both are targets until the restore test in phase 4 measures them. |
| EC2 instance or its availability zone fails | Site-down alarm, EC2 status check alarm | Site down | Failed host hardware: EC2's simplified automatic recovery (on by default for t3) moves the instance, keeping its disk and Elastic IP. A lost availability zone is an accepted single point of failure for the test period. Recovery: remove `prevent_destroy` in `ec2.tf`, `terraform apply` builds a new instance, deploy, restore. |
| Bad deploy | Smoke test fails | Possibly a short outage | Roll back to the previous SHA. If the bad release added a migration, downgrade first ([DEPLOY.md](DEPLOY.md), Rollback) |
| TLS certificate not renewed | Certificate alarm at under 14 days left (`put_metrics.py`); the site-down alarm only fires once it has expired | Browser warning | Certbot's timer renews 30 days before expiry. Let's Encrypt no longer emails expiry warnings, so the alarm is the only warning. |
| CPU credits run out (t3 is burstable) | `CPUCreditBalance` alarm | Slow site | Terraform sets `cpu_credits = "standard"`: the instance slows down instead of billing extra the way "unlimited" mode (the default) does. The alarm says when to resize. |
| Secret leak | gitleaks, Google/AWS alerts | | Rotate in SSM Parameter Store and redeploy; the Gemini key only works for the Gemini API |
| Hugging Face Hub down at startup | Model service never becomes healthy | Fast path down | Weights cached in a volume; the model revision is pinned to a commit hash so a redeploy can't pull different weights |
| iPhone HEIC photos | Errors from the upload test | "Unsupported file" | Browsers usually convert to JPEG when a file input asks for images, and the client-side downscale re-encodes to JPEG anyway. Test on a real iPhone; add `pillow-heif` only if needed. |
| A card's photo is missing (upload failed, or the original expired before a thumbnail was made) | Cards with no `thumb_key` | The word without a photo; review asks with the English word | `app.sync_thumbnails` makes missing copies on every deploy while the original exists, and fails the deploy if S3 refuses. Every screen handles a card without a photo |
| Review queue never reviewed | Dashboard shows the queue size | Badges stay | Part of the weekly routine; the dashboard number makes it visible |
| Clock and timezone bugs in limits | Tests | Limits reset at the wrong time | All timestamps are `timestamptz`; the KST day boundary is computed in one function with tests |

**Monitoring at a glance** (`infra/terraform/monitoring.tf`): EC2 status check and CPU credit alarms, and site-down, disk, memory and certificate-expiry alarms fed by `infra/server/put_metrics.py`. A systemd timer runs that script every 5 minutes instead of the CloudWatch agent, which would be a separate download and a resident daemon using memory on the box where memory is scarce. The uptime check requests `https://igeocards.com/health` from the server through its public address (out through the internet gateway, back in through the Elastic IP), so it covers DNS, the security group, Nginx, TLS, the API and the database; it retries for about a minute to ride out a deploy, and the alarm fires after about 5-10 minutes down. It replaced a Route 53 health check, whose metrics exist only in `us-east-1`, where the organization's region policy (`UsEast1Partitional`) blocks CloudWatch alarms and SNS. The trade-off: a failure visible only from outside AWS's network goes unseen. These four alarms treat missing data as an alarm, so a dead box or a stopped reporter doesn't look like a healthy server. Every alarm emails when it fires and when it clears, through one SNS topic. Still to come in phase 4: Sentry (both services) and JSON logs with a request ID that follows a request through the API, model service and Gemini calls.

## 8. Costs

All prices are **estimates** for Seoul (`ap-northeast-2`), on demand, checked on 2026-12-09, mostly from third-party listings. Verify them on the AWS and Google pricing pages before quoting them.

### 8.1 Fixed monthly costs (730 hours)

| Item | Price used | Per month |
| --- | --- | --- |
| EC2 t3.medium (2 vCPU, 4 GiB) | $0.052/h | $37.96 |
| EC2 t3.small (2 vCPU, 2 GiB), if the slimmer model service fits | $0.026/h | $18.98 |
| EC2 t4g.small (ARM, 2 GiB), needs arm64 images | $0.0208/h | $15.18 |
| Public IPv4 (Elastic IP) | $0.005/h | $3.65 |
| EBS gp3, 30 GB | about $0.10/GB-month | about $3.00 |
| EBS snapshots (incremental, 7 kept), ECR (lifecycle keeps the last 5 images), S3 | small | under $2 |
| Route 53 hosted zone | $0.50 | $0.50 |
| Data transfer out | well within AWS's monthly free allowance at this scale | $0 |
| Domain | depends on the TLD | about $1-2 |
| CloudWatch: 5 custom metrics from `put_metrics.py` | $0.30 per metric | $1.50 |
| Sentry (free plan), SSM Parameter Store (standard), CloudWatch alarms (6, within the 10 free) | | $0 |
| **Total with t3.medium** | | **about $49-51** |
| **Total with t3.small** | | **about $30-32** |

The instance is most of the bill, which is why phase 1 measured memory before choosing a size: the model service went from about 1.7 GB to about 750 MB peak (open question 3). New AWS accounts (opened after July 15, 2025) get $100 in credits plus up to $100 more, under a 6-month free plan ([AWS](https://aws.amazon.com/about-aws/whats-new/2025/07/aws-free-tier-credits-month-free-plan/)). This account started on that Free plan and was upgraded to the Paid plan on 2026-12-10, because the Free plan can't register a domain. Its remaining credits carried over and are held by the management account, which pays for the whole organization. **There is no hard spend cap:** activating advanced features (open question 2) removed the project spend limit, so an AWS Budgets alert, created first by Terraform, is the only cost guard.

### 8.2 Per-use costs (Gemini)

Assumed price for `gemini-3.5-flash-lite`: $0.30 per 1M input tokens and $2.50 per 1M output tokens, where output includes thinking tokens (third-party listings; verify on the [official page](https://ai.google.dev/gemini-api/docs/pricing)). Thinking is set to the lowest level for both calls.

| Call | Input (estimate) | Output (estimate) | Cost per call (estimate) |
| --- | --- | --- | --- |
| Vision fallback | 280 image tokens (low resolution) + about 300 prompt tokens | 100-400 | $0.0004-0.0012 |
| Vision fallback at default resolution | 1120 + about 300 | 100-400 | $0.0007-0.0014 |
| Sentence + translation | about 250 | 80-300 | $0.0003-0.0008 |

Per 1,000 photos, assuming a 30% fallback rate and 50 new words: 300 × $0.0012 + 50 × $0.0008 ≈ **$0.40 (estimate)**. Sentences are cached per word, so their cost follows vocabulary growth, not traffic. At tester scale, Gemini costs cents a month; the caps in section 5 exist for abuse, not normal use.

### 8.3 Is the fast path worth it?

This is the honest trade-off to bring up in interviews.

- **Gemini only:** no model service, so probably a t3.small instead of a t3.medium (saves about $19/month), plus about $0.0005-0.0015 per photo.
- **Break-even:** $19 ÷ $0.0005-0.0015 ≈ **13,000-38,000 photos per month (estimate)**. 20 testers taking 5 photos a day is about 3,000 photos a month. **At tester scale, Gemini only would be cheaper.**
- **Why keep the fast path anyway:**
  - **Latency:** about 350 ms per photo on 2 cores (`eval/results/phase1/after_2vcpu.md`) against a network round trip to an LLM.
  - **Privacy:** most photos never leave our infrastructure.
  - **Grounding:** the fast path only returns reviewed words.
  - **Resilience:** it keeps working when Gemini is down, rate-limited, repriced or retired.
  - **Cost at scale:** the per-photo cost of the fast path is close to zero, so above the break-even point the hybrid is cheaper.
- **The evaluation settles it with real numbers:** accuracy, latency and cost for fast only, Gemini only, and the hybrid.

## 9. Scaling path

The first bottleneck is model-service CPU. At about 350 ms per photo with inference run one at a time (`eval/results/phase1/after_2vcpu.md`), one 2-core box handles about 3 photos per second. That's an upper bound derived from the laptop benchmark, not a load test, and EC2 vCPUs will differ. The point is that the testers are far below it.

| Stage | Users | Trigger to move on | Changes |
| --- | --- | --- | --- |
| 0 (now) | 10-50 testers | | One EC2 box, Compose, Postgres in a container |
| 1 | Hundreds per day | CPU above 70% sustained, memory headroom under 20%, or p95 upload latency over 3 s | Bigger instance first (minutes, no code change). Then move the model service to its own instance. Move Postgres to RDS for point-in-time recovery. |
| 2 | Thousands per day | One API box saturated; uptime starts to matter | API on 2+ instances behind an ALB (the API is stateless already). Uploads go straight from the browser to S3 with presigned POST. Per-IP limits move from Nginx to AWS WAF rate rules. PgBouncer. An SQS worker for sentence generation and `embed_words`. CloudFront for thumbnails. HNSW index. |
| 3 | Much larger | Model-service cost dominates | Batched inference, possibly a GPU or a managed embedding endpoint; ONNX/int8 |

**Decisions made now so these steps stay cheap:** the API holds no state; limits and caches live in Postgres, not process memory; configuration comes from the environment; images are tagged by SHA; migrations run as a separate step; the model service sits behind an HTTP interface; S3 keys are prefixed by user.

## 10. Alternatives considered

| Choice | Picked | Rejected, and why |
| --- | --- | --- |
| Vector search | pgvector in the existing Postgres | In-memory numpy in the model service (vocabulary baked into an image, redeploy per word). FAISS (another index to keep in sync). Pinecone or another hosted vector DB (a new service and bill for a few thousand vectors). |
| Compute | EC2 + Docker Compose | ECS Fargate (higher always-on price for 2-4 GB, plus an ALB). Lambda (cold starts loading a 1+ GB model). Kubernetes (operational cost with no benefit at one box). |
| Database hosting | Postgres container + backups | RDS: managed backups and point-in-time recovery, but a fixed monthly cost. It's the stage 1 upgrade. |
| Recognition | SigLIP 2 zero-shot + Gemini fallback | Gemini only (cheaper at tester scale; see 8.3). A self-hosted VLM (needs a GPU). Training a classifier (no labeled data yet; the feedback table is collecting it). |
| Proxy and TLS | Nginx + Certbot | Caddy (automatic HTTPS, but rate limiting needs a third-party plugin). ALB (a fixed hourly charge; TLS through ACM). |
| Background work | Lazy loading + an idempotent one-off job | Celery/Redis or SQS: no work yet that needs a queue. Added at stage 2. |
| Sessions | JWT in an HttpOnly cookie | Server-side sessions (a lookup per request, a sessions table). JWT in `localStorage` (readable by any XSS). |
| Frontend | Jinja2 + HTMX + DaisyUI, and one plain script (`app/static/app.js`) | React (a second codebase; this is a backend portfolio) |
| CSS build | Tailwind's standalone program in a Docker stage | Node and npm (a second toolchain for one file). The compiled CSS in git (goes stale without anyone noticing). |
| Camera | Two file inputs: one with `capture`, one without | A single input: with `capture` it hides the gallery, without it some phones may not offer the camera |
| Streak | Computed from dated rows | A counter on `users` (needs a daily reset job, and can drift from what the user really did) |
| LLM integration | `google-genai` SDK + Pydantic + our own retries | LangChain (a layer to explain away, for two simple calls) |

## 11. Known limitations

- One instance in one availability zone: a few hours of downtime is possible during the test period.
- Point-in-time recovery is 24 hours (nightly dump), not minutes.
- A JWT stays valid until it expires (60 minutes) after logout.
- Unverified words can be wrong until reviewed; the badge says so.
- The fast path only knows reviewed words; everything else depends on Gemini and its limits.
- Romanization from Gemini is reviewed by hand, not computed.
- The daily hunt and the streak use Korean time for everyone, like the limits.

## 12. Open questions

1. Domain name for the live site.
2. ~~Is the AWS account new (credits) or older (legacy free tier)?~~ **Answered 2026-12-10:** new, opened with AWS's new sign-up experience (an AWS Builder ID owns the project; the project account has no root user). Its Free plan was locked to Sydney, the region AWS assigned. A quick manual check from the dev laptop in Korea showed a much longer network round trip to Sydney than to Seoul. That's not a measured app metric; the deployed site gets measured properly in the eval phase. Since the testers are in Korea, we upgraded to the Paid plan and activated advanced features (both one-way). That turned the account into an AWS Organization: a management account (root with MFA, used only for org tasks), the **Igeo Cards** member account where everything is built, and AWS's own accounts. Seoul was then opened by adding `ap-northeast-2` to the `RegionFloor` statement of the org's region SCP. Costs: no hard spend cap (section 8.1), and one more root user to protect.
3. Instance size. The model service now peaks at about 750 MB, down from about 1.7 GB (`eval/results/phase1/`), so a t3.small (2 GiB) is worth trying. The choice waits for a measurement of the whole stack (API, Postgres, Nginx) in phase 2.
4. Who reviews Korean words and sentences: a native speaker who can spot-check regularly.

## Sources (checked 2026-12-09)

- EC2 Seoul prices: [t3.medium](https://aws-pricing.com/t3.medium.html), [t3.small](https://aws-pricing.com/t3.small.html), [t4g.small](https://aws-pricing.com/t4g.small.html), [Seoul region](https://aws-pricing.com/ap-northeast-2.html)
- [AWS public IPv4 charge](https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights)
- [EBS gp3 in Seoul](https://www.blinkops.com/blog/gp2-to-gp3-migration)
- [AWS Free Tier credits for new accounts](https://aws.amazon.com/about-aws/whats-new/2025/07/aws-free-tier-credits-month-free-plan/)
- [Gemini API pricing (official)](https://ai.google.dev/gemini-api/docs/pricing), [Gemini 3.5 Flash-Lite rates (third party)](https://www.aipricing.guru/models/gemini-3-5-flash-lite/)
- [Gemini media resolution and image tokens](https://ai.google.dev/gemini-api/docs/media-resolution)
- [Gemini API terms (paid vs unpaid data use)](https://ai.google.dev/gemini-api/terms)
