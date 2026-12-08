# FOLIO settings (platform#6962), read only when a stage sets folio_settings.
locals {
  ssm_prefix = "/catalogue_api/items_v3/${var.environment_name}"

  placeholder = "unset"

  # Not secret, but not known to Terraform either. Set by hand after the first
  # apply, then apply again so the Lambda's settings pick them up.
  folio_parameters = var.folio_settings ? toset(["okapi_url", "okapi_tenant"]) : toset([])

  # The service account, a SecureString holding {"username": ..., "password": ...}.
  # Created by hand, not by Terraform: the AWS provider here has no write-only
  # value, so a managed parameter would read the secret back into state.
  okapi_credentials_name = "${local.ssm_prefix}/okapi_credentials"

  folio_environment = var.folio_settings ? {
    OKAPI_URL          = nonsensitive(aws_ssm_parameter.folio["okapi_url"].value)
    OKAPI_TENANT       = nonsensitive(aws_ssm_parameter.folio["okapi_tenant"].value)
    OKAPI_SECRET_PARAM = local.okapi_credentials_name
  } : {}
}

resource "aws_ssm_parameter" "folio" {
  for_each = local.folio_parameters

  name  = "${local.ssm_prefix}/${each.key}"
  type  = "String"
  value = local.placeholder

  lifecycle {
    ignore_changes = [value]
  }
}

data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

data "aws_iam_policy_document" "read_okapi_credentials" {
  count = var.folio_settings ? 1 : 0

  statement {
    actions = ["ssm:GetParameter"]
    resources = [
      "arn:aws:ssm:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:parameter${local.okapi_credentials_name}",
    ]
  }
}

resource "aws_iam_role_policy" "read_okapi_credentials" {
  count = var.folio_settings ? 1 : 0

  role   = module.lambda.lambda_role.name
  policy = data.aws_iam_policy_document.read_okapi_credentials[0].json
}
