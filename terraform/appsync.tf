
# API GraphQL para actualizaciones en tiempo real
resource "aws_appsync_graphql_api" "servitech_tiempo_real" {
  name                = "${local.name_prefix}-tiempo-real"
  authentication_type = "AMAZON_COGNITO_USER_POOLS"

  user_pool_config {
    user_pool_id        = aws_cognito_user_pool.servitech.id
    default_action      = "ALLOW"
    app_id_client_regex = "^${aws_cognito_user_pool_client.portal.id}$"
  }

  # Las Lambda publicaran usando su rol IAM.
  additional_authentication_provider {
    authentication_type = "AWS_IAM"
  }

  schema = <<-GRAPHQL
    schema {
      query: Query
      mutation: Mutation
      subscription: Subscription
    }

    type Query {
      estadoConexion: String
    }

    type EstadoServicio @aws_iam @aws_cognito_user_pools {
      eventId: ID!
      servicioId: ID!
      version: String!
      estado: String!
      clienteSub: ID! @aws_iam
      audienciaSub: ID! @aws_iam
    }

    input EstadoServicioInput {
      eventId: ID!
      servicioId: ID!
      version: String!
      estado: String!
      clienteSub: ID!
      audienciaSub: ID!
    }

    type Mutation {
      publicarEstado(input: EstadoServicioInput!): EstadoServicio!
        @aws_iam
    }

    type Subscription {
      onEstadoActualizado(servicioId: ID!): EstadoServicio
        @aws_subscribe(mutations: ["publicarEstado"])
        @aws_cognito_user_pools
    }
  GRAPHQL
}

# Fuente de datos interna, sin base de datos adicional.
resource "aws_appsync_datasource" "tiempo_real_none" {
  api_id = aws_appsync_graphql_api.servitech_tiempo_real.id
  name   = "TiempoRealNone"
  type   = "NONE"
}

# Resolver para publicar cambios desde la Lambda.
resource "aws_appsync_resolver" "publicar_estado" {
  api_id      = aws_appsync_graphql_api.servitech_tiempo_real.id
  type        = "Mutation"
  field       = "publicarEstado"
  data_source = aws_appsync_datasource.tiempo_real_none.name

  runtime {
    name            = "APPSYNC_JS"
    runtime_version = "1.0.0"
  }

  code = <<-JS
    import { util } from '@aws-appsync/utils';

    export function request(ctx) {
      const input = ctx.args.input;

      if (!input.eventId || !input.clienteSub || !input.audienciaSub) {
        util.error('Datos del evento incompletos', 'BadRequest');
      }

      return { payload: input };
    }

    export function response(ctx) {
      return ctx.result;
    }
  JS
}


# AppSync obtiene la identidad de Cognito y consulta permisos efectivos en PostgreSQL.
resource "aws_iam_role" "appsync_consultar" {
  name = "${local.name_prefix}-appsync-consultar"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Principal = { Service = "appsync.amazonaws.com" }
      Action = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnEquals    = { "aws:SourceArn" = aws_appsync_graphql_api.servitech_tiempo_real.arn }
      }
    }]
  })
}
resource "aws_iam_role_policy" "appsync_consultar" {
  role = aws_iam_role.appsync_consultar.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.consultar_servicio.arn }]
  })
}
resource "aws_appsync_datasource" "consultar" {
  api_id           = aws_appsync_graphql_api.servitech_tiempo_real.id
  name             = "ConsultarServicio"
  type             = "AWS_LAMBDA"
  service_role_arn = aws_iam_role.appsync_consultar.arn
  lambda_config { function_arn = aws_lambda_function.consultar_servicio.arn }
  depends_on = [aws_iam_role_policy.appsync_consultar]
}
resource "aws_appsync_resolver" "suscripcion_estado" {
  api_id      = aws_appsync_graphql_api.servitech_tiempo_real.id
  type        = "Subscription"
  field       = "onEstadoActualizado"
  data_source = aws_appsync_datasource.consultar.name
  runtime {
    name            = "APPSYNC_JS"
    runtime_version = "1.0.0"
  }
  code = <<-JS
    import { util, extensions } from '@aws-appsync/utils';
    export function request(ctx) {
      if (!ctx.identity || !ctx.identity.sub) util.unauthorized();
      return {
        operation: 'Invoke',
        payload: {
          internalOperation: 'authorizeSubscription',
          servicioId: ctx.args.servicioId,
          identity: {claims: ctx.identity.claims}
        }
      };
    }
    export function response(ctx) {
      if (ctx.error || !ctx.result || ctx.result.audienciaSub !== ctx.identity.sub || ctx.result.servicioId !== ctx.args.servicioId) {
        util.unauthorized();
      }
      // El navegador no decide grupos, sedes ni destinatarios.
      // Lambda 6 vuelve a comprobar asignaciones y grupos Cognito al publicar.
      extensions.setSubscriptionFilter(util.transform.toSubscriptionFilter({
        servicioId: {eq: ctx.result.servicioId},
        audienciaSub: {eq: ctx.identity.sub}
      }));
      return null;
    }
  JS
}
