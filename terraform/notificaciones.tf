
# Registro de eventos procesados por EnviarNotificacion.
# Permite controlar reintentos y duplicados de SQS.

resource "aws_dynamodb_table" "notificaciones_idempotencia" {
  name         = "${local.name_prefix}-notificaciones-idempotencia"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "event_id"

  attribute {
    name = "event_id"
    type = "S"
  }

  # Elimina registros antiguos automáticamente.
  ttl {
    attribute_name = "caduca_en"
    enabled        = true
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Name = "${local.name_prefix}-notificaciones-idempotencia"
  }
}


# Rol de ejecucion de EnviarNotificacion
resource "aws_iam_role" "enviar_notificacion_exec" {
  name = "${local.name_prefix}-enviar-notificacion-exec"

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

# Permisos para escribir logs en CloudWatch
resource "aws_iam_role_policy_attachment" "enviar_notificacion_logs" {
  role       = aws_iam_role.enviar_notificacion_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Permisos especificos para SQS, DynamoDB y SNS
resource "aws_iam_role_policy" "enviar_notificacion_access" {
  name = "${local.name_prefix}-enviar-notificacion-access"
  role = aws_iam_role.enviar_notificacion_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:UpdateItem"
        ]
        Resource  = aws_dynamodb_table.notificaciones_idempotencia.arn
        Condition = { "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["????????-????-????-????-????????????"] } }
      },
      {
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = "*"
      }
    ]
  })
}

# Lambda que procesa notificaciones
resource "aws_lambda_function" "enviar_notificacion" {
  function_name = "${local.name_prefix}-enviar-notificacion"
  role          = aws_iam_role.enviar_notificacion_exec.arn
  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"

  memory_size = 256
  timeout     = 30

  filename         = "${path.module}/../build/enviar_notificacion.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/enviar_notificacion.zip")

  environment {
    variables = {
      NOTIFICACIONES_TABLE = aws_dynamodb_table.notificaciones_idempotencia.name
      SMS_RELEVANT_STATES  = jsonencode(var.sms_relevant_states)
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.enviar_notificacion_logs,
    aws_iam_role_policy.enviar_notificacion_access
  ]
}


resource "aws_iam_role_policy" "notificaciones_dlq" {
  role = aws_iam_role.enviar_notificacion_exec.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sqs:SendMessage", Resource = aws_sqs_queue.notificaciones_dlq.arn }]
  })
}

resource "aws_lambda_function_event_invoke_config" "enviar_notificacion" {
  function_name                = aws_lambda_function.enviar_notificacion.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600
  destination_config {
    on_failure { destination = aws_sqs_queue.notificaciones_dlq.arn }
  }
  depends_on = [aws_iam_role_policy.notificaciones_dlq]
}

# Asociar posteriormente al rol operativo autorizado; no se concede a las Lambda.
resource "aws_iam_policy" "revisar_reenviar_dlq" {
  name = "${local.name_prefix}-revisar-reenviar-dlq"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
        Resource = aws_sqs_queue.notificaciones_dlq.arn
      },
      {
        Effect   = "Allow", Action = "lambda:InvokeFunction"
        Resource = [aws_lambda_function.enviar_notificacion.arn, aws_lambda_function.publicar_tiempo_real.arn]
      },
      {
        Effect    = "Allow", Action = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
        Resource  = aws_dynamodb_table.notificaciones_idempotencia.arn
        Condition = { "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["????????-????-????-????-????????????"] } }
      }
    ]
  })
}
