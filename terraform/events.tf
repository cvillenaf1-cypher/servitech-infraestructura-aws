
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

# Cola principal de notificaciones
resource "aws_sqs_queue" "notificaciones" {
  name                       = "${local.name_prefix}-notificaciones"
  visibility_timeout_seconds = 180
  message_retention_seconds  = 345600
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.notificaciones_dlq.arn
    maxReceiveCount     = 5
  })
}

# Permitir que EventBridge envíe mensajes a SQS
resource "aws_sqs_queue_policy" "notificaciones_eventbridge" {
  queue_url = aws_sqs_queue.notificaciones.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "AllowEventBridge"
      Effect = "Allow"

      Principal = {
        Service = "events.amazonaws.com"
      }

      Action   = "sqs:SendMessage"
      Resource = aws_sqs_queue.notificaciones.arn

      Condition = {
        ArnEquals = {
          "aws:SourceArn" = aws_cloudwatch_event_rule.servicio_notificacion.arn
        }
      }
    }]
  })
}

# Conectar la regla de notificaciones con SQS
resource "aws_cloudwatch_event_target" "notificaciones_sqs" {
  rule           = aws_cloudwatch_event_rule.servicio_notificacion.name
  event_bus_name = aws_cloudwatch_event_bus.servitech_servicios.name
  target_id      = "EnviarNotificacionSQS"
  arn            = aws_sqs_queue.notificaciones.arn

  depends_on = [
    aws_sqs_queue_policy.notificaciones_eventbridge
  ]
}
