#!/usr/bin/env bash
# One-time setup: lets the main branch of this GitHub repository release Tally by itself.
# GitHub proves its identity to Google with a short-lived token, so no key is stored anywhere.
#
# Usage (in Google Cloud Shell, after deploy/gcp.sh): PROJECT_ID=my-project ./deploy/connect_github.sh
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
[[ -n "$PROJECT_ID" ]] || { echo "Set PROJECT_ID first." >&2; exit 1; }
REPO_ID="${REPO_ID:-1518467683}"  # the numeric ID of the repository; it survives a rename
POOL=github
PROVIDER=github-main
gc() { gcloud --project "$PROJECT_ID" --quiet "$@"; }

PROJECT_NUMBER="$(gc projects describe "$PROJECT_ID" --format='value(projectNumber)')"
DEPLOYER="tally-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
RUN_SA="tally-run@${PROJECT_ID}.iam.gserviceaccount.com"
BUILD_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
GITHUB="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository_id/${REPO_ID}"

retry() { # new accounts and pools take a moment to become visible
  local try
  for try in 1 2 3 4 5; do
    "$@" >/dev/null 2>/tmp/tally-setup-error && return
    sleep $((try * 3))
  done
  cat /tmp/tally-setup-error >&2
  return 1
}

echo "== Services"
gc services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
  cloudresourcemanager.googleapis.com

echo "== Release account"
gc iam service-accounts describe "$DEPLOYER" >/dev/null 2>&1 ||
  gc iam service-accounts create tally-deployer --display-name="Tally releases from GitHub"
for role in roles/run.sourceDeveloper roles/serviceusage.serviceUsageConsumer; do
  retry gc projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$DEPLOYER" \
    --role="$role" --condition=None
done
for account in "$RUN_SA" "$BUILD_SA"; do
  retry gc iam service-accounts add-iam-policy-binding "$account" \
    --member="serviceAccount:$DEPLOYER" --role=roles/iam.serviceAccountUser
done

echo "== GitHub identity"
gc iam workload-identity-pools describe "$POOL" --location=global >/dev/null 2>&1 ||
  gc iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub"
action=create-oidc
gc iam workload-identity-pools providers describe "$PROVIDER" --location=global \
  --workload-identity-pool="$POOL" >/dev/null 2>&1 && action=update-oidc
# Only this repository, and only its main branch, is accepted.
retry gc iam workload-identity-pools providers "$action" "$PROVIDER" --location=global \
  --workload-identity-pool="$POOL" --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id" \
  --attribute-condition="assertion.repository_id == '${REPO_ID}' && assertion.ref == 'refs/heads/main'"
retry gc iam service-accounts add-iam-policy-binding "$DEPLOYER" --member="$GITHUB" \
  --role=roles/iam.workloadIdentityUser

echo
echo "Done: GitHub can now release Tally from the main branch."
