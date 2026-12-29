#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

image_uri=$1
public_ip=$2
cloud-init status --wait
source /etc/clinicflow/config
export AWS_REGION DATABASE_HOST DATABASE_PORT

exec 9>/run/clinicflow-deploy.lock
flock --wait 60 9

if ! command -v docker >/dev/null; then
    dnf install -y docker
fi
systemctl enable --now docker

aws ecr get-login-password | docker login --username AWS --password-stdin "${image_uri%%/*}"
docker pull "$image_uri"
docker logout "${image_uri%%/*}"

curl --fail --silent --show-error --retry 3 \
    https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem \
    --output /etc/clinicflow/rds-ca.pem
chmod 0644 /etc/clinicflow/rds-ca.pem

aws secretsmanager get-secret-value --secret-id "$DATABASE_SECRET_ARN" --query SecretString \
    --output text | python3 -c '
import json
import os
import sys
from urllib.parse import quote

secret = json.load(sys.stdin)
user = quote(secret["username"], safe="")
password = quote(secret["password"], safe="")
host = os.environ["DATABASE_HOST"]
port = os.environ["DATABASE_PORT"]
print(f"DATABASE_URL=postgresql://{user}:{password}@{host}:{port}/clinicflow"
      "?sslmode=verify-full&sslrootcert=/run/clinicflow/rds-ca.pem")
' >/etc/clinicflow/database.env.next
mv -f /etc/clinicflow/database.env.next /etc/clinicflow/database.env

docker network inspect clinicflow >/dev/null 2>&1 || docker network create clinicflow

run_api() {
    docker run --detach --name "$1" --network clinicflow --restart "$2" \
        --env-file /etc/clinicflow/database.env \
        --volume /etc/clinicflow/rds-ca.pem:/run/clinicflow/rds-ca.pem:ro "$image_uri"
}

wait_for_api() {
    local container=$1
    for attempt in {1..20}; do
        if docker exec "$container" python -c \
            'from urllib.request import urlopen; urlopen("http://127.0.0.1:8000/health", timeout=3).close()' \
            >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done
    docker logs --tail 30 "$container" >&2
    return 1
}

docker rm --force clinicflow-candidate >/dev/null 2>&1 || true
run_api clinicflow-candidate no
if ! wait_for_api clinicflow-candidate; then
    docker rm --force clinicflow-candidate
    exit 1
fi
docker rm --force clinicflow-candidate

docker rm --force clinicflow-previous >/dev/null 2>&1 || true
if docker container inspect clinicflow-api >/dev/null 2>&1; then
    docker stop clinicflow-api
    docker rename clinicflow-api clinicflow-previous
fi
if ! run_api clinicflow-api unless-stopped || ! wait_for_api clinicflow-api; then
    docker rm --force clinicflow-api >/dev/null 2>&1 || true
    if docker container inspect clinicflow-previous >/dev/null 2>&1; then
        docker rename clinicflow-previous clinicflow-api
        docker start clinicflow-api
    fi
    exit 1
fi

cat >/etc/clinicflow/Caddyfile <<CADDY
{
    default_sni $public_ip
}

https://$public_ip {
    tls {
        issuer acme {
            dir https://acme-v02.api.letsencrypt.org/directory
            profile shortlived
        }
    }
    reverse_proxy clinicflow-api:8000
}
CADDY
chmod 0644 /etc/clinicflow/Caddyfile

if ! docker container inspect clinicflow-proxy >/dev/null 2>&1; then
    docker run --detach --name clinicflow-proxy --network clinicflow --restart unless-stopped \
        --publish 80:80 --publish 443:443 \
        --volume /etc/clinicflow/Caddyfile:/etc/caddy/Caddyfile:ro \
        --volume clinicflow-tls:/data caddy:2.11.9-alpine
else
    docker start clinicflow-proxy >/dev/null
    docker exec clinicflow-proxy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
fi

docker rm clinicflow-previous >/dev/null 2>&1 || true
