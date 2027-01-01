#!/usr/bin/env bash
# Deploy one commit on the server. Runs as root through SSM:
#   bash /opt/igeo-cards/repo/infra/server/deploy.sh <commit sha>
# Check that commit out first, as deploy.yml does, so this file is its own version.
# Used by hand for the first deploy (docs/DEPLOY.md) and later by deploy.yml.
# A rollback is the same command with an older SHA.
set -euo pipefail

sha=${1:?usage: deploy.sh <commit sha>}
app_dir=/opt/igeo-cards
repo=$app_dir/repo
env_file=$app_dir/app.env
compose=(docker compose -f "$repo/infra/docker-compose.prod.yml" --env-file "$env_file")

# 1. The compose file and Nginx config of this commit. Images are tagged with
# the same SHA, so code, config and images always match.
git -C "$repo" fetch --quiet origin
git -C "$repo" checkout --quiet --detach "$sha"

# 2. The env file from SSM Parameter Store, every parameter under /igeo-cards/
# (secrets by hand, the rest from Terraform). umask 077: root only, mode 600.
umask 077
python3 "$repo/infra/server/fetch_env.py" "$sha" > "$env_file.tmp"
mv "$env_file.tmp" "$env_file"
registry=$(grep '^ECR_REGISTRY=' "$env_file" | cut -d= -f2-)

# 3. Pull. The ECR login lasts 12 hours and is only used here.
python3 "$repo/infra/server/fetch_env.py" --ecr-password |
    docker login --username AWS --password-stdin "$registry" > /dev/null
"${compose[@]}" pull --quiet

# 4. Start or update the stack. The API migrates the database on start;
# --wait returns once every healthcheck passes (the model's first start
# downloads its weights, hence the long timeout).
"${compose[@]}" up -d --wait --wait-timeout 600 --remove-orphans

# 5. Compose doesn't restart Nginx when only its config file changed. A reload
# drops no connection, and a broken config stops the deploy here while the old
# one keeps running.
"${compose[@]}" exec -T nginx nginx -t -q
"${compose[@]}" exec -T nginx nginx -s reload

# 6. Embed new verified words, now that the migrations have run.
"${compose[@]}" run --rm embed_words

# 7. Copies of card photos that are missing, and ones whose card is gone. A
# second api container with the same settings; it stops the deploy if S3 fails.
"${compose[@]}" run --rm --no-deps api python -m app.sync_thumbnails

# 8. Old images fill the disk; a rollback pulls them again from ECR.
docker image prune -af > /dev/null

# 9. The whole path a browser takes: Nginx, TLS, the API.
curl -fsS --retry 5 --retry-delay 3 --retry-all-errors \
    --resolve igeocards.com:443:127.0.0.1 https://igeocards.com/health
echo
echo "deployed $sha"
