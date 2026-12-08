
# Rol de ejecucion de PublicarTiempoReal
resource "aws_iam_role" "publicar_tiempo_real_exec" {
  name = "${local.name_prefix}-publicar-tiempo-real-exec"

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

# Permisos para CloudWatch Logs
resource "aws_iam_role_policy_attachment" "publicar_tiempo_real_logs" {
  role       = aws_iam_role.publicar_tiempo_real_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Solo puede ejecutar la mutacion publicarEstado
resource "aws_iam_role_policy" "publicar_tiempo_real_appsync" {
  name = "${local.name_prefix}-publicar-tiempo-real-appsync"
  role = aws_iam_role.publicar_tiempo_real_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "appsync:GraphQL"
      Resource = "${aws_appsync_graphql_api.servitech_tiempo_real.arn}/types/Mutation/fields/publicarEstado"
    }]
  })
}

# Lambda PublicarTiempoReal
resource "aws_iam_role_policy" "tiempo_real_audiencia" {
  role = aws_iam_role.publicar_tiempo_real_exec.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.consultar_servicio.arn },
      {
        Effect    = "Allow", Action = "dynamodb:UpdateItem"
        Resource  = aws_dynamodb_table.notificaciones_idempotencia.arn
        Condition = { "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["realtime:*"] } }
      },
      {
        Effect   = "Allow"
        Action   = ["cognito-idp:ListUsers", "cognito-idp:AdminGetUser", "cognito-idp:AdminListGroupsForUser"]
        Resource = aws_cognito_user_pool.servitech.arn
      }
    ]
  })
}

resource "aws_lambda_function" "publicar_tiempo_real" {
  function_name = "${local.name_prefix}-publicar-tiempo-real"
  role          = aws_iam_role.publicar_tiempo_real_exec.arn

  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"

  memory_size = 256
  timeout     = 120

  filename         = "${path.module}/../build/publicar_tiempo_real.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/publicar_tiempo_real.zip")

  environment {
    variables = {
      APPSYNC_GRAPHQL_URL         = aws_appsync_graphql_api.servitech_tiempo_real.uris["GRAPHQL"]
      CONSULTAR_SERVICIO_FUNCTION = aws_lambda_function.consultar_servicio.arn
      COGNITO_USER_POOL_ID        = aws_cognito_user_pool.servitech.id
      REALTIME_PROGRESS_TABLE     = aws_dynamodb_table.notificaciones_idempotencia.name
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.publicar_tiempo_real_logs,
    aws_iam_role_policy.publicar_tiempo_real_appsync,
    aws_iam_role_policy.tiempo_real_audiencia
  ]
}

# EventBridge puede invocar esta Lambda
resource "aws_lambda_permission" "eventbridge_publicar_tiempo_real" {
  statement_id  = "AllowEventBridgeTiempoReal"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.publicar_tiempo_real.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.servicio_tiempo_real.arn
}

# Conectar regla de EventBridge con PublicarTiempoReal
resource "aws_cloudwatch_event_target" "servicio_tiempo_real_lambda" {
  rule           = aws_cloudwatch_event_rule.servicio_tiempo_real.name
  event_bus_name = aws_cloudwatch_event_bus.servitech_servicios.name

  target_id = "PublicarTiempoReal"
  arn       = aws_lambda_function.publicar_tiempo_real.arn

  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 10
  }

  dead_letter_config {
    arn = aws_sqs_queue.notificaciones_dlq.arn
  }

  depends_on = [
    aws_lambda_permission.eventbridge_publicar_tiempo_real,
    aws_sqs_queue_policy.errores_eventbridge
  ]
}

# Permitir que Lambda envie ejecuciones fallidas a la DLQ
resource "aws_iam_role_policy" "publicar_tiempo_real_dlq" {
  name = "${local.name_prefix}-tiempo-real-dlq"
  role = aws_iam_role.publicar_tiempo_real_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "sqs:SendMessage"
      Resource = aws_sqs_queue.notificaciones_dlq.arn
    }]
  })
}

# Capturar errores durante la ejecucion asincrona de Lambda
resource "aws_lambda_function_event_invoke_config" "publicar_tiempo_real" {
  function_name = aws_lambda_function.publicar_tiempo_real.function_name

  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600

  destination_config {
    on_failure {
      destination = aws_sqs_queue.notificaciones_dlq.arn
    }
  }

  depends_on = [
    aws_iam_role_policy.publicar_tiempo_real_dlq
  ]
}
