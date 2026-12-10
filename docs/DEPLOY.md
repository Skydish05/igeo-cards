# Deploying Igeo Cards

How the production stack gets onto the server. After the first time, `deploy.yml` (next checklist item) does steps 2 and 5 on every push to `main`; the rest is once per server.

What runs where:
- `infra/docker-compose.prod.yml`: Nginx, the API, the model service, Postgres, and the `embed_words` job, all on the one EC2 instance. Only Nginx publishes ports.
- `infra/nginx/igeo-cards.conf`: HTTPS, the upload size cap and the per-IP limits.
- `infra/server/bootstrap.sh`: swap, Docker log rotation, Certbot, boto3. Once per server.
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
  --parameters "commands=[\"bash /opt/igeo-cards/repo/infra/server/deploy.sh $SHA\"]"
```

The first run takes a few minutes longer: the model service downloads its weights into the `hf_cache` volume.

## 6. Renewals through Nginx (once, after the first deploy)

From now on Nginx holds port 80, so renewals must use the webroot it serves. `reconfigure` switches the method and proves it with a test renewal:

```bash
aws ssm send-command --profile igeo --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["certbot reconfigure --cert-name igeocards.com --webroot --webroot-path /var/www/certbot --non-interactive"]'
```

Ubuntu's `certbot.timer` renews twice a day when the certificate is near expiry, and the deploy hook from `bootstrap.sh` reloads Nginx.

## Rollback

Step 5 with an older SHA. Its images are still in ECR (the last 5 are kept). This only works when migrations are backward compatible (docs/ARCHITECTURE.md, 3.5).
