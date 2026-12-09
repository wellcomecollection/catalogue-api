# FOLIO's tenants (platform#6962). A request picks prod, test or dev with
# folioTenant, and the service reads that tenant's settings from SSM the first
# time a container uses it: <tenant>/okapi_url, <tenant>/okapi_tenant and the
# SecureString <tenant>/okapi_credentials, under this prefix. Created by hand,
# not by Terraform: the AWS provider here has no write-only value, so a managed
# SecureString would read the secret back into state. Shared by both
# environments, since either can read any tenant.
locals {
  folio_ssm_prefix = "/catalogue_api/items_v3/folio"
}

data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

data "aws_iam_policy_document" "read_folio_settings" {
  statement {
    actions = ["ssm:GetParameters"]
    resources = [
      "arn:aws:ssm:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:parameter${local.folio_ssm_prefix}/*",
    ]
  }
}

resource "aws_iam_role_policy" "read_folio_settings" {
  role   = module.lambda.lambda_role.name
  policy = data.aws_iam_policy_document.read_folio_settings.json
}
