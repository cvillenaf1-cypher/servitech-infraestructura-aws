
# =====================================================
# CLOUDWATCH: MONITOREO DE EVENTOS Y NOTIFICACIONES
# =====================================================

locals {
  lambdas_eventos = {
    notificaciones = aws_lambda_function.enviar_notificacion.function_name
    tiempo_real    = aws_lambda_function.publicar_tiempo_real.function_name
    outbox         = aws_lambda_function.reintentar_outbox.function_name
  }

  colas_fallidas = {
    notificaciones = aws_sqs_queue.notificaciones_dlq.name
    tiempo_real    = aws_sqs_queue.tiempo_real_dlq.name
  }
}

# Logs de las tres Lambda con retencion de 14 dias
resource "aws_cloudwatch_log_group" "lambdas_eventos" {
  for_each = local.lambdas_eventos

  name              = "/aws/lambda/${each.value}"
  retention_in_days = 14
}

# Detectar errores de ejecucion en las Lambda
resource "aws_cloudwatch_metric_alarm" "errores_lambdas" {
  for_each = local.lambdas_eventos

  alarm_name          = "${local.name_prefix}-${each.key}-errores"
  alarm_description   = "Errores de ejecucion en Lambda ${each.key}"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = each.value
  }
}

# Detectar mensajes acumulados en las colas de fallos
resource "aws_cloudwatch_metric_alarm" "mensajes_dlq" {
  for_each = local.colas_fallidas

  alarm_name          = "${local.name_prefix}-${each.key}-dlq"
  alarm_description   = "Hay mensajes pendientes en la DLQ ${each.key}"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    QueueName = each.value
  }
}

# Contar reintentos fallidos del outbox en los logs
resource "aws_cloudwatch_log_metric_filter" "outbox_reintentos" {
  name           = "${local.name_prefix}-outbox-reintentos"
  log_group_name = aws_cloudwatch_log_group.lambdas_eventos["outbox"].name

  pattern = "\"Evento pendiente de reintento\""

  metric_transformation {
    name      = "ReintentosFallidos"
    namespace = "ServiTech/Outbox"
    value     = "1"
  }
}

# Detectar fallos de publicacion recuperables
resource "aws_cloudwatch_metric_alarm" "outbox_reintentos" {
  alarm_name          = "${local.name_prefix}-outbox-reintentos"
  alarm_description   = "La Lambda de outbox no pudo publicar eventos"
  namespace           = "ServiTech/Outbox"
  metric_name         = "ReintentosFallidos"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}
