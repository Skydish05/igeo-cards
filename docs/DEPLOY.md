# Deploying Igeo Cards

How the production stack gets onto the server.

**Day to day:** every push to `main` deploys itself. CI's last job calls `.github/workflows/deploy.yml` once lint, tests, image builds, the secret scan and the Terraform checks pass. It signs in to AWS through OIDC, builds and pushes both images (step 2), runs `deploy.sh` through SSM (step 5), and fails unless `https://igeocards.com/health` reports the deployed SHA as its `version`. The rest of this page is once per server, or for when the workflow can't run.

What runs where:
- `infra/docker-compose.prod.yml`: Nginx, the API, the model service, Postgres, and the `embed_words` job (`sync_thumbnails` runs from the API image), all on the one EC2 instance. Only Nginx publishes ports.
- `infra/nginx/igeo-cards.conf`: HTTPS, the upload size cap and the per-IP limits.
- `infra/server/bootstrap.sh`: swap, Docker log rotation, Certbot, boto3, and the metrics timer (`put_metrics.py` every 5 minutes, for the alarms). Once per server; safe to run again.
- `infra/server/deploy.sh <sha>`: one deploy (or rollback) of a commit whose images are in ECR.

Commands run from the repo root on your laptop, signed in with `aws login --profile igeo`. Nothing here needs SSH: server commands go through SSM `send-command`, and their output is in the console under Systems Manager → Run Command (or `aws ssm get-command-invocation`).

```bash
INSTANCE=$(terraform -chdir=infra/terraform output -raw instance_id)
REGISTRY=$(aws ssm get-parameter --profile igeo --name /igeo-cards/ECR_REGISTRY --query Parameter.Value --output text)
```

## 1. Secrets (once)

Three SecureStrings under `/igeo-cards/`. `deploy.sh` turns every parameter under that prefix into the env file; Terraform owns the plain ones (`S3_BUCKET`, `ECR_REGISTRY`).

The Gemini key, typed at a hidden prompt so it is neither shown nor saved in shell history:

```bash
read -rsp 'Gemini API key: ' k && echo && aws ssm put-parameter --profile igeo --name /igeo-cards/GEMINI_API_KEY --type SecureString --value="$k" > /dev/null && unset k
```

The JWT secret and the database password are generated straight into Parameter Store and never printed. `--value=` with the equals sign matters: a generated value can start with `-`, which the CLI would otherwise read as an option.

```bash
aws ssm put-parameter --profile igeo --name /igeo-cards/JWT_SECRET --type SecureString --value="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" > /dev/null
aws ssm put-parameter --profile igeo --name /igeo-cards/POSTGRES_PASSWORD --type SecureString --value="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" > /dev/null
```

`put-parameter` without `--overwrite` refuses to replace an existing value, on purpose. **`POSTGRES_PASSWORD` is only read when the database volume is first created**: changing the parameter later also needs `ALTER USER igeo PASSWORD ...` inside Postgres, or the API can no longer connect. Changing `JWT_SECRET` signs everyone out.

## 2. Images (every deploy)

The commit must be pushed to GitHub first: the server checks out the same SHA for its compose file and Nginx config. Tags are immutable in ECR, so a SHA is pushed once.

```bash
SHA=$(git rev-parse HEAD)
aws ecr get-login-password --profile igeo | docker login --username AWS --password-stdin "$REGISTRY"
docker build -t "$REGISTRY/igeo-cards/api:$SHA" .
docker build -f model_service/Dockerfile -t "$REGISTRY/igeo-cards/model:$SHA" .
docker push "$REGISTRY/igeo-cards/api:$SHA"
docker push "$REGISTRY/igeo-cards/model:$SHA"
```

## 3. Server setup (once per server)

Clone the (public) repository and run the bootstrap script:

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["mkdir -p /opt/igeo-cards","[ -d /opt/igeo-cards/repo ] || git clone --quiet https://github.com/Skydish05/igeo-cards.git /opt/igeo-cards/repo","bash /opt/igeo-cards/repo/infra/server/bootstrap.sh"]'
```

## 4. TLS certificate (once per server)

Needs the DNS records (`dns.tf`) to point at the Elastic IP. Issuing a certificate means agreeing to the [Let's Encrypt Subscriber Agreement](https://letsencrypt.org/repository/). The first one uses Certbot's own web server on port 80, because Nginx can't start without a certificate:

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["certbot certonly --standalone --non-interactive --agree-tos --register-unsafely-without-email -d igeocards.com -d www.igeocards.com"]'
```

No email address: Let's Encrypt no longer sends expiry emails, and the uptime check (hardening item) catches a failed renewal.

## 5. Deploy

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters "commands=[\"cd /opt/igeo-cards/repo && git fetch -q origin && git checkout -q --detach $SHA && bash infra/server/deploy.sh $SHA\"]"
```

The checkout comes first so that the `deploy.sh` that runs belongs to the commit being deployed. Otherwise the server's old copy runs: a new step is skipped on its first deploy, and a rollback runs steps the old image doesn't have.

The first run takes a few minutes longer: the model service downloads its weights into the `hf_cache` volume.

## 6. Renewals through Nginx (once, after the first deploy)

From now on Nginx holds port 80, so renewals must use the webroot it serves. `reconfigure` switches the method and proves it with a test renewal:

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["certbot reconfigure --cert-name igeocards.com --webroot --webroot-path /var/www/certbot --non-interactive"]'
```

Ubuntu's `certbot.timer` renews twice a day when the certificate is near expiry, and the deploy hook from `bootstrap.sh` reloads Nginx.

## 7. Alerts (once)

`terraform apply` creates the alarms (`infra/terraform/monitoring.tf`) and an SNS email subscription. AWS sends a confirmation email to `alert_email`: **click the link**, or no alert is ever delivered. Check:

```bash
aws sns list-subscriptions --profile igeo --query 'Subscriptions[].SubscriptionArn'
```

`PendingConfirmation` means the link hasn't been clicked. On a server bootstrapped before the alarms existed, or after a change to `infra/server/igeo-cards-metrics.*` (bootstrap copies the unit files; a deploy only updates the script), run `bootstrap.sh` again (step 3, after the deploy), then check the timer ran:

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["systemctl list-timers igeo-cards-metrics.timer --no-pager","journalctl -u igeo-cards-metrics.service -n 5 --no-pager"]'
```

The site-down, disk, memory and certificate alarms show ALARM until the first metrics arrive (missing data counts as an alarm), then clear within an hour.

## GitHub setup (once)

`deploy.yml` needs one secret and one variable on the repository. The account ID is a secret only so GitHub masks it in this public repository's logs (the role ARN and the registry host contain it); it is not a credential.

```bash
aws sts get-caller-identity --profile igeo --query Account --output text | gh secret set AWS_ACCOUNT_ID --repo Skydish05/igeo-cards
gh variable set DEPLOY_INSTANCE_ID --repo Skydish05/igeo-cards --body "$(terraform -chdir=infra/terraform output -raw instance_id)"
```

## Rollback

Run the Deploy workflow by hand with an older commit on `main`; its images are still in ECR (the last 5 are kept), so it skips the build:

```bash
gh workflow run deploy.yml --repo Skydish05/igeo-cards --ref main -f sha=<full sha>
```

**If a release after that commit added a migration, downgrade the database first.** The API runs `alembic upgrade head` on start, and an older image stops there with `Can't locate revision` when the database is ahead of it. Only the newer image knows how to undo its migration, so run this while it is still deployed. `REVISION` is the newest migration in the commit you're going back to (for `1aebef6`, the last release before thumbnails: `371bf5b5c37c`):

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters "commands=[\"cd /opt/igeo-cards/repo && docker compose -f infra/docker-compose.prod.yml --env-file /opt/igeo-cards/app.env run --rm --no-deps api alembic downgrade $REVISION\"]"
```

Then start the rollback right away: the newer release gives errors until the older one is running, because its column is gone. A downgrade also deletes what was in that column, so read the migration first.

Or step 5 above with that SHA. This only works when migrations are backward compatible (docs/ARCHITECTURE.md, 3.5), and only for commits whose `/health` reports a version (from `feat: deploy.yml` on); the smoke test fails for older ones even if the deploy itself worked.
