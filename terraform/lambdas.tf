resource "aws_iam_role" "lambda_exec" {
  name = "${local.name_prefix}-lambda-exec"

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

resource "aws_iam_role_policy_attachment" "lambda_vpc_access" {
  role       = aws_iam_role.lambda_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}


resource "aws_iam_role_policy" "lambda_proxy_connect" {
  name = "${local.name_prefix}-lambda-proxy-connect"
  role = aws_iam_role.lambda_exec.id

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

resource "aws_lambda_function" "registrar_servicio" {
  function_name = "${local.name_prefix}-registrar-servicio"
  role          = aws_iam_role.lambda_exec.arn
  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"
  memory_size   = 256
  timeout       = 15

  filename         = "${path.module}/../build/registrar_servicio.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/registrar_servicio.zip")

  environment {
    variables = {
      DB_HOST = aws_db_proxy.postgres.endpoint
      DB_PORT = tostring(aws_db_instance.postgres.port)
      DB_NAME = aws_db_instance.postgres.db_name
      DB_USER = local.database_app_username
    }
  }

  vpc_config {
    subnet_ids = [
      aws_subnet.private_app_a.id,
      aws_subnet.private_app_b.id
    ]

    security_group_ids = [aws_security_group.rds_proxy_client.id]
  }

  depends_on = [
    aws_iam_role_policy_attachment.lambda_vpc_access,
    aws_iam_role_policy.lambda_proxy_connect
  ]
}

resource "aws_lambda_function" "consultar_servicio" {
  function_name = "${local.name_prefix}-consultar-servicio"
  role          = aws_iam_role.lambda_exec.arn
  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"
  memory_size   = 256
  timeout       = 15

  filename         = "${path.module}/../build/consultar_servicio.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/consultar_servicio.zip")

  environment {
    variables = {
      DB_HOST = aws_db_proxy.postgres.endpoint
      DB_PORT = tostring(aws_db_instance.postgres.port)
      DB_NAME = aws_db_instance.postgres.db_name
      DB_USER = local.database_app_username
    }
  }

  vpc_config {
    subnet_ids = [
      aws_subnet.private_app_a.id,
      aws_subnet.private_app_b.id
    ]

    security_group_ids = [aws_security_group.rds_proxy_client.id]
  }

  depends_on = [
    aws_iam_role_policy_attachment.lambda_vpc_access,
    aws_iam_role_policy.lambda_proxy_connect
  ]
}


resource "aws_lambda_function" "actualizar_diagnostico" {
  function_name = "${local.name_prefix}-actualizar-diagnostico"
  role          = aws_iam_role.lambda_exec.arn
  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"
  memory_size   = 256
  timeout       = 15

  filename         = "${path.module}/../build/actualizar_diagnostico.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/actualizar_diagnostico.zip")

  environment {
    variables = {
      DB_HOST = aws_db_proxy.postgres.endpoint
      DB_PORT = tostring(aws_db_instance.postgres.port)
      DB_NAME = aws_db_instance.postgres.db_name
      DB_USER = local.database_app_username
    }
  }

  vpc_config {
    subnet_ids = [
      aws_subnet.private_app_a.id,
      aws_subnet.private_app_b.id
    ]

    security_group_ids = [
      aws_security_group.rds_proxy_client.id
    ]
  }

  depends_on = [
    aws_iam_role_policy_attachment.lambda_vpc_access,
    aws_iam_role_policy.lambda_proxy_connect
  ]
}



# Rol exclusivo de ActualizarEstado
resource "aws_iam_role" "lambda4_exec" {
  name = "${local.name_prefix}-lambda4-exec"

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

resource "aws_iam_role_policy_attachment" "lambda4_vpc_access" {
  role       = aws_iam_role.lambda4_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

# Permite conectar Lambda 4 al RDS Proxy con IAM
resource "aws_iam_role_policy" "lambda4_proxy_connect" {
  name = "${local.name_prefix}-lambda4-proxy-connect"
  role = aws_iam_role.lambda4_exec.id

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

# Lambda 4: ActualizarEstado
resource "aws_lambda_function" "actualizar_estado" {
  function_name                  = "${local.name_prefix}-actualizar-estado"
  role                           = aws_iam_role.lambda4_exec.arn
  runtime                        = "python3.12"
  architectures                  = ["x86_64"]
  handler                        = "lambda_function.lambda_handler"
  memory_size                    = 256
  timeout                        = 60
  reserved_concurrent_executions = var.lambda4_reserved_concurrency

  filename         = "${path.module}/../build/actualizar_estado.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/actualizar_estado.zip")

  environment {
    variables = {
      DB_HOST              = aws_db_proxy.postgres.endpoint
      DB_PORT              = tostring(aws_db_instance.postgres.port)
      DB_NAME              = aws_db_instance.postgres.db_name
      DB_USER              = local.database_app_username
      EVENT_BUS_ARN        = aws_cloudwatch_event_bus.servitech_servicios.arn
      COGNITO_USER_POOL_ID = aws_cognito_user_pool.servitech.id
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
    aws_iam_role_policy_attachment.lambda4_vpc_access,
    aws_iam_role_policy.lambda4_proxy_connect,
    aws_iam_role_policy.lambda4_cognito_lookup,
    aws_vpc_security_group_ingress_rule.cognito_from_lambda4,
    aws_vpc_security_group_egress_rule.lambda4_to_cognito
  ]
}


resource "aws_iam_role" "lambda5_exec" {
  name = "${local.name_prefix}-lambda5-exec"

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

resource "aws_iam_role_policy_attachment" "lambda5_vpc_access" {
  # Se conserva la dirección Terraform; Lambda 5 ya no necesita permisos ENI.
  role       = aws_iam_role.lambda5_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "lambda5_consultar" {
  name = "${local.name_prefix}-lambda5-consultar"
  role = aws_iam_role.lambda5_exec.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.consultar_servicio.arn
    }]
  })
}

resource "aws_iam_role_policy" "lambda5_s3_access" {
  name = "${local.name_prefix}-lambda5-s3-evidencias"
  role = aws_iam_role.lambda5_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "s3:PutObject",
        "s3:GetObject"
      ]
      Resource = "${aws_s3_bucket.evidencias.arn}/servicios/*"
    }]
  })
}

resource "aws_lambda_function" "gestionar_evidencias" {
  function_name = "${local.name_prefix}-gestionar-evidencias"
  role          = aws_iam_role.lambda5_exec.arn
  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "lambda_function.lambda_handler"
  memory_size   = 256
  timeout       = 25

  filename         = "${path.module}/../build/gestionar_evidencias.zip"
  source_code_hash = filebase64sha256("${path.module}/../build/gestionar_evidencias.zip")

  environment {
    variables = {
      CONSULTAR_SERVICIO_FUNCTION = aws_lambda_function.consultar_servicio.arn
      EVIDENCIAS_BUCKET           = aws_s3_bucket.evidencias.bucket
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.lambda5_vpc_access,
    aws_iam_role_policy.lambda5_consultar,
    aws_iam_role_policy.lambda5_s3_access
  ]
}

# Conservar la politica existente al eliminar count.
moved {
  from = aws_iam_role_policy.lambda4_eventbridge_publish[0]
  to   = aws_iam_role_policy.lambda4_eventbridge_publish
}

resource "aws_iam_role_policy" "lambda4_eventbridge_publish" {
  name = "${local.name_prefix}-lambda4-eventbridge-publish"
  role = aws_iam_role.lambda4_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "events:PutEvents"
      Resource = aws_cloudwatch_event_bus.servitech_servicios.arn
    }]
  })
}



# Conserva la política si la entrada opcional anterior ya la había creado.
moved {
  from = aws_iam_role_policy.lambda4_cognito_lookup[0]
  to   = aws_iam_role_policy.lambda4_cognito_lookup
}

resource "aws_iam_role_policy" "lambda4_cognito_lookup" {
  name = "${local.name_prefix}-lambda4-cognito-read"
  role = aws_iam_role.lambda4_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["cognito-idp:ListUsers", "cognito-idp:AdminGetUser"]
      Resource = aws_cognito_user_pool.servitech.arn
      Condition = {
        StringEquals = {
          "aws:SourceVpce" = aws_vpc_endpoint.cognito_idp.id
        }
      }
    }]
  })
}
