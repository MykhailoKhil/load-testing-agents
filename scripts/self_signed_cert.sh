#!/usr/bin/env bash
# A throw-away certificate for trying the TLS proxy (browsers and curl will warn). For real use put a real
# fullchain.pem and privkey.pem in deploy/certs/ (Let's Encrypt, your CA).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p deploy/certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=${1:-localhost}" \
  -addext "subjectAltName=DNS:${1:-localhost},IP:127.0.0.1" \
  -keyout deploy/certs/privkey.pem -out deploy/certs/fullchain.pem 2>/dev/null
chmod 600 deploy/certs/privkey.pem
echo "wrote deploy/certs/fullchain.pem and privkey.pem (valid 30 days, self-signed)"
