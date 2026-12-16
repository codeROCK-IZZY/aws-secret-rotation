data "aws_caller_identity" "this" {}
data "aws_region" "this" {}

locals {
  account     = data.aws_caller_identity.this.account_id
  alternating = var.strategy == "alternating-users"
}

resource "aws_kms_key" "secret" {
  description         = "${var.name}: database credentials"
  enable_key_rotation = true
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AccountAdmin"
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${local.account}:root" }
      Action    = "kms:*"
      Resource  = "*"
    }]
  })
}

# The secret itself. Its first value (host, port, dbname, username, password, strategy and,
# for alternating users, masterarn) is put in once with the CLI, so no password ever sits in
# Terraform state.
resource "aws_secretsmanager_secret" "app" {
  name       = var.name
  kms_key_id = aws_kms_key.secret.arn
}

# --- the rotation function ------------------------------------------------------------------

data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/.build/rotation.zip"
  excludes    = ["**/__pycache__/**", "**/*.egg-info/**", "rotation/fakesm.py", "rotation/simulate.py", "rotation/cli.py"]
}

resource "aws_security_group" "fn" {
  name        = "${var.name}-rotation"
  description = "Rotation function: may reach only the database and the Secrets Manager endpoint"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "to_db" {
  security_group_id            = aws_security_group.fn.id
  description                  = "PostgreSQL"
  referenced_security_group_id = var.db_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = var.db_port
  to_port                      = var.db_port
}

resource "aws_vpc_security_group_egress_rule" "to_secretsmanager" {
  security_group_id            = aws_security_group.fn.id
  description                  = "Secrets Manager VPC endpoint"
  referenced_security_group_id = var.secretsmanager_endpoint_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_ingress_rule" "db_from_fn" {
  security_group_id            = var.db_security_group_id
  description                  = "Credential rotation"
  referenced_security_group_id = aws_security_group.fn.id
  ip_protocol                  = "tcp"
  from_port                    = var.db_port
  to_port                      = var.db_port
}

resource "aws_cloudwatch_log_group" "fn" {
  name              = "/aws/lambda/${var.name}-rotation"
  retention_in_days = 365
  kms_key_id        = aws_kms_key.secret.arn
}

resource "aws_iam_role" "fn" {
  name = "${var.name}-rotation"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = local.account } }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "vpc" {
  role       = aws_iam_role.fn.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

locals {
  fn_statements = concat(
    [
      {
        Sid      = "RotateThisSecret"
        Effect   = "Allow"
        Action   = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue", "secretsmanager:UpdateSecretVersionStage"]
        Resource = [aws_secretsmanager_secret.app.arn]
      },
      # GetRandomPassword has no resource-level permissions in IAM.
      { Sid = "GeneratePasswords", Effect = "Allow", Action = ["secretsmanager:GetRandomPassword"], Resource = ["*"] },
      { Sid = "SecretKey", Effect = "Allow", Action = ["kms:Decrypt", "kms:GenerateDataKey"], Resource = [aws_kms_key.secret.arn] },
      { Sid = "DeadLetters", Effect = "Allow", Action = ["sqs:SendMessage"], Resource = [aws_sqs_queue.dlq.arn] },
    ],
    local.alternating ? [{ Sid = "ReadMasterLogin", Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = [var.master_secret_arn] }] : [],
  )
}

resource "aws_iam_role_policy" "fn" {
  name   = "rotate"
  role   = aws_iam_role.fn.id
  policy = jsonencode({ Version = "2012-10-17", Statement = local.fn_statements })

  lifecycle {
    precondition {
      condition     = !local.alternating || var.master_secret_arn != ""
      error_message = "alternating-users rotation needs master_secret_arn to create and update the clone login."
    }
  }
}

resource "aws_sqs_queue" "dlq" {
  name                    = "${var.name}-rotation-dlq"
  sqs_managed_sse_enabled = true
}

resource "aws_lambda_function" "rotation" {
  #checkov:skip=CKV_AWS_272:Code signing needs a signing profile and pipeline outside this module.
  #checkov:skip=CKV_AWS_173:The environment holds an endpoint name, not secrets; it is encrypted with the default key.
  function_name                  = "${var.name}-rotation"
  role                           = aws_iam_role.fn.arn
  runtime                        = "python3.13"
  handler                        = "rotation.lambda_handler.handler"
  filename                       = data.archive_file.code.output_path
  source_code_hash               = data.archive_file.code.output_base64sha256
  layers                         = [var.psycopg_layer_arn]
  timeout                        = 30
  memory_size                    = 256
  reserved_concurrent_executions = 2

  vpc_config {
    subnet_ids         = var.subnet_ids
    security_group_ids = [aws_security_group.fn.id]
  }

  tracing_config {
    mode = "Active"
  }

  dead_letter_config {
    target_arn = aws_sqs_queue.dlq.arn
  }

  environment {
    variables = {
      SECRETS_MANAGER_ENDPOINT = var.secretsmanager_endpoint_dns
    }
  }

  depends_on = [aws_cloudwatch_log_group.fn]
}

resource "aws_lambda_permission" "secretsmanager" {
  statement_id  = "AllowSecretsManager"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.rotation.function_name
  principal     = "secretsmanager.amazonaws.com"
  source_arn    = aws_secretsmanager_secret.app.arn
}

resource "aws_secretsmanager_secret_rotation" "app" {
  secret_id           = aws_secretsmanager_secret.app.id
  rotation_lambda_arn = aws_lambda_function.rotation.arn
  rotation_rules {
    automatically_after_days = var.rotation_days
  }
  depends_on = [aws_lambda_permission.secretsmanager]
}

# --- a failed rotation pages someone --------------------------------------------------------
# With single-user rotation a rotation that dies after setSecret is an outage; with alternating
# users it is harmless but still needs finishing before the next one.

resource "aws_cloudwatch_event_rule" "rotation_failed" {
  name        = "${var.name}-rotation-failed"
  description = "Secrets Manager reported a failed rotation of ${var.name}"
  event_pattern = jsonencode({
    source        = ["aws.secretsmanager"]
    "detail-type" = ["AWS Service Event via CloudTrail"]
    detail = {
      eventName           = ["RotationFailed"]
      additionalEventData = { SecretId = [aws_secretsmanager_secret.app.arn] }
    }
  })
}

resource "aws_cloudwatch_event_target" "rotation_failed" {
  rule = aws_cloudwatch_event_rule.rotation_failed.name
  arn  = var.alert_topic_arn
}
