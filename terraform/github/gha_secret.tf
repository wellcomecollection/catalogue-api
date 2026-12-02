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
# terraform/catalogue_api makes. Apply this root again when that one replaces
# a key, or the secret keeps the old value.
data "aws_secretsmanager_secret_version" "items_v3_ci_key" {
  for_each = toset(["stage", "prod"])

  secret_id = "catalogue_api/items_v3_ci/${each.key}/api_key"
}

resource "github_actions_secret" "items_v3_smoke_test_key" {
  for_each = data.aws_secretsmanager_secret_version.items_v3_ci_key

  repository      = "catalogue-api"
  secret_name     = "ITEMS_V3_SMOKE_TEST_KEY_${upper(each.key)}"
  plaintext_value = each.value.secret_string
}
