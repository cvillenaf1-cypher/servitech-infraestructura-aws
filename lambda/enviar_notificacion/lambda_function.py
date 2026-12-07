
import json
import logging
import os
import re
import time
import uuid

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

TELEFONO_VALIDO = re.compile(r"^\+[1-9][0-9]{1,14}$")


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

    ahora = int(time.time())
    token = uuid.uuid4().hex

    # Reservar el evento de forma atomica.
    try:
        tabla.put_item(
            Item={
                "event_id": event_id,
                "estado_envio": "EN_PROCESO",
                "token": token,
                "bloqueo_hasta": ahora + 120,
                "caduca_en": ahora + 30 * 86400,
            },
            ConditionExpression=(
                "attribute_not_exists(event_id) "
                "OR #estado = :fallido "
                "OR (#estado = :en_proceso AND bloqueo_hasta < :ahora)"
            ),
            ExpressionAttributeNames={
                "#estado": "estado_envio",
            },
            ExpressionAttributeValues={
                ":fallido": "FALLIDO",
                ":en_proceso": "EN_PROCESO",
                ":ahora": ahora,
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise

        anterior = tabla.get_item(
            Key={"event_id": event_id},
            ConsistentRead=True,
        ).get("Item", {})

        if anterior.get("estado_envio") == "ENVIADO":
            logger.info("Evento ya procesado: %s", event_id)
            return

        raise RuntimeError("Evento reservado por otro proceso")

    # Solicitar el envio sin incluir datos personales en logs.
    respuesta = sns.publish(
        PhoneNumber=telefono,
        Message=f"ServiTech: el servicio {servicio_id} cambio a {estado}.",
        MessageAttributes={
            "AWS.SNS.SMS.SMSType": {
                "DataType": "String",
                "StringValue": "Transactional",
            }
        },
    )

    if not respuesta.get("MessageId"):
        raise RuntimeError("SNS no confirmo la publicacion")

    # Marcar el evento solo despues de la respuesta de SNS.
    tabla.update_item(
        Key={"event_id": event_id},
        UpdateExpression=(
            "SET #estado = :enviado, sns_mensaje_id = :sns_id "
            "REMOVE bloqueo_hasta"
        ),
        ConditionExpression="token = :token AND #estado = :en_proceso",
        ExpressionAttributeNames={
            "#estado": "estado_envio",
        },
        ExpressionAttributeValues={
            ":enviado": "ENVIADO",
            ":sns_id": respuesta["MessageId"],
            ":token": token,
            ":en_proceso": "EN_PROCESO",
        },
    )

    logger.info("Notificacion aceptada por SNS para evento %s", event_id)


def lambda_handler(event, context):
    tabla = boto3.resource("dynamodb").Table(
        os.environ["NOTIFICACIONES_TABLE"]
    )
    sns = boto3.client("sns")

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
