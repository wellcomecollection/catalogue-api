# Digest-pinned. terraform-aws-lambda ignores image_uri changes, so this only
# sets the image the Lambda is created with; the deploy workflow moves it after.
# Each Lambda starts on the newest image, prod included, without the review
# that later production deploys need.
data "aws_ecr_image" "items_v3" {
  repository_name = "uk.ac.wellcome/items_v3"
  most_recent     = true
}

module "items_v3_stage" {
  source = "../modules/items_v3"

  environment_name = "stage"
  image_uri        = data.aws_ecr_image.items_v3.image_uri

  environment_variables = {
    CATALOGUE_API_URL = "https://catalogue.api-stage.wellcomecollection.org/catalogue/v2"
    # FOLIO works are only in the catalogue API's folio-testing preview until cutover.
    CATALOGUE_API_ELASTIC_CLUSTER = "folio-testing"
    CONTENT_API_URL               = "https://content.api-stage.wellcomecollection.org/content/v0"
  }
}

module "items_v3_prod" {
  source = "../modules/items_v3"

  environment_name = "prod"
  image_uri        = data.aws_ecr_image.items_v3.image_uri

  environment_variables = {
    CATALOGUE_API_URL = "https://catalogue.api-prod.wellcomecollection.org/catalogue/v2"
    # FOLIO works are only in the catalogue API's folio-testing preview until cutover.
    CATALOGUE_API_ELASTIC_CLUSTER = "folio-testing"
    CONTENT_API_URL               = "https://content.api-prod.wellcomecollection.org/content/v0"
  }

  # Prod only, so testing on stage doesn't alert the shared Slack channel.
  error_alarm_topic_arn = local.lambda_error_alerts_topic_arn
}
