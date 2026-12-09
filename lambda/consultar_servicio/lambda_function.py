"""Consulta un servicio en PostgreSQL desde un evento de API Gateway."""

from datetime import datetime
import json
import os

import boto3
from servitech_authz import (
    AuthenticationError, AuthorizationDenied, identity_from_rest_event,
    service_access_predicate, STAFF_ROLES, CLIENTE, response,
)
import psycopg2


def event_audience(service_id, after_sub=""):
    """Solo invocación IAM de Lambda 6. Releer permisos al publicar cada evento."""
    connection = get_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                WITH eligible_service AS (
                    SELECT svc.* FROM public.servicios svc
                    JOIN public.sedes s ON s.id = svc.sede_id AND s.activa
                    WHERE svc.id = %s AND svc.cliente_sub ~ '[^[:space:]]'
                      AND svc.sede_id ~ '[^[:space:]]'
                ), candidates AS (
                    SELECT svc.cliente_sub AS sub, 'Cliente'::text AS rol
                    FROM eligible_service svc
                    UNION
                    SELECT a.usuario_sub, a.rol
                    FROM eligible_service svc
                    JOIN public.usuario_sede_rol a ON a.sede_id = svc.sede_id AND a.activo
                    WHERE a.rol IN (%s, %s)
                ) SELECT sub, array_agg(DISTINCT rol) FROM candidates
                  WHERE sub COLLATE "C" > %s COLLATE "C"
                  GROUP BY sub ORDER BY sub COLLATE "C" LIMIT 25;
            """, (service_id, *sorted(STAFF_ROLES), after_sub))
            candidates = [{"sub": row[0], "roles": row[1]} for row in cursor.fetchall()]
        connection.commit()
        return {"candidates": candidates}
    except Exception:
        connection.rollback()
        raise RuntimeError("No se pudo comprobar la audiencia actual.") from None
    finally:
        connection.close()


def get_service_id(event):
    if not isinstance(event, dict):
        raise ValueError("El ID debe ser un entero positivo.")

    parameters = event.get("pathParameters")
    if not isinstance(parameters, dict):
        raise ValueError("El ID debe ser un entero positivo.")

    value = parameters.get("id")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("El ID debe ser un entero positivo.")
    if isinstance(value, str) and not value.strip().isdecimal():
        raise ValueError("El ID debe ser un entero positivo.")

    try:
        service_id = int(value)
    except ValueError:
        raise ValueError("El ID debe ser un entero positivo.") from None
    if service_id <= 0:
        raise ValueError("El ID debe ser un entero positivo.")

    return service_id




def get_connection():
    host = os.environ["DB_HOST"]
    port = int(os.environ["DB_PORT"])
    dbname = os.environ["DB_NAME"]
    username = os.environ["DB_USER"]
    region = os.environ["AWS_REGION"]

    rds_client = boto3.client("rds", region_name=region)

    token = rds_client.generate_db_auth_token(
        DBHostname=host,
        Port=port,
        DBUsername=username,
        Region=region,
    )

    return psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=username,
        password=token,
        sslmode="verify-full",
        sslrootcert="/var/task/amazon-trust-roots.pem",
        connect_timeout=5,
    )

def lambda_handler(event, context):
    subscription = False
    # No enrutar por body, headers ni flags de solicitudes HTTP.
    if isinstance(event, dict) and "requestContext" not in event and "body" not in event:
        operation = event.get("internalOperation")
        if operation == "eventAudience" and set(event) in ({"internalOperation", "servicioId"}, {"internalOperation", "servicioId", "afterSub"}):
            service_id = get_service_id({"pathParameters": {"id": event["servicioId"]}})
            after_sub = event.get("afterSub", "")
            if not isinstance(after_sub, str) or "\x00" in after_sub:
                raise ValueError("Cursor de audiencia inválido.")
            return event_audience(service_id, after_sub)
        if operation == "authorizeSubscription" and set(event) == {"internalOperation", "servicioId", "identity"}:
            subscription = True
            event = {
                "pathParameters": {"id": event["servicioId"]},
                "requestContext": {"authorizer": {"claims": event["identity"]["claims"]}},
            }
    try:
        service_id = get_service_id(event)
    except ValueError as error:
        return response(400, {"message": str(error)})

    try:
        identity = identity_from_rest_event(event)
        access = service_access_predicate(identity, allow_owner=True, staff_roles=STAFF_ROLES)
    except AuthenticationError:
        return response(401, {"message": "Usuario no autenticado."})
    except AuthorizationDenied:
        return response(403, {"message": "Acceso no autorizado."})

    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    id,
                    cliente,
                    equipo,
                    descripcion,
                    fecha_registro,
                    numero_serie, fecha_recepcion, diagnostico, tratamiento,
                    presupuesto, estado, version, sede_id
                FROM public.servicios AS svc
                WHERE svc.id = %s AND
                """ + access.sql,
                (service_id, *access.params),
            )
            service = cursor.fetchone()

        connection.commit()
        if service is None:
            return response(404, {"message": "Servicio no encontrado"})

        if subscription:
            return {"servicioId": str(service_id), "audienciaSub": identity.sub}

        registered_at = service[4]
        if isinstance(registered_at, datetime):
            registered_at = registered_at.isoformat()

        return response(
            200,
            {
                "id": service[0],
                "cliente": service[1],
                "equipo": service[2],
                "descripcion": service[3],
                "fecha_registro": registered_at,
                "numero_serie": service[5],
                "fecha_recepcion": service[6].isoformat() if isinstance(service[6], datetime) else service[6],
                "diagnostico": service[7],
                "tratamiento": service[8],
                "presupuesto": str(service[9]) if service[9] is not None else None,
                "estado": service[10],
                "version": service[11],
                "sede_id": service[12],
            },
        )
    except Exception:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                print("ConsultarServicio: no se pudo revertir la transacción.")
        print("ConsultarServicio: error interno al consultar el servicio.")
        return response(500, {"message": "Error interno al consultar el servicio."})
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                print("ConsultarServicio: no se pudo cerrar la conexión.")
