variable "region" {
  type    = string
  default = "eu-west-1"
}

variable "name" {
  type    = string
  default = "orders-db-app"
}

variable "strategy" {
  description = "alternating-users (recommended: no failed logins, survives a half-finished rotation) or single-user."
  type        = string
  default     = "alternating-users"
  validation {
    condition     = contains(["alternating-users", "single-user"], var.strategy)
    error_message = "strategy must be alternating-users or single-user."
  }
}

variable "master_secret_arn" {
  description = "Secret holding the database admin login; needed to create and update the clone login (alternating-users)."
  type        = string
  default     = ""
}

variable "rotation_days" {
  type    = number
  default = 30
  validation {
    condition     = var.rotation_days >= 1 && var.rotation_days <= 365
    error_message = "rotation_days must be between 1 and 365."
  }
}

variable "vpc_id" {
  type = string
}

variable "subnet_ids" {
  description = "Private subnets for the rotation function (it must reach the database and the Secrets Manager endpoint)."
  type        = list(string)
}

variable "db_security_group_id" {
  type = string
}

variable "db_port" {
  type    = number
  default = 5432
}

variable "secretsmanager_endpoint_security_group_id" {
  description = "Security group of the Secrets Manager interface VPC endpoint."
  type        = string
}

variable "secretsmanager_endpoint_dns" {
  description = "DNS name of that endpoint, e.g. https://secretsmanager.eu-west-1.amazonaws.com (private DNS) or the vpce-... name."
  type        = string
  default     = ""
}

variable "psycopg_layer_arn" {
  description = "Lambda layer with psycopg[binary] for Python 3.13 (see the README for how to build it)."
  type        = string
}

variable "alert_topic_arn" {
  description = "SNS topic notified when a rotation fails."
  type        = string
}
