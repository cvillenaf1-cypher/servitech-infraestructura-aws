
import json
import logging
import os
import re
import time
import uuid

import boto3
from botocore.exceptions import ClientError
from botocore.config import Config

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

TELEFONO_VALIDO = re.compile(r"^\+[1-9][0-9]{1,14}$")


class RevisionManual(RuntimeError):
    """La aceptación de SNS no se puede descartar; jamás volver a publicar sola."""


def procesar_mensaje(record, tabla, sns):
    evento = json.loads(record["body"])

    if (
        evento.get("source") != "servitech.servicios"
        or evento.get("detail-type") != "ServicioEstadoActualizado"
    ):
        raise ValueError("Tipo de evento no permitido")

    detalle = evento["detail"]

    event_id = str(uuid.UUID(str(detalle["event_id"])))
    servicio_id = int(detalle["servicio_id"])
    version = int(detalle["version"])
    estado = detalle["estado"]
    telefono = detalle["telefono_verificado_e164"]
    cliente_sub = detalle["cliente_sub"]

    if servicio_id <= 0 or version <= 0:
        raise ValueError("Identificador o version invalida")

    if not isinstance(estado, str) or not 1 <= len(estado) <= 60:
        raise ValueError("Estado invalido")

    if not isinstance(cliente_sub, str) or not cliente_sub.strip():
        raise ValueError("Cliente invalido")

    if not isinstance(telefono, str) or not TELEFONO_VALIDO.fullmatch(telefono):
        raise ValueError("Telefono no valido")

    relevantes = json.loads(os.environ.get("SMS_RELEVANT_STATES", "[]"))
    if not isinstance(relevantes, list) or any(not isinstance(s, str) or not s for s in relevantes):
        raise ValueError("Configuracion de estados SMS invalida")
    if estado not in relevantes:
        return  # No simular envíos para estados sin aprobación del negocio.

    ahora = int(time.time())
    token = uuid.uuid4().hex

    # La reserva es durable y NO vence ni tiene TTL: incluso un crash antes o
    # después de Publish requiere revisión. Solo el operador puede reautorizar.
    try:
        tabla.update_item(
            Key={"event_id": event_id},
            UpdateExpression="SET #estado = :publicando, token = :token, bloqueo_hasta = :hasta REMOVE caduca_en",
            ConditionExpression=(
                "attribute_not_exists(event_id) "
                "OR #estado = :autorizado"
            ),
            ExpressionAttributeNames={
                "#estado": "estado_envio",
            },
            ExpressionAttributeValues={
                ":autorizado": "REINTENTO_AUTORIZADO",
                ":publicando": "PUBLICANDO", ":token": token, ":hasta": ahora + 120,
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise

        anterior = tabla.get_item(
            Key={"event_id": event_id},
            ConsistentRead=True,
        ).get("Item", {})

        if anterior.get("estado_envio") in ("ENVIADO", "CERRADO_REVISION"):
            logger.info("Evento ya procesado: %s", event_id)
            return

        # Quitar también el TTL de reservas heredadas: no permitir que expiren
        # y que otro reintento las interprete como un evento nunca publicado.
        if anterior.get("estado_envio") in ("EN_PROCESO", "FALLIDO", "REVISION", "PUBLICANDO"):
            tabla.update_item(
                Key={"event_id": event_id}, UpdateExpression="REMOVE caduca_en",
                ConditionExpression="#estado = :anterior",
                ExpressionAttributeNames={"#estado": "estado_envio"},
                ExpressionAttributeValues={":anterior": anterior["estado_envio"]},
            )
        raise RevisionManual("Evento pendiente de revisión operativa; no reenviado")

    # Solicitar el envio sin incluir datos personales en logs.
    respuesta = {}
    try:
        respuesta = sns.publish(
            PhoneNumber=telefono,
            Message=f"ServiTech: el servicio {servicio_id} cambio a {estado}.",
            MessageAttributes={"AWS.SNS.SMS.SMSType": {"DataType": "String", "StringValue": "Transactional"}},
        )
        if not respuesta.get("MessageId"):
            raise RevisionManual("SNS no confirmó la aceptación")
        tabla.update_item(
            Key={"event_id": event_id},
            UpdateExpression="SET #estado = :enviado, sns_mensaje_id = :sns_id REMOVE bloqueo_hasta, caduca_en",
            ConditionExpression="token = :token AND #estado = :publicando",
            ExpressionAttributeNames={"#estado": "estado_envio"},
            ExpressionAttributeValues={":enviado": "ENVIADO", ":sns_id": respuesta["MessageId"], ":token": token, ":publicando": "PUBLICANDO"},
        )
    except Exception:
        # Timeout, respuesta sin MessageId o fallo tras Publish son ambiguos.
        # Si falla este registro, PUBLICANDO sigue bloqueando cualquier reenvío.
        try:
            values = {":revision": "REVISION", ":token": token, ":publicando": "PUBLICANDO"}
            update = "SET #estado = :revision"
            if respuesta.get("MessageId"):
                update += ", sns_mensaje_id = :sns_id"
                values[":sns_id"] = respuesta["MessageId"]
            tabla.update_item(
                Key={"event_id": event_id},
                UpdateExpression=update + " REMOVE caduca_en",
                ConditionExpression="token = :token AND #estado = :publicando",
                ExpressionAttributeNames={"#estado": "estado_envio"}, ExpressionAttributeValues=values,
            )
        except Exception:
            pass
        logger.error("SMS requiere revisión operativa: %s", event_id)
        raise RevisionManual("Aceptación de SNS incierta o confirmación no persistida") from None

    logger.info("Notificacion aceptada por SNS para evento %s", event_id)


def lambda_handler(event, context):
    tabla = boto3.resource("dynamodb").Table(
        os.environ["NOTIFICACIONES_TABLE"]
    )
    # Ni siquiera el SDK puede repetir un Publish de resultado ambiguo.
    sns = boto3.client("sns", config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 1}))

    if not isinstance(event, dict) or "Records" not in event:
        # EventBridge invoca de forma asíncrona. Propagar errores para OnFailure.
        procesar_mensaje({"body": json.dumps(event)}, tabla, sns)
        return {"procesado": True}

    fallidos = []

    for record in event.get("Records", []):
        try:
            procesar_mensaje(record, tabla, sns)
        except Exception as exc:
            logger.error(
                "Error procesando mensaje %s: %s",
                record.get("messageId", "desconocido"),
                type(exc).__name__,
            )
            fallidos.append({
                "itemIdentifier": record["messageId"]
            })

    return {"batchItemFailures": fallidos}
