variable "environment_name" {
  type = string
}

variable "image_uri" {
  type        = string
  description = "The image the Lambda is created with. The deploy workflow moves it after that."
}

variable "error_alarm_topic_arn" {
  type        = string
  default     = null
  description = "SNS topic that routes Lambda error alarms to Slack via the monitoring stack. No alarm without it."
}

variable "environment_variables" {
  type    = map(string)
  default = {}
}

variable "folio_settings" {
  type        = bool
  default     = false
}
