
import json
import logging
import os
import uuid
from urllib.request import Request, urlopen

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
    publicar_en_appsync(datos)

    return {
        "statusCode": 200,
        "event_id": datos["eventId"],
        "resultado": "PUBLICADO",
    }
