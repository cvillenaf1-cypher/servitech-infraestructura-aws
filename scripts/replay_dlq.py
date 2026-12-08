"""Inspección sin PII y reenvío individual explícito; no ejecutar como consumidor.

Config: guardar el output dlq_replay_config de Terraform como JSON local.
Sin --execute solo muestra ID, formato y destino; nunca cuerpos ni teléfonos.
"""
import argparse
import json
import time
import uuid
from pathlib import Path

import boto3


def unwrap(message, config):
    payload = json.loads(message["Body"])
    attrs = message.get("MessageAttributes", {})
    if "requestPayload" in payload and "requestContext" in payload:
        function = payload["requestContext"].get("functionArn")
        target = next((item for item in config["targets"].values() if function in (item["function_arn"], item["function_arn"] + ":$LATEST")), None)
        event = payload["requestPayload"]
        kind = "Lambda OnFailure"
    else:
        rule = attrs.get("RULE_ARN", {}).get("StringValue")
        target = next((item for item in config["targets"].values() if item["rule_arn"] == rule), None)
        event = payload
        kind = "EventBridge delivery"
    if target is None or not isinstance(event, dict) or event.get("source") != "servitech.servicios" or event.get("detail-type") != "ServicioEstadoActualizado":
        raise ValueError("Formato o destino no reconocido; requiere revisión manual sin reenviar.")
    # Mantener event_id original para idempotencia; jamás recrear el evento.
    if not isinstance(event.get("detail"), dict) or not event["detail"].get("event_id"):
        raise ValueError("Evento sin identificador.")
    return kind, target["function_arn"], event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--message-id", help="ID revisado del único mensaje autorizado para reenvío")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--sms-resolution", choices=["close", "retry"], help="Decisión humana sobre una publicación incierta: cerrar sin envío o autorizar UN nuevo intento")
    parser.add_argument("--review-id", help="Referencia de la revisión operativa; no incluir PII")
    args = parser.parse_args()
    if args.execute and not args.message_id:
        parser.error("--execute requiere --message-id revisado")
    if args.sms_resolution and (not args.execute or not args.message_id or not args.review_id):
        parser.error("Resolver SMS requiere --execute, --message-id y --review-id")
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    sqs = boto3.client("sqs", region_name=config["region"])
    client = boto3.client("lambda", region_name=config["region"])
    messages = sqs.receive_message(QueueUrl=config["queue_url"], MaxNumberOfMessages=10,
                                   MessageAttributeNames=["All"], VisibilityTimeout=180, WaitTimeSeconds=5).get("Messages", [])
    for message in messages:
        receipt = message["ReceiptHandle"]
        deleted = False
        try:
            kind, function, event = unwrap(message, config)
            print(json.dumps({"message_id": message["MessageId"], "format": kind, "target": function}))
            table = None
            if function == config["targets"]["sms"]["function_arn"]:
                table = boto3.resource("dynamodb", region_name=config["region"]).Table(config["sms_table"])
                sms_id = str(uuid.UUID(str(event["detail"]["event_id"])))
                sms = table.get_item(Key={"event_id": sms_id}, ConsistentRead=True).get("Item", {})
                print(json.dumps({"event_id": sms_id, "sms_state": sms.get("estado_envio", "SIN_REGISTRO"), "sns_message_id": sms.get("sns_mensaje_id")}))
            if not args.execute or args.message_id != message["MessageId"]:
                continue
            if args.sms_resolution:
                if function != config["targets"]["sms"]["function_arn"]:
                    raise ValueError("La resolución SMS solo se admite para su Lambda")
                resolve_sms(table, event, args.sms_resolution, args.review_id)
            result = client.invoke(FunctionName=function, InvocationType="RequestResponse", Payload=json.dumps(event).encode())
            with result["Payload"] as stream:
                reply = json.loads(stream.read())
            if result.get("FunctionError") or result.get("StatusCode") != 200 or reply.get("batchItemFailures"):
                raise RuntimeError("El destino no confirmó el procesamiento; se conserva el mensaje.")
            if reply.get("statusCode", 200) != 200 or not (reply.get("procesado") is True or reply.get("resultado") == "PUBLICADO"):
                raise RuntimeError("Respuesta inesperada; se conserva el mensaje.")
            sqs.delete_message(QueueUrl=config["queue_url"], ReceiptHandle=receipt)
            deleted = True
            print("Reenvío confirmado; mensaje retirado de la DLQ.")
        except Exception as error:
            # No imprimir SDK exceptions ni respuestas que puedan incluir PII.
            print(json.dumps({"message_id": message["MessageId"], "error_type": type(error).__name__}))
        finally:
            if not deleted:
                sqs.change_message_visibility(QueueUrl=config["queue_url"], ReceiptHandle=receipt, VisibilityTimeout=0)


def resolve_sms(table, event, decision, review_id):
    """IAM de operador separado. Nunca afirmar entrega al cerrar una incertidumbre."""
    event_id = str(uuid.UUID(str(event["detail"]["event_id"])))
    key = {"event_id": event_id}
    previous = table.get_item(Key=key, ConsistentRead=True).get("Item", {})
    state = previous.get("estado_envio")
    now = int(time.time())
    if state not in ("PUBLICANDO", "EN_PROCESO", "FALLIDO", "REVISION") or previous.get("bloqueo_hasta", 0) >= now:
        raise ValueError("Reserva activa o estado no apto para revisión")
    if not review_id.strip() or len(review_id) > 100:
        raise ValueError("Referencia de revisión inválida")
    table.update_item(
        Key=key,
        UpdateExpression="SET #estado = :decision, revision_id = :review, revisado_en = :now REMOVE caduca_en",
        ConditionExpression="#estado = :anterior AND (attribute_not_exists(bloqueo_hasta) OR bloqueo_hasta < :now)",
        ExpressionAttributeNames={"#estado": "estado_envio"},
        ExpressionAttributeValues={":decision": "CERRADO_REVISION" if decision == "close" else "REINTENTO_AUTORIZADO",
                                   ":review": review_id, ":now": now, ":anterior": state},
    )


if __name__ == "__main__":
    main()
