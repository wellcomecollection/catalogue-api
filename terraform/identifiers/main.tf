locals {
  id_minter_rds = data.terraform_remote_state.infra_critical.outputs["id_minter_rds"]

  # Both environments read the 2026-07-03 registry, the production registry
  # since the Axiell switchover. The pre-switchover registry is being removed
  # (wellcomecollection/platform#6726).
  prod_registry  = local.id_minter_rds["2026-07-03"]
  stage_registry = local.id_minter_rds["2026-07-03"]

  # Read per request with ?idDatabase=folio until the catalogue FOLIO switchover
  # (wellcomecollection/platform#6658). See the identifiers README for removal.
  folio_registry = local.id_minter_rds["2026-10-20"]
  extra_registries = {
    folio = {
      cluster_arn   = local.folio_registry["cluster_arn"]
      read_role_arn = local.folio_registry["identifiers_api_read_role_arn"]
      secret_arn    = local.folio_registry["identifiers_api_read_secret_arn"]
    }
  }

  lambda_error_alerts_topic_arn = data.terraform_remote_state.monitoring.outputs["catalogue_lambda_error_alerts_topic_arn"]
  chatbot_topic_arn             = data.terraform_remote_state.monitoring.outputs["chatbot_topic_arn"]
}

# Digest-pinned. terraform-aws-lambda ignores image_uri changes, so this only
# sets the image each Lambda is created with; the deploy workflow moves it after.
data "aws_ecr_image" "identifiers" {
  repository_name = "uk.ac.wellcome/identifiers"
  most_recent     = true
}

module "identifiers_prod" {
  source = "../modules/identifiers"

  environment_name  = "prod"
  openapi_spec_path = "${path.root}/../../identifiers/spec/openapi.yaml"

  image_uri = data.aws_ecr_image.identifiers.image_uri

  registry_cluster_arn          = local.prod_registry["cluster_arn"]
  registry_read_role_arn        = local.prod_registry["identifiers_api_read_role_arn"]
  registry_secret_arn           = local.prod_registry["identifiers_api_read_secret_arn"]
  extra_registries              = local.extra_registries
  lambda_error_alerts_topic_arn = local.lambda_error_alerts_topic_arn
  chatbot_topic_arn             = local.chatbot_topic_arn

  api_gateway_cloudwatch_role_arn = aws_api_gateway_account.main.cloudwatch_role_arn

  enable_api_alarms = true

  providers = {
    aws.dns      = aws.dns
    aws.identity = aws.identity
    aws.digirati = aws.digirati
  }
}

module "identifiers_stage" {
  source = "../modules/identifiers"

  environment_name  = "stage"
  openapi_spec_path = "${path.root}/../../identifiers/spec/openapi.yaml"

  image_uri = data.aws_ecr_image.identifiers.image_uri

  registry_cluster_arn          = local.stage_registry["cluster_arn"]
  registry_read_role_arn        = local.stage_registry["identifiers_api_read_role_arn"]
  registry_secret_arn           = local.stage_registry["identifiers_api_read_secret_arn"]
  extra_registries              = local.extra_registries
  lambda_error_alerts_topic_arn = local.lambda_error_alerts_topic_arn
  chatbot_topic_arn             = local.chatbot_topic_arn

  api_gateway_cloudwatch_role_arn = aws_api_gateway_account.main.cloudwatch_role_arn

  providers = {
    aws.dns      = aws.dns
    aws.identity = aws.identity
    aws.digirati = aws.digirati
  }
}
