#!/usr/bin/env bash
# Deploys Tally to Google Cloud Run with an hourly sync and a weekly backup in Cloud Scheduler.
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
BACKUP_BUCKET="${PROJECT_ID}-tally-backups"
BUILD_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

echo "Project:      $PROJECT_ID"
echo "App address:  $BASE_URL"
echo "Redirect URI: $BASE_URL/auth/callback"
echo

echo "== Services and accounts"
gc services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com cloudscheduler.googleapis.com compute.googleapis.com \
  storage.googleapis.com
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
drop_typed_ahead() { # a stray Enter from the previous question must not answer the next one
  if [[ -t 0 ]]; then while read -rs -t 0.2 -n 1 _; do :; done; fi
}
clean() { # kind, value; prints the usable part of a pasted value, or nothing
  case "$1" in
    # Neon masks the password with asterisks on screen, so a string with * was not really copied
    database) grep -oE "postgres(ql)?://[^*'\"[:space:]]+@[^*'\"[:space:]]+" <<<"$2" | head -n 1 || true ;;
    ping) grep -oE "https://[^'\"[:space:]]+" <<<"$2" | head -n 1 || true ;;
    token) grep -oE '[0-9A-Za-z]{20,}' <<<"$2" | head -n 1 || true ;;
  esac
}
ask_secret() { # name, kind, question, required|optional
  local stored="" value="" usable=""
  if has_secret "$1"; then
    stored="$(gc secrets versions access latest --secret="$1")"
    usable="$(clean "$2" "$stored")"
    if [[ -n "$usable" ]]; then
      if [[ "$usable" != "$stored" ]]; then
        echo "Removing extra text around the saved value of $1"
        printf '%s' "$usable" | save_secret "$1"
      fi
      return
    fi
    echo "The saved value of $1 is not usable."
  fi
  while true; do
    drop_typed_ahead
    read -rsp "$3: " value || [[ "$4" == optional ]] || { echo "No input." >&2; exit 1; }
    echo
    [[ -z "$value" && "$4" == optional ]] && return
    usable="$(clean "$2" "$value")"
    [[ -n "$usable" ]] && break
    echo "That does not look right. Please paste it again."
  done
  printf '%s' "$usable" | save_secret "$1"
}
has_secret tally-session-secret || openssl rand -base64 48 | tr -d '\n' | save_secret tally-session-secret
# A Fernet key is 32 random bytes in URL-safe base64.
has_secret tally-token-key || openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n' | save_secret tally-token-key
ask_secret tally-database-url database "Neon connection string (hidden while you paste)" required
ask_secret tally-spotify-secret token "Spotify Client Secret (hidden)" required
ask_secret tally-healthcheck-url ping "Healthchecks.io ping URL (hidden, Enter to skip)" optional

secrets="SESSION_SECRET=tally-session-secret:latest,TOKEN_KEY=tally-token-key:latest"
secrets+=",DATABASE_URL=tally-database-url:latest,SPOTIFY_CLIENT_SECRET=tally-spotify-secret:latest"
if has_secret tally-healthcheck-url; then secrets+=",HEALTHCHECK_URL=tally-healthcheck-url:latest"; fi

echo "== Backup storage"
# Private, and the app may only add files: it can neither read, change nor delete a backup.
lifecycle="$(mktemp)"
echo '{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 365}}]}' >"$lifecycle"
gc storage buckets describe "gs://$BACKUP_BUCKET" >/dev/null 2>&1 ||
  gc storage buckets create "gs://$BACKUP_BUCKET" --location="$REGION" \
    --uniform-bucket-level-access --public-access-prevention
gc storage buckets update "gs://$BACKUP_BUCKET" --lifecycle-file="$lifecycle" >/dev/null
rm -f "$lifecycle"
gc storage buckets add-iam-policy-binding "gs://$BACKUP_BUCKET" --member="serviceAccount:$RUN_SA" \
  --role=roles/storage.objectCreator >/dev/null

echo "== Release"
settings="BASE_URL=$BASE_URL,BACKUP_BUCKET=$BACKUP_BUCKET,SCHEDULER_SERVICE_ACCOUNT=$SCHEDULER_SA"
service_json="$(gc run services describe "$SERVICE" --region="$REGION" --format=json 2>/dev/null || true)"
current_client_id="$(python3 -c '
import json, sys
text = sys.stdin.read()
env = json.loads(text)["spec"]["template"]["spec"]["containers"][0].get("env", []) if text.strip() else []
print(next((e.get("value", "") for e in env if e["name"] == "SPOTIFY_CLIENT_ID"), ""))' <<<"$service_json")"
if [[ -z "$(clean token "$current_client_id")" ]]; then
  client_id=""
  while [[ -z "$client_id" ]]; do
    drop_typed_ahead
    read -rp "Spotify Client ID: " client_id || { echo "No input." >&2; exit 1; }
    client_id="$(clean token "$client_id")"
    [[ -n "$client_id" ]] || echo "That does not look right. Please paste it again."
  done
  drop_typed_ahead
  read -rp "Your Spotify user ID (Enter if you do not know it yet): " user_id || user_id=""
  settings+=",SPOTIFY_CLIENT_ID=$client_id,ALLOWED_SPOTIFY_USER_ID=$user_id"
fi

show_logs() { # the last log lines of the app, with anything that could be a secret masked
  echo "== App log"
  sleep 10  # log lines arrive with a short delay
  gc logging read "resource.type=cloud_run_revision AND resource.labels.service_name=$SERVICE" \
    --freshness=10m --limit=40 --format='value(textPayload)' | tac | grep -v '^ *$' |
    sed -E "s#(postgres(ql)?://|npg_)[^[:space:]]*#[hidden]#g; s#(missing \"=\" after|spaces found in).*#\1 [hidden]#" || true
}

# The service is reachable from the internet, and the app itself admits only the owner.
gc run deploy "$SERVICE" --source=. --region="$REGION" --service-account="$RUN_SA" \
  --allow-unauthenticated --min-instances=0 --max-instances=1 --memory=512Mi --cpu-boost \
  --timeout=300 --set-secrets="$secrets" --update-env-vars="$settings" ||
  { show_logs; echo "The release failed. The lines above say why." >&2; exit 1; }

echo "== Scheduled jobs"
schedule() { # name, path, cron, time zone, longest run, retries
  local action=create
  gc scheduler jobs describe "$1" --location="$REGION" >/dev/null 2>&1 && action=update
  gc scheduler jobs "$action" http "$1" --location="$REGION" --schedule="$3" --time-zone="$4" \
    --uri="$BASE_URL$2" --http-method=POST --attempt-deadline="$5" --max-retry-attempts="$6" \
    --oidc-service-account-email="$SCHEDULER_SA" --oidc-token-audience="$BASE_URL" >/dev/null
}
schedule tally-sync /internal/sync "7 * * * *" Etc/UTC 180s 0
schedule tally-backup /internal/backup "20 4 * * 0" Asia/Jerusalem 300s 3
gc scheduler jobs run tally-backup --location="$REGION" >/dev/null
echo "Started a first backup. In a minute, the Status page shows whether it worked."

echo
echo "Done: $BASE_URL"
echo "To allow your Spotify account later:"
echo "  gcloud run services update $SERVICE --project=$PROJECT_ID --region=$REGION --update-env-vars=ALLOWED_SPOTIFY_USER_ID=your-id"
