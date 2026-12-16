output "secret_arn" {
  value = aws_secretsmanager_secret.app.arn
}

output "rotation_function" {
  value = aws_lambda_function.rotation.function_name
}
