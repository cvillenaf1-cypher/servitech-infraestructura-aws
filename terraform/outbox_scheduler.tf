resource "aws_scheduler_schedule_group" "outbox" {
  name = "${local.name_prefix}-outbox"
}

# Rol utilizado por EventBridge Scheduler
resource "aws_iam_role" "scheduler_outbox_exec" {
  name = "${local.name_prefix}-scheduler-outbox-exec"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Service = "scheduler.amazonaws.com"
      }
      Action = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnEquals    = { "aws:SourceArn" = aws_scheduler_schedule_group.outbox.arn }
      }
    }]
  })
}

# Scheduler solo puede invocar ActualizarEstado
resource "aws_iam_role_policy" "scheduler_outbox_invoke" {
  name = "${local.name_prefix}-scheduler-outbox-invoke"
  role = aws_iam_role.scheduler_outbox_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.actualizar_estado.arn
    }]
  })
}

# Revisar eventos pendientes cada minuto
resource "aws_scheduler_schedule" "reintentar_outbox" {
  name                = "${local.name_prefix}-reintentar-outbox"
  description         = "Recupera eventos pendientes del outbox PostgreSQL"
  group_name          = aws_scheduler_schedule_group.outbox.name
  schedule_expression = "rate(1 minute)"
  state               = "ENABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.actualizar_estado.arn
    role_arn = aws_iam_role.scheduler_outbox_exec.arn

    input = jsonencode({
      internalOperation = "dispatchOutbox"
    })

    retry_policy {
      maximum_event_age_in_seconds = 3600
      maximum_retry_attempts       = 2
    }
  }

  depends_on = [
    aws_iam_role_policy.scheduler_outbox_invoke
  ]
}

# Retirar el trabajador duplicado solo despues de desplegar el c?digo integrado.
# Sus logs quedan bajo retencion; las filas pendientes permanecen en PostgreSQL.
