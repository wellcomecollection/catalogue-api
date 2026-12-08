locals {
  environment = merge(var.environment_variables, local.folio_environment)
}

module "lambda" {
  source = "github.com/wellcomecollection/terraform-aws-lambda?ref=v1.3.0"

  name         = "items-v3-api-${var.environment_name}"
  description  = "Items API v3 (${var.environment_name})"
  package_type = "Image"
  image_uri    = var.image_uri

  # Above the service's five second request deadline (items_v3/README.md).
  timeout     = 10
  memory_size = 512

  environment = length(local.environment) == 0 ? null : {
    variables = local.environment
  }

  # The handler returns its own 500s, so this fires on crashes, timeouts and
  # failures to start.
  error_alarm_topic_arn = var.error_alarm_topic_arn
  alarm_component       = "catalogue-api-items-v3"
  alarm_repository      = "wellcomecollection/catalogue-api"
  # Low while nothing calls the service.
  alarm_severity = "low"
}
