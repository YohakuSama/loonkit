#!/usr/bin/env bash
# Stable delivery uses protected PRs. Only release.yml may create a Release.
set -euo pipefail
main_sha() { gh api "repos/$GITHUB_REPOSITORY/branches/main" --jq .commit.sha; }
check_base() { [[ "$(main_sha)" == "$EXPECTED_SHA" ]] || { echo "::error::main moved; do not merge this candidate"; return 1; }; }
report() { printf '%s\n' "$*" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"; }
check_branch() { [[ "$BRANCH" == "automation/stable-rolling-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" && "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]]; }
: "${GITHUB_REPOSITORY:?}" "${EXPECTED_SHA:?}"
[[ "$EXPECTED_SHA" =~ ^[0-9a-f]{40}$ ]]

case "${1:-}" in
stage)
  head=$(git rev-parse HEAD)
  if [[ "$head" == "$EXPECTED_SHA" ]]; then report "No rolling changes; no PR or Release created."; exit 0; fi
  check_base
  # Don't supersede an open candidate, even if another daily run starts.
  pending=$(gh api --paginate "repos/$GITHUB_REPOSITORY/pulls?state=open&base=main&per_page=100" |
    jq -rs --arg repo "$GITHUB_REPOSITORY" '[.[][] | select(.head.repo.full_name == $repo and (.head.ref | startswith("automation/stable-rolling-"))) | .html_url] | join(" ")')
  if [[ -n "$pending" ]]; then report "Existing rolling PR: $pending. No duplicate created; resolve that PR first."; exit 0; fi
  if [[ "${REQUIRE_APP:-false}" == true && -z "${APP_CLIENT_ID:-}" ]]; then
    report "::error::A new rolling candidate needs the repository-scoped GitHub App (docs/MAINTAINING.md). No branch, PR, or release created."
    exit 1
  fi
  git merge-base --is-ancestor "$EXPECTED_SHA" "$head"
  BRANCH="automation/stable-rolling-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
  # Never update an existing ref. Run/attempt scopes keep retries independent.
  gh auth setup-git
  [[ -z "$(git ls-remote origin "refs/heads/$BRANCH")" ]]
  git push origin "$head:refs/heads/$BRANCH"
  # Staging makes raw URLs for the immutable asset commit available before PR CI.
  for attempt in 1 2 3; do
    if env -u GH_TOKEN python3 scripts/verify_release.py --check --remote; then break; fi
    if [[ "$attempt" == 3 ]]; then git push origin --delete "$BRANCH"; exit 1; fi
    sleep 15
  done
  printf 'branch=%s\nhead=%s\n' "$BRANCH" "$head" >> "$GITHUB_OUTPUT"
  ;;
propose)
  check_branch
  check_base
  [[ "$(git ls-remote origin "refs/heads/$BRANCH" | cut -f1)" == "$HEAD_SHA" ]]
  version=$(python3 -c 'import json; print(json.load(open("build/release_spec.json"))["stable_release_version"])')
  url=$(gh pr create --repo "$GITHUB_REPOSITORY" --base main --head "$BRANCH" \
    --title "rules: roll stable sources ($version)" \
    --body "Generated from $EXPECTED_SHA. Candidate: $HEAD_SHA. Use a merge commit to keep pinned rule assets reachable. The protected production check and post-merge release workflow remain required.") || {
      report "Could not open PR. Check the rolling GitHub App configuration in docs/MAINTAINING.md. Candidate retained: https://github.com/$GITHUB_REPOSITORY/compare/main...$BRANCH"; exit 1;
    }
  pr=${url##*/}
  [[ "$pr" =~ ^[1-9][0-9]*$ ]]
  printf 'pr=%s\n' "$pr" >> "$GITHUB_OUTPUT"
  report "Rolling proposal: $url"
  ;;
merge)
  check_branch
  [[ "$PR" =~ ^[1-9][0-9]*$ ]]
  if [[ -z "${GH_TOKEN:-}" ]]; then
    report "No dedicated rolling PR token. Approve the Actions run if prompted, then merge the PR using a merge commit after production passes. No release has been made by this job."
    exit 0
  fi
  # The repository need not enable GitHub auto-merge. No --admin or bypass.
  # Only act on our still-unmodified PR, not on a prior run's candidate.
  for ((i=0; i<120; i++)); do
    state=$(gh pr view "$PR" --repo "$GITHUB_REPOSITORY" --json state,baseRefName,headRefName,headRefOid,isCrossRepository,mergeStateStatus,reviewDecision,statusCheckRollup)
    [[ "$(jq -r .state <<< "$state")" == MERGED ]] && { report "PR already merged; publication belongs to main CI."; exit 0; }
    jq -e --arg ref "$BRANCH" --arg sha "$HEAD_SHA" '.state == "OPEN" and .baseRefName == "main" and .headRefName == $ref and .headRefOid == $sha and .isCrossRepository == false' <<< "$state" >/dev/null
    check_base
    jq -e '.mergeStateStatus != "DIRTY" and .reviewDecision != "CHANGES_REQUESTED" and ([.statusCheckRollup[]? | select(.workflowName == "LoonKit Production CI" and .name == "production" and .status == "COMPLETED")] | all(.conclusion == "SUCCESS"))' <<< "$state" >/dev/null || { report "Required CI or review blocked the PR. No merge."; exit 1; }
    if jq -e '.mergeStateStatus == "CLEAN" and (.reviewDecision != "REVIEW_REQUIRED") and any(.statusCheckRollup[]?; .workflowName == "LoonKit Production CI" and .name == "production" and .status == "COMPLETED" and .conclusion == "SUCCESS")' <<< "$state" >/dev/null; then
      gh pr merge "$PR" --repo "$GITHUB_REPOSITORY" --merge --match-head-commit "$HEAD_SHA"
      report "Protected PR merged; main production CI now owns release validation."
      exit 0
    fi
    sleep 20
  done
  report "Timed out waiting for CI or required review. Candidate remains open; no merge."
  exit 1
  ;;
*) echo "Usage: $0 stage|propose|merge" >&2; exit 2 ;;
esac
