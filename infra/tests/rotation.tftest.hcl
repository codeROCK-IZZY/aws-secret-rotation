# Mocked provider: no credentials, nothing created.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_region" {
    defaults = { region = "eu-west-1", name = "eu-west-1" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:111122223333:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:eu-west-1:111122223333:secret:orders-db-app-AbCdEf", id = "orders-db-app" }
  }
  mock_resource "aws_sqs_queue" {
    defaults = { arn = "arn:aws:sqs:eu-west-1:111122223333:orders-db-app-rotation-dlq" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/orders-db-app-rotation" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-west-1:111122223333:log-group:/aws/lambda/orders-db-app-rotation" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:eu-west-1:111122223333:function:orders-db-app-rotation" }
  }
}

variables {
  vpc_id                                    = "vpc-0123456789abcdef0"
  subnet_ids                                = ["subnet-aaaa", "subnet-bbbb"]
  db_security_group_id                      = "sg-db"
  secretsmanager_endpoint_security_group_id = "sg-vpce"
  psycopg_layer_arn                         = "arn:aws:lambda:eu-west-1:111122223333:layer:psycopg:1"
  alert_topic_arn                           = "arn:aws:sns:eu-west-1:111122223333:oncall"
  master_secret_arn                         = "arn:aws:secretsmanager:eu-west-1:111122223333:secret:db-master-XyZ123"
}

run "alternating_users_can_read_the_master_login_and_nothing_else" {
  command = apply

  assert {
    condition     = one([for s in jsondecode(aws_iam_role_policy.fn.policy).Statement : s.Resource if s.Sid == "ReadMasterLogin"]) == [var.master_secret_arn]
    error_message = "alternating users need the master login, and only it"
  }
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.fn.policy).Statement :
      s.Sid == "GeneratePasswords" || alltrue([for r in s.Resource : r != "*"])
    ])
    error_message = "only GetRandomPassword (no resource-level support) may use Resource *"
  }
}

run "single_user_gets_no_master_access" {
  command = apply
  variables {
    strategy          = "single-user"
    master_secret_arn = ""
  }

  assert {
    condition     = !strcontains(aws_iam_role_policy.fn.policy, "ReadMasterLogin")
    error_message = "single-user rotation must not read the master login"
  }
}

run "alternating_users_without_master_is_refused" {
  command = plan
  variables {
    master_secret_arn = ""
  }
  expect_failures = [aws_iam_role_policy.fn]
}

run "network_reaches_only_the_database_and_secrets_manager" {
  command = apply

  assert {
    condition     = aws_vpc_security_group_egress_rule.to_db.from_port == 5432 && aws_vpc_security_group_egress_rule.to_db.referenced_security_group_id == var.db_security_group_id
    error_message = "egress to the database only on its port"
  }
  assert {
    condition     = aws_vpc_security_group_egress_rule.to_secretsmanager.from_port == 443 && aws_vpc_security_group_egress_rule.to_secretsmanager.referenced_security_group_id == var.secretsmanager_endpoint_security_group_id
    error_message = "egress to the Secrets Manager endpoint only"
  }
}

run "rotation_is_scheduled_and_failures_page_someone" {
  command = apply

  assert {
    condition     = one(aws_secretsmanager_secret_rotation.app.rotation_rules).automatically_after_days == 30
    error_message = "rotation every 30 days by default"
  }
  assert {
    condition     = aws_lambda_permission.secretsmanager.source_arn == aws_secretsmanager_secret.app.arn
    error_message = "only this secret may invoke the rotation function"
  }
  assert {
    condition     = contains(jsondecode(aws_cloudwatch_event_rule.rotation_failed.event_pattern).detail.eventName, "RotationFailed")
    error_message = "failed rotations must raise an alert"
  }
}
