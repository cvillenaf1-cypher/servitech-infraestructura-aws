
# Bus de eventos personalizado de ServiTech
resource "aws_cloudwatch_event_bus" "servitech_servicios" {
  name = "${local.name_prefix}-servicios"

  tags = {
    Name = "${local.name_prefix}-servicios"
  }
}

# Regla para actualizaciones en tiempo real
resource "aws_cloudwatch_event_rule" "servicio_tiempo_real" {
  name           = "${local.name_prefix}-tiempo-real"
  description    = "Detecta cambios de estado para actualizaciones en tiempo real"
  event_bus_name = aws_cloudwatch_event_bus.servitech_servicios.name

  event_pattern = jsonencode({
    source        = ["servitech.servicios"]
    "detail-type" = ["ServicioEstadoActualizado"]
  })
}

# Regla para notificaciones
resource "aws_cloudwatch_event_rule" "servicio_notificacion" {
  name           = "${local.name_prefix}-notificacion"
  description    = "Detecta cambios de estado para notificar al cliente"
  event_bus_name = aws_cloudwatch_event_bus.servitech_servicios.name

  event_pattern = jsonencode({
    source        = ["servitech.servicios"]
    "detail-type" = ["ServicioEstadoActualizado"]
  })
}

# Cola de mensajes fallidos
resource "aws_sqs_queue" "notificaciones_dlq" {
  name                      = "${local.name_prefix}-notificaciones-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

# Las colas anteriores se conservan fuera del estado para revisar/drenar
# mensajes existentes antes de eliminarlas manualmente en la fase de despliegue.
removed {
  from = aws_sqs_queue.notificaciones
  lifecycle { destroy = false }
}
removed {
  from = aws_sqs_queue.tiempo_real_dlq
  lifecycle { destroy = false }
}

resource "aws_sqs_queue_policy" "errores_eventbridge" {
  queue_url = aws_sqs_queue.notificaciones_dlq.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Principal = { Service = "events.amazonaws.com" }
      Action = "sqs:SendMessage", Resource = aws_sqs_queue.notificaciones_dlq.arn
      Condition = {
        ArnEquals    = { "aws:SourceArn" = [aws_cloudwatch_event_rule.servicio_notificacion.arn, aws_cloudwatch_event_rule.servicio_tiempo_real.arn] }
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
      }
    }]
  })
}

resource "aws_cloudwatch_event_target" "notificaciones_lambda" {
  rule           = aws_cloudwatch_event_rule.servicio_notificacion.name
  event_bus_name = aws_cloudwatch_event_bus.servitech_servicios.name
  target_id      = "EnviarNotificacion"
  arn            = aws_lambda_function.enviar_notificacion.arn
  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 10
  }
  dead_letter_config { arn = aws_sqs_queue.notificaciones_dlq.arn }
  depends_on = [aws_lambda_permission.eventbridge_notificacion, aws_sqs_queue_policy.errores_eventbridge]
}

resource "aws_lambda_permission" "eventbridge_notificacion" {
  statement_id  = "AllowEventBridgeNotificacion"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.enviar_notificacion.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.servicio_notificacion.arn
}
