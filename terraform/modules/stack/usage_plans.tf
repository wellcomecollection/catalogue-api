resource "aws_api_gateway_usage_plan" "items_api" {
  name = "Items API (${var.environment_name})"

  api_stages {
    api_id = aws_api_gateway_rest_api.catalogue.id
    stage  = aws_api_gateway_stage.default.stage_name
  }
}

resource "aws_api_gateway_api_key" "items_api" {
  name = "Items API (${var.environment_name})"
}

resource "aws_api_gateway_usage_plan_key" "items_api" {
  key_id        = aws_api_gateway_api_key.items_api.id
  key_type      = "API_KEY"
  usage_plan_id = aws_api_gateway_usage_plan.items_api.id
}

module "items_api_key_secret" {
  source = "github.com/wellcomecollection/terraform-aws-secrets.git?ref=v1.2.0"

  providers = {
    aws = aws.experience
  }

  key_value_map = {
    "catalogue_api/items/${var.environment_name}/api_key" = aws_api_gateway_api_key.items_api.value
  }
}

# The deploy's smoke test calls the items v3 route with this. Its own key, so
# it can be revoked without touching the website's.
resource "aws_api_gateway_api_key" "items_v3_ci" {
  count = local.items_v3_count

  name = "Items API v3 CI (${var.environment_name})"
}

resource "aws_api_gateway_usage_plan_key" "items_v3_ci" {
  count = local.items_v3_count

  key_id        = aws_api_gateway_api_key.items_v3_ci[0].id
  key_type      = "API_KEY"
  usage_plan_id = aws_api_gateway_usage_plan.items_api.id
}

# In the catalogue account, where terraform/github reads it to set the
# repository's secret.
module "items_v3_ci_key_secret" {
  count  = local.items_v3_count
  source = "github.com/wellcomecollection/terraform-aws-secrets.git?ref=v1.2.0"

  key_value_map = {
    "catalogue_api/items_v3_ci/${var.environment_name}/api_key" = aws_api_gateway_api_key.items_v3_ci[0].value
  }
}
