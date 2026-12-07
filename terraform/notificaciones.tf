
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
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:ChangeMessageVisibility",
          "sqs:GetQueueAttributes"
        ]
        Resource = aws_sqs_queue.notificaciones.arn
      },
      {
        Effect = "Allow"
        Action = [
          "dynamodb:PutItem",
          "dynamodb:GetItem",
          "dynamodb:UpdateItem"
        ]
        Resource = aws_dynamodb_table.notificaciones_idempotencia.arn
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
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.enviar_notificacion_logs,
    aws_iam_role_policy.enviar_notificacion_access
  ]
}

# Activar la Lambda cuando SQS reciba mensajes
resource "aws_lambda_event_source_mapping" "enviar_notificacion_sqs" {
  event_source_arn = aws_sqs_queue.notificaciones.arn
  function_name    = aws_lambda_function.enviar_notificacion.arn

  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]

  enabled = true

  depends_on = [
    aws_iam_role_policy.enviar_notificacion_access
  ]
}
