resource "aws_cloudwatch_log_group" "registrar_servicio" {
  name              = "/aws/lambda/${aws_lambda_function.registrar_servicio.function_name}"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "consultar_servicio" {
  name              = "/aws/lambda/${aws_lambda_function.consultar_servicio.function_name}"
  retention_in_days = var.log_retention_days
}

moved {
  from = aws_cloudwatch_log_group.lambdas_eventos["outbox"]
  to   = aws_cloudwatch_log_group.outbox_historico
}

resource "aws_cloudwatch_log_group" "outbox_historico" {
  name              = "/aws/lambda/${local.name_prefix}-reintentar-outbox"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "api_access" {
  name              = "/aws/apigateway/${local.name_prefix}"
  retention_in_days = var.log_retention_days
}

# El ajuste es un singleton regional. Desvincular versiones previas sin borrar
# el ajuste ni su rol; adoptar/importar en el único estado propietario al desplegar.
removed {
  from = aws_api_gateway_account.logs
  lifecycle { destroy = false }
}
removed {
  from = aws_iam_role.api_logs
  lifecycle { destroy = false }
}
removed {
  from = aws_iam_role_policy_attachment.api_logs
  lifecycle { destroy = false }
}

locals {
  create_api_logs_role = var.api_gateway_logging.manage_regional_account && var.api_gateway_logging.existing_cloudwatch_role_arn == null
}

resource "aws_iam_role" "regional_api_logs" {
  count = local.create_api_logs_role ? 1 : 0
  name  = "${local.name_prefix}-api-logs"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "apigateway.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}
resource "aws_iam_role_policy_attachment" "regional_api_logs" {
  count      = local.create_api_logs_role ? 1 : 0
  role       = aws_iam_role.regional_api_logs[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
}
resource "aws_api_gateway_account" "regional_logs" {
  count               = var.api_gateway_logging.manage_regional_account ? 1 : 0
  cloudwatch_role_arn = var.api_gateway_logging.existing_cloudwatch_role_arn != null ? var.api_gateway_logging.existing_cloudwatch_role_arn : aws_iam_role.regional_api_logs[0].arn
  depends_on          = [aws_iam_role_policy_attachment.regional_api_logs]
}
resource "aws_api_gateway_method_settings" "metrics" {
  rest_api_id = aws_api_gateway_rest_api.servitech.id
  stage_name  = aws_api_gateway_stage.dev.stage_name
  method_path = "*/*"
  settings {
    metrics_enabled    = true
    logging_level      = "OFF"
    data_trace_enabled = false
  }
}

resource "aws_cloudwatch_metric_alarm" "lambda_throttles" {
  for_each            = local.lambdas_eventos
  alarm_name          = "${local.name_prefix}-${each.key}-throttles"
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { FunctionName = each.value }
  alarm_actions       = var.operational_alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "database" {
  for_each = {
    cpu     = { metric = "CPUUtilization", threshold = 80, comparison = "GreaterThanThreshold" }
    storage = { metric = "FreeStorageSpace", threshold = 2147483648, comparison = "LessThanThreshold" }
    memory  = { metric = "FreeableMemory", threshold = 134217728, comparison = "LessThanThreshold" }
  }
  alarm_name          = "${local.name_prefix}-rds-${each.key}"
  namespace           = "AWS/RDS"
  metric_name         = each.value.metric
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = each.value.threshold
  comparison_operator = each.value.comparison
  treat_missing_data  = "missing"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.postgres.identifier }
  alarm_actions       = var.operational_alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "api" {
  for_each            = toset(["5XXError", "Latency"])
  alarm_name          = "${local.name_prefix}-api-${each.value}"
  namespace           = "AWS/ApiGateway"
  metric_name         = each.value
  statistic           = each.value == "Latency" ? "Average" : "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = each.value == "Latency" ? 10000 : 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { ApiName = aws_api_gateway_rest_api.servitech.name, Stage = aws_api_gateway_stage.dev.stage_name }
  alarm_actions       = var.operational_alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "lambda_destinations" {
  for_each            = { realtime = aws_lambda_function.publicar_tiempo_real.function_name, sms = aws_lambda_function.enviar_notificacion.function_name }
  alarm_name          = "${local.name_prefix}-${each.key}-destination-failures"
  namespace           = "AWS/Lambda"
  metric_name         = "DestinationDeliveryFailures"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { FunctionName = each.value }
  alarm_actions       = var.operational_alarm_actions
}

resource "aws_cloudwatch_log_metric_filter" "outbox_pending" {
  name           = "${local.name_prefix}-outbox-pending"
  log_group_name = aws_cloudwatch_log_group.lambdas_eventos["estado"].name
  pattern        = "{ $.outbox_pending = * }"
  metric_transformation {
    name      = "Pendientes"
    namespace = "ServiTech/Outbox"
    value     = "$.outbox_pending"
  }
}
resource "aws_cloudwatch_metric_alarm" "outbox_pending" {
  alarm_name          = "${local.name_prefix}-outbox-pending"
  namespace           = "ServiTech/Outbox"
  metric_name         = "Pendientes"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = var.operational_alarm_actions
}
