#!/usr/bin/env bash
# Deploys Tally to Google Cloud Run with an hourly Cloud Scheduler job.
# Use it for the first setup and for every later release: steps that are done are skipped.
# Secrets are typed at a hidden prompt and go straight to Secret Manager.
#
# Usage (in Google Cloud Shell): PROJECT_ID=my-project ./deploy/gcp.sh
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICE=tally
REGION="${REGION:-europe-west1}"
PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
[[ -n "$PROJECT_ID" ]] || { echo "Set PROJECT_ID first." >&2; exit 1; }
gc() { gcloud --project "$PROJECT_ID" --quiet "$@"; }

PROJECT_NUMBER="$(gc projects describe "$PROJECT_ID" --format='value(projectNumber)')"
BASE_URL="https://${SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app"
RUN_SA="${SERVICE}-run@${PROJECT_ID}.iam.gserviceaccount.com"
SCHEDULER_SA="${SERVICE}-scheduler@${PROJECT_ID}.iam.gserviceaccount.com"
BUILD_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

echo "Project:      $PROJECT_ID"
echo "App address:  $BASE_URL"
echo "Redirect URI: $BASE_URL/auth/callback"
echo

echo "== Services and accounts"
gc services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com cloudscheduler.googleapis.com compute.googleapis.com
for name in run scheduler; do
  email="${SERVICE}-${name}@${PROJECT_ID}.iam.gserviceaccount.com"
  gc iam service-accounts describe "$email" >/dev/null 2>&1 ||
    gc iam service-accounts create "${SERVICE}-${name}" --display-name="Tally ${name}"
done
gc projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$BUILD_SA" \
  --role=roles/run.builder --condition=None >/dev/null

echo "== Secrets"
has_secret() { gc secrets versions describe latest --secret="$1" >/dev/null 2>&1; }
save_secret() { # name; the value comes from stdin
  gc secrets describe "$1" >/dev/null 2>&1 || gc secrets create "$1" --replication-policy=automatic
  gc secrets versions add "$1" --data-file=- >/dev/null
  gc secrets add-iam-policy-binding "$1" --member="serviceAccount:$RUN_SA" \
    --role=roles/secretmanager.secretAccessor >/dev/null
  echo "Saved $1"
}
ask_secret() { # name, question, required|optional
  has_secret "$1" && return
  local value=""
  while true; do
    read -rsp "$2: " value || [[ "$3" == optional ]] || { echo "No input." >&2; exit 1; }
    echo
    [[ -n "$value" || "$3" == optional ]] && break
    echo "This value is required."
  done
  [[ -z "$value" ]] || printf '%s' "$value" | save_secret "$1"
}
has_secret tally-session-secret || openssl rand -base64 48 | tr -d '\n' | save_secret tally-session-secret
# A Fernet key is 32 random bytes in URL-safe base64.
has_secret tally-token-key || openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n' | save_secret tally-token-key
ask_secret tally-database-url "Neon connection string (hidden while you paste)" required
ask_secret tally-spotify-secret "Spotify Client Secret (hidden)" required
ask_secret tally-healthcheck-url "Healthchecks.io ping URL (hidden, Enter to skip)" optional

secrets="SESSION_SECRET=tally-session-secret:latest,TOKEN_KEY=tally-token-key:latest"
secrets+=",DATABASE_URL=tally-database-url:latest,SPOTIFY_CLIENT_SECRET=tally-spotify-secret:latest"
if has_secret tally-healthcheck-url; then secrets+=",HEALTHCHECK_URL=tally-healthcheck-url:latest"; fi

echo "== Release"
settings=()
if ! gc run services describe "$SERVICE" --region="$REGION" >/dev/null 2>&1; then
  read -rp "Spotify Client ID: " client_id
  read -rp "Your Spotify user ID (Enter if you do not know it yet): " user_id
  settings=(--set-env-vars="BASE_URL=$BASE_URL,SCHEDULER_SERVICE_ACCOUNT=$SCHEDULER_SA,SPOTIFY_CLIENT_ID=$client_id,ALLOWED_SPOTIFY_USER_ID=$user_id")
fi
# The service is reachable from the internet, and the app itself admits only the owner.
gc run deploy "$SERVICE" --source=. --region="$REGION" --service-account="$RUN_SA" \
  --allow-unauthenticated --min-instances=0 --max-instances=1 --memory=512Mi --cpu-boost \
  --timeout=300 --set-secrets="$secrets" ${settings[@]+"${settings[@]}"}

echo "== Hourly job"
action=create
gc scheduler jobs describe tally-sync --location="$REGION" >/dev/null 2>&1 && action=update
gc scheduler jobs "$action" http tally-sync --location="$REGION" --schedule="7 * * * *" \
  --time-zone=Etc/UTC --uri="$BASE_URL/internal/sync" --http-method=POST --attempt-deadline=180s \
  --oidc-service-account-email="$SCHEDULER_SA" --oidc-token-audience="$BASE_URL" >/dev/null

echo
echo "Done: $BASE_URL"
echo "To allow your Spotify account later:"
echo "  gcloud run services update $SERVICE --project=$PROJECT_ID --region=$REGION --update-env-vars=ALLOWED_SPOTIFY_USER_ID=your-id"
