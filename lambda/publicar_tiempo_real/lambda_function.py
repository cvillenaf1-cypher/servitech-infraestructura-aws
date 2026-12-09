
import json
import logging
import os
import time
import uuid
from urllib.request import Request, urlopen

import boto3
from botocore.config import Config

from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.session import get_session

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

MUTACION = """
mutation PublicarEstado($input: EstadoServicioInput!) {
  publicarEstado(input: $input) {
    eventId
    servicioId
    version
    estado
    clienteSub
    audienciaSub
  }
}
"""


def preparar_evento(evento):
    if not isinstance(evento, dict):
        raise ValueError("Evento invalido")

    if (
        evento.get("source") != "servitech.servicios"
        or evento.get("detail-type") != "ServicioEstadoActualizado"
    ):
        raise ValueError("Tipo de evento no permitido")

    detalle = evento.get("detail")
    if not isinstance(detalle, dict):
        raise ValueError("Detalle del evento invalido")

    event_id = str(uuid.UUID(str(detalle["event_id"])))
    servicio_id = int(detalle["servicio_id"])
    version = int(detalle["version"])
    estado = detalle["estado"]
    cliente_sub = detalle["cliente_sub"]

    if servicio_id <= 0 or version <= 0:
        raise ValueError("Servicio o version invalida")

    if not isinstance(estado, str) or not 1 <= len(estado) <= 60:
        raise ValueError("Estado invalido")

    if not isinstance(cliente_sub, str) or not cliente_sub.strip():
        raise ValueError("Cliente invalido")

    # Nunca incluir el telefono en AppSync.
    return {
        "eventId": event_id,
        "servicioId": str(servicio_id),
        "version": str(version),
        "estado": estado,
        "clienteSub": cliente_sub,
    }


def publicar_en_appsync(datos):
    url = os.environ["APPSYNC_GRAPHQL_URL"]
    region = os.environ["AWS_REGION"]

    if not url.startswith("https://"):
        raise ValueError("AppSync requiere HTTPS")

    cuerpo = json.dumps({
        "query": MUTACION,
        "variables": {"input": datos},
    }).encode("utf-8")

    credenciales = get_session().get_credentials()
    if credenciales is None:
        raise RuntimeError("Credenciales IAM no disponibles")

    solicitud_aws = AWSRequest(
        method="POST",
        url=url,
        data=cuerpo,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )

    SigV4Auth(
        credenciales.get_frozen_credentials(),
        "appsync",
        region,
    ).add_auth(solicitud_aws)

    solicitud_http = Request(
        url,
        data=cuerpo,
        headers=dict(solicitud_aws.headers.items()),
        method="POST",
    )

    with urlopen(solicitud_http, timeout=10) as respuesta:
        resultado = json.loads(
            respuesta.read().decode("utf-8")
        )

    if resultado.get("errors"):
        raise RuntimeError("AppSync rechazo la mutacion GraphQL")

    publicado = resultado.get("data", {}).get("publicarEstado")

    if (
        not isinstance(publicado, dict)
        or publicado.get("eventId") != datos["eventId"]
    ):
        raise RuntimeError("AppSync no confirmo el evento")

    logger.info(
        "Evento publicado en AppSync: %s",
        datos["eventId"],
    )

    return publicado


def lambda_handler(event, context):
    datos = preparar_evento(event)
    tabla = boto3.resource("dynamodb").Table(os.environ["REALTIME_PROGRESS_TABLE"])
    key = {"event_id": "realtime:" + datos["eventId"]}
    token = uuid.uuid4().hex
    now = int(time.time())
    # El lease dura más que el timeout de Lambda. Un reintento retoma el cursor
    # persistido; no vuelve a consumir el plazo con destinatarios ya terminados.
    progress = tabla.update_item(
        Key=key,
        UpdateExpression="SET lease_until = :lease, token = :token, caduca_en = :ttl",
        ConditionExpression="attribute_not_exists(lease_until) OR lease_until < :now",
        ExpressionAttributeValues={":lease": now + 180, ":now": now, ":token": token, ":ttl": now + 30 * 86400},
        ReturnValues="ALL_NEW",
    )["Attributes"]
    try:
        if not progress.get("done", False):
            publicar_audiencia(datos, context, tabla, key, token, progress.get("cursor_sub", ""))
        return {"statusCode": 200, "event_id": datos["eventId"], "resultado": "PUBLICADO"}
    finally:
        try:
            tabla.update_item(Key=key, UpdateExpression="REMOVE lease_until",
                              ConditionExpression="token = :token", ExpressionAttributeValues={":token": token})
        except Exception:
            logger.warning("No se pudo liberar el lease de tiempo real")


def publicar_audiencia(datos, context, tabla, key, token, cursor):
    client = boto3.client("lambda", config=Config(connect_timeout=2, read_timeout=20, retries={"total_max_attempts": 2}))
    cognito = boto3.client("cognito-idp", config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 2}))
    while True:
        if context is not None and context.get_remaining_time_in_millis() < 15000:
            raise RuntimeError("Audiencia incompleta; reintentar evento")
        result = client.invoke(
            FunctionName=os.environ["CONSULTAR_SERVICIO_FUNCTION"], InvocationType="RequestResponse",
            Payload=json.dumps({"internalOperation": "eventAudience", "servicioId": datos["servicioId"], "afterSub": cursor}).encode(),
        )
        with result["Payload"] as stream:
            audience = json.loads(stream.read())
        if result.get("StatusCode") != 200 or result.get("FunctionError") or not isinstance(audience.get("candidates"), list):
            raise RuntimeError("No se pudo comprobar la audiencia actual")
        if not audience["candidates"]:
            tabla.update_item(Key=key, UpdateExpression="SET done = :done", ConditionExpression="token = :token",
                              ExpressionAttributeValues={":token": token, ":done": True})
            return
        for candidate in audience["candidates"]:
            if context is not None and context.get_remaining_time_in_millis() < 15000:
                raise RuntimeError("Audiencia incompleta; reintentar desde el cursor")
            sub = candidate["sub"]
            if not isinstance(sub, str) or sub.encode("utf-8") <= cursor.encode("utf-8"):
                raise RuntimeError("Cursor de audiencia inválido")
            if usuario_habilitado(cognito, candidate):
                publicar_en_appsync({**datos, "audienciaSub": sub})
            # Si el proceso cae tras AppSync y antes del checkpoint, solo puede
            # repetirse el destinatario actual; el frontend conserva eventId.
            tabla.update_item(Key=key, UpdateExpression="SET cursor_sub = :cursor", ConditionExpression="token = :token",
                              ExpressionAttributeValues={":cursor": sub, ":token": token})
            cursor = sub


def usuario_habilitado(cognito, candidate):
    """Los permisos Cognito se releen en cada publicación, sin caché de JWT."""
    pool = os.environ["COGNITO_USER_POOL_ID"]
    sub = candidate["sub"]
    found = []
    for page in cognito.get_paginator("list_users").paginate(UserPoolId=pool, Filter="sub = " + json.dumps(sub)):
        found.extend(page.get("Users", []))
    if len(found) != 1:
        return False
    username = found[0]["Username"]
    user = cognito.admin_get_user(UserPoolId=pool, Username=username)
    attributes = {a["Name"]: a.get("Value") for a in user.get("UserAttributes", [])}
    if user.get("Enabled") is not True or attributes.get("sub") != sub:
        return False
    groups = set()
    for page in cognito.get_paginator("admin_list_groups_for_user").paginate(UserPoolId=pool, Username=username):
        groups.update(g["GroupName"] for g in page.get("Groups", []))
    return bool(groups.intersection(candidate["roles"]))
