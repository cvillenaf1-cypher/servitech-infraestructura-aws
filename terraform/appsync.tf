
# API GraphQL para actualizaciones en tiempo real
resource "aws_appsync_graphql_api" "servitech_tiempo_real" {
  name                = "${local.name_prefix}-tiempo-real"
  authentication_type = "AMAZON_COGNITO_USER_POOLS"

  user_pool_config {
    user_pool_id   = aws_cognito_user_pool.servitech.id
    default_action = "ALLOW"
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
      clienteSub: ID!
    }

    input EstadoServicioInput {
      eventId: ID!
      servicioId: ID!
      version: String!
      estado: String!
      clienteSub: ID!
    }

    type Mutation {
      publicarEstado(input: EstadoServicioInput!): EstadoServicio!
        @aws_iam
    }

    type Subscription {
      onEstadoActualizado: EstadoServicio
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

      if (!input.eventId || !input.clienteSub) {
        util.error('Datos del evento incompletos', 'BadRequest');
      }

      return { payload: input };
    }

    export function response(ctx) {
      return ctx.result;
    }
  JS
}

# Cada cliente solo recibe eventos asociados a su Cognito sub.
resource "aws_appsync_resolver" "suscripcion_estado" {
  api_id      = aws_appsync_graphql_api.servitech_tiempo_real.id
  type        = "Subscription"
  field       = "onEstadoActualizado"
  data_source = aws_appsync_datasource.tiempo_real_none.name

  runtime {
    name            = "APPSYNC_JS"
    runtime_version = "1.0.0"
  }

  code = <<-JS
    import { util, extensions } from '@aws-appsync/utils';

    export function request(ctx) {
      return { payload: null };
    }

    export function response(ctx) {
      if (!ctx.identity || !ctx.identity.sub) {
        util.unauthorized();
      }

      const filtro = {
        clienteSub: {
          eq: ctx.identity.sub
        }
      };

      extensions.setSubscriptionFilter(
        util.transform.toSubscriptionFilter(filtro)
      );

      return null;
    }
  JS
}
