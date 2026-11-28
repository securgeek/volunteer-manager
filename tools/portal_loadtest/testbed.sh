#!/usr/bin/env bash
# A throwaway local stack to load-test the volunteer portal on.
#
#   tools/portal_loadtest/testbed.sh up      # build, start, seed (organizer, schedule, key, signup open)
#   tools/portal_loadtest/testbed.sh down    # tear it down: containers, volumes, temp copy
#
# The testbed is a copy of this checkout in a temporary directory, run as its own compose
# project (bsides-load) on ports 18180 (organizer) and 18182 (volunteer), with its own
# generated .env and MAIL_BACKEND=file. It never reads this checkout's .env and never touches
# its volumes, logs/ or ports, or a kept screenshot demo (bsides-demo, 18080/18082).
# The portal's rate limits and response floor are left at their real values.
#
# Needs: podman + podman-compose, rsync, openssl, curl, python3. See README.md beside this.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"

PROJECT="${LOAD_PROJECT:-bsides-load}"
ADMIN_PORT="${LOAD_ADMIN_PORT:-18180}"
PUBLIC_PORT="${LOAD_PUBLIC_PORT:-18182}"
SLOTS="${LOAD_SLOTS_PER_SHIFT:-60}"      # x 8 shifts = 480 places: room for 240 volunteers
STATE="${XDG_CACHE_HOME:-$HOME/.cache}/portal-loadtest"   # work dir and organizer password

compose() { (cd "$WORK" && podman-compose -p "$PROJECT" -f compose.yml "$@"); }

teardown() {
  echo "• tearing down $PROJECT"
  compose down -v >/dev/null 2>&1 || true
  # The containers re-own logs/ to their own uids (:U), so the host user needs the user
  # namespace to delete what they wrote.
  podman unshare rm -rf "$WORK" 2>/dev/null || rm -rf "$WORK"
  rm -f "$STATE/workdir" "$STATE/password"
}

case "${1:-}" in
  up) ;;
  down)
    WORK="$(cat "$STATE/workdir" 2>/dev/null || true)"
    [[ -n "$WORK" && -d "$WORK" ]] || { echo "no testbed found"; exit 0; }
    teardown
    exit 0 ;;
  *) sed -n '2,14p' "$0"; exit 2 ;;
esac

for cmd in podman podman-compose rsync openssl curl python3; do
  command -v "$cmd" >/dev/null || { echo "missing: $cmd" >&2; exit 1; }
done
if podman ps -a --format '{{.Names}}' | grep -q "^${PROJECT}_"; then
  echo "containers for $PROJECT already exist; run '$0 down' first" >&2
  exit 1
fi

# ── 1. a clean copy of the source ─────────────────────────────────────────────
mkdir -p "$STATE"
chmod 700 "$STATE"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/bsides-load.XXXXXX")"
echo "$WORK" > "$STATE/workdir"
trap 'echo "✗ setup failed; the testbed is left up for a look. Remove it with: $0 down" >&2' ERR
echo "• copying source to $WORK"
rsync -a --exclude .git --exclude .env --exclude 'node_modules' --exclude site \
      --exclude plans --exclude logs --exclude '__pycache__' --exclude '.venv' \
      "$REPO/" "$WORK/"
mkdir -p "$WORK/logs" "$WORK/keys"

# ── 2. its own .env, every secret freshly generated ──────────────────────────
cat > "$WORK/.env" <<EOF
POSTGRES_PASSWORD=$(openssl rand -hex 16)
EMAIL_HMAC_KEY=$(openssl rand -hex 32)
SYNC_KEY_ID=load
SYNC_SECRET=$(openssl rand -hex 32)
PORTAL_SYNC_URL=http://portal:5001
PORTAL_SYNC_INTERVAL=5
PORTAL_PUBLIC_URL=http://localhost:$PUBLIC_PORT
ADMIN_PUBLIC_URL=http://localhost:$ADMIN_PORT
FRONTEND_PORT=$ADMIN_PORT
PORTAL_SITE_PORT=$PUBLIC_PORT
MAIL_BACKEND=file
SMTP_FROM=volunteers@example.org
EOF
openssl rand -hex 16 > "$STATE/password"
chmod 600 "$STATE/password"
# A throwaway key the volunteers' addresses are encrypted to; nobody keeps the private half.
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/keys/private.pem" 2>/dev/null
openssl pkey -in "$WORK/keys/private.pem" -pubout -out "$WORK/keys/public.pem"
rm -f "$WORK/keys/private.pem"

# ── 3. build and start (no mailrelay: mail goes to files) ────────────────────
echo "• building and starting $PROJECT (the first build takes a few minutes)"
compose up -d --build postgres backend portal frontend

echo -n "• waiting for the stack"
for _ in $(seq 1 90); do
  if curl -fsS "http://127.0.0.1:$ADMIN_PORT/api/health" >/dev/null 2>&1 &&
     curl -fsS -o /dev/null "http://127.0.0.1:$PUBLIC_PORT/api/portal/branding" 2>/dev/null; then
    echo " up"; break
  fi
  echo -n "."; sleep 2
done
curl -fsS "http://127.0.0.1:$ADMIN_PORT/api/health" >/dev/null || { echo " timed out" >&2; exit 1; }

# ── 4. seed ──────────────────────────────────────────────────────────────────
LOADTEST_ADMIN_PASSWORD="$(cat "$STATE/password")" python3 "$HERE/loadtest.py" seed \
  --admin "http://127.0.0.1:$ADMIN_PORT" --base "http://127.0.0.1:$PUBLIC_PORT" \
  --pubkey "$WORK/keys/public.pem" --slots-per-shift "$SLOTS"

cat <<EOF

The testbed is up:
  organizer site  http://localhost:$ADMIN_PORT/admin   (user: organizer, password in $STATE/password)
  volunteer site  http://localhost:$PUBLIC_PORT/
  portal mail     inside ${PROJECT}_portal_1, /app/logs/portal_mail

Run the test:
  python3 $HERE/loadtest.py run --base http://127.0.0.1:$PUBLIC_PORT \\
      --origin http://localhost:$PUBLIC_PORT --container ${PROJECT}_portal_1 --users 200

Watch the portal meanwhile:  podman stats ${PROJECT}_portal_1
Tear it down:                $0 down
EOF
