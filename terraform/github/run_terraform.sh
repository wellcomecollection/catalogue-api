#!/usr/bin/env bash
# Runs terraform with the GitHub provider's token taken from the gh CLI,
# unless TF_VAR_github_token is already set.
set -euo pipefail

if [ -z "${TF_VAR_github_token:-}" ]; then
  TF_VAR_github_token="$(gh auth token)"
  export TF_VAR_github_token
fi

exec terraform "$@"
