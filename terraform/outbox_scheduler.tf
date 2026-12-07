
# ============================================================
# ReintentarOutbox: IAM, Lambda y EventBridge Scheduler
# ============================================================

# Rol exclusivo de la Lambda
resource "aws_iam_role" "reintentar_outbox_exec" {
  name = "${local.name_prefix}-reintentar-outbox-exec"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Service = "lambda.amazonaws.com"
      }
      Action = "sts:AssumeRole"
    }]
  })
}

# Logs y acceso de Lambda a recursos dentro de la VPC
resource "aws_iam_role_policy_attachment" "reintentar_outbox_vpc" {
  role       = aws_iam_role.reintentar_outbox_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

# Conexion IAM a PostgreSQL mediante RDS Proxy
resource "aws_iam_role_policy" "reintentar_outbox_proxy" {
  name = "${local.name_prefix}-reintentar-outbox-proxy"
  role = aws_iam_role.reintentar_outbox_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = "rds-db:connect"
      Resource = replace(
        aws_db_proxy.postgres.arn,
        "/^arn:([^:]+):rds:([^:]+):([^:]+):db-proxy:(prx-[^:]+)$/",
        "arn:$1:rds-db:$2:$3:dbuser:$4/${local.database_app_username}"
      )
    }]
  })
}

# Permiso para publicar solo en nuestro bus EventBridge
resource "aws_iam_role_policy" "reintentar_outbox_eventbridge" {
  name = "${local.name_prefix}-reintentar-outbox-eventbridge"
  role = aws_iam_role.reintentar_outbox_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "events:PutEvents"
      Resource = aws_cloudwatch_event_bus.servitech_servicios.arn
    }]
  })
}

# Lambda que recupera eventos pendientes
resource "aws_lambda_function" "reintentar_outbox" {
  function_name = "${local.name_prefix}-reintentar-outbox"
  role          = aws_iam_role.reintentar_outbox_exec.arn

  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"

  memory_size = 256
  timeout     = 60

  # Evitar ejecuciones simultaneas de este trabajador
  reserved_concurrent_executions = 1

  filename         = "${path.module}/../build/reintentar_outbox.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/reintentar_outbox.zip")

  environment {
    variables = {
      DB_HOST       = aws_db_proxy.postgres.endpoint
      DB_PORT       = tostring(aws_db_instance.postgres.port)
      DB_NAME       = aws_db_instance.postgres.db_name
      DB_USER       = local.database_app_username
      EVENT_BUS_ARN = aws_cloudwatch_event_bus.servitech_servicios.arn
    }
  }

  vpc_config {
    subnet_ids = [
      aws_subnet.private_app_a.id,
      aws_subnet.private_app_b.id
    ]

    security_group_ids = [
      aws_security_group.rds_proxy_client.id,
      aws_security_group.lambda4_publisher.id
    ]
  }

  depends_on = [
    aws_iam_role_policy_attachment.reintentar_outbox_vpc,
    aws_iam_role_policy.reintentar_outbox_proxy,
    aws_iam_role_policy.reintentar_outbox_eventbridge
  ]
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
    }]
  })
}

# Scheduler solo puede invocar ReintentarOutbox
resource "aws_iam_role_policy" "scheduler_outbox_invoke" {
  name = "${local.name_prefix}-scheduler-outbox-invoke"
  role = aws_iam_role.scheduler_outbox_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.reintentar_outbox.arn
    }]
  })
}

# Revisar eventos pendientes cada minuto
resource "aws_scheduler_schedule" "reintentar_outbox" {
  name                = "${local.name_prefix}-reintentar-outbox"
  description         = "Recupera eventos pendientes del outbox PostgreSQL"
  schedule_expression = "rate(1 minute)"
  state               = "ENABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.reintentar_outbox.arn
    role_arn = aws_iam_role.scheduler_outbox_exec.arn

    input = jsonencode({
      origen = "servitech-outbox-scheduler"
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
