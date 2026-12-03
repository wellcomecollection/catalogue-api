resource "github_actions_secret" "identifiers_ci" {
  repository      = "catalogue-api"
  secret_name     = "IDENTIFIERS_CI_ROLE_ARN"
  plaintext_value = module.gha_identifiers_ci_role.role_arn
}

resource "github_actions_secret" "items_v3_ci" {
  repository      = "catalogue-api"
  secret_name     = "ITEMS_V3_CI_ROLE_ARN"
  plaintext_value = module.gha_items_v3_ci_role.role_arn
}

# The API keys the deploy's smoke test calls the items v3 route with, which
# terraform/catalogue_api makes. Each is a secret of its own environment, so
# only a job running in that environment can read it. Apply this root again
# when that one replaces a key, or the secret keeps the old value.
locals {
  items_v3_environments = {
    stage = github_repository_environment.items_v3_stage.environment
    prod  = github_repository_environment.items_v3_prod.environment
  }
}

data "aws_secretsmanager_secret_version" "items_v3_ci_key" {
  for_each = local.items_v3_environments

  secret_id = "catalogue_api/items_v3_ci/${each.key}/api_key"
}

resource "github_actions_environment_secret" "items_v3_smoke_test_key" {
  for_each = local.items_v3_environments

  repository      = "catalogue-api"
  environment     = each.value
  secret_name     = "ITEMS_V3_SMOKE_TEST_KEY"
  plaintext_value = data.aws_secretsmanager_secret_version.items_v3_ci_key[each.key].secret_string
}
