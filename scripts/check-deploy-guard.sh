#!/usr/bin/env bash
# O3.5 read-only check: main and develop (the only deploy branches) require PR + the CI "check" run,
# with no force pushes and admins enforced. Reads GitHub settings only; changes nothing.
# Usage: bash scripts/check-deploy-guard.sh [owner/repo]   (default maximusntibrey/eqp4l-backend)
set -euo pipefail
repo="${1:-maximusntibrey/eqp4l-backend}"
bad=0
for b in main develop; do
  out="$(gh api "repos/${repo}/branches/${b}/protection" --jq '[(.required_status_checks.contexts|index("check")!=null), (.required_pull_request_reviews!=null), (.allow_force_pushes.enabled==false), (.enforce_admins.enabled)] | all')" || { echo "FAIL ${b}: no protection readable"; bad=1; continue; }
  if [ "$out" = "true" ]; then echo "PASS ${b}: PR required, check required, no force push, admins enforced"; else echo "FAIL ${b}: protection incomplete"; bad=1; fi
done
echo "Railway side (dashboard, owner): production deploys branch main only; staging deploys develop only; 'Wait for CI' on. Not readable from this repo."
exit $bad
