#!/usr/bin/env bash
# One-time server setup, safe to run again. Runs as root through SSM
# (docs/DEPLOY.md). Docker and the compose plugin come from cloud-init (ec2.tf).
set -euo pipefail

# Swap as a safety net, not extra memory: without it, one spike makes the
# kernel kill the biggest process, which may be Postgres.
if ! swapon --show=NAME --noheadings | grep -qx /swapfile; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile
    swapon /swapfile
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
# Low swappiness: only swap under real memory pressure.
echo 'vm.swappiness=10' > /etc/sysctl.d/90-igeo-cards.conf
sysctl -q -p /etc/sysctl.d/90-igeo-cards.conf

# Docker log rotation: container logs otherwise grow until the disk is full.
# Applies to containers created after the restart.
daemon_json='{"log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}}'
if [ "$(cat /etc/docker/daemon.json 2>/dev/null)" != "$daemon_json" ]; then
    echo "$daemon_json" > /etc/docker/daemon.json
    systemctl restart docker
fi

# Certbot for the TLS certificate (its package adds a renewal timer), and
# boto3 for deploy.sh. Both from Ubuntu's repositories.
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q certbot python3-boto3

# Let's Encrypt's renewal challenge is served by Nginx from here.
mkdir -p /var/www/certbot

# After a renewal, Nginx must reload to pick up the new certificate.
hook=/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
mkdir -p "$(dirname "$hook")"
cat > "$hook" <<'EOF'
#!/bin/sh
docker exec igeo-cards-nginx-1 nginx -s reload
EOF
chmod 755 "$hook"

# Disk, memory and certificate metrics for the CloudWatch alarms
# (put_metrics.py says why not the CloudWatch agent).
for unit in igeo-cards-metrics.service igeo-cards-metrics.timer; do
    install -m 644 "/opt/igeo-cards/repo/infra/server/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now igeo-cards-metrics.timer

echo "bootstrap done"
