#!/bin/bash
# EC2 bootstrap (Amazon Linux 2023). Uploaded to s3://<bucket>/deploy/ by infra/deploy.py,
# run by the instance's user data. UNVALIDATED SAMPLE.
#   bootstrap.sh <bucket> <queue-url> <region> <challenge-domain> <table> <generator-function>
set -euo pipefail
BUCKET="$1"; QUEUE_URL="$2"; REGION="$3"; CHALLENGE_DOMAIN="$4"; TABLE="$5"; GENERATOR_FUNCTION="$6"
CADDY_VERSION="2.8.4"

dnf install -y docker tar python3-pip
systemctl enable --now docker
docker network inspect ctf-internal >/dev/null 2>&1 || docker network create --internal ctf-internal

# Caddy as a native binary (pinned). Routes are added at runtime via its admin API (localhost:2019).
curl -fsSL "https://github.com/caddyserver/caddy/releases/download/v${CADDY_VERSION}/caddy_${CADDY_VERSION}_linux_amd64.tar.gz" \
  | tar -xz -C /usr/local/bin caddy

# Code + Python 3.14 via uv.
pip3 install uv
mkdir -p /opt/flagloop /var/lib/flagloop
aws s3 cp "s3://${BUCKET}/deploy/flagloop.tar.gz" /tmp/flagloop.tar.gz
tar -xzf /tmp/flagloop.tar.gz -C /opt/flagloop
cd /opt/flagloop
uv sync --no-dev --frozen
chown 1000:1000 /var/lib/flagloop   # flagsvc writes flags.jsonl here

# Our own images.
docker build -q -f flagloop/flagsvc/Dockerfile -t flagloop/flagsvc .
docker build -q -f flagloop/validator/solver.Dockerfile -t flagloop/solver .
docker build -q -f flagloop/validator/tools.Dockerfile -t flagloop/tools .

# No inline comments below: systemd's EnvironmentFile would keep them in the value.
# FLAGLOOP_TABLE: the worker writes challenge status + flag counts for the portal.
# FLAGLOOP_GENERATOR_FUNCTION: the worker passes failed validations back (max. 2 times).
cat > /etc/flagloop.env <<EOF
AWS_REGION=${REGION}
AWS_DEFAULT_REGION=${REGION}
FLAGLOOP_STORE=s3://${BUCKET}
FLAGLOOP_QUEUE_URL=${QUEUE_URL}
FLAGLOOP_CHALLENGE_DOMAIN=${CHALLENGE_DOMAIN}
FLAGLOOP_TABLE=${TABLE}
FLAGLOOP_GENERATOR_FUNCTION=${GENERATOR_FUNCTION}
EOF

cp infra/ec2/Caddyfile /etc/Caddyfile
cp infra/ec2/caddy.service infra/ec2/flagloop-worker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now caddy flagloop-worker
set -a; . /etc/flagloop.env; set +a
/opt/flagloop/.venv/bin/flagloop up   # flagsvc (secrets from SSM /flagloop/*)
