
import importlib.util
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch


# Simulamos AWS para ejecutar las pruebas sin credenciales.
boto3_falso = types.ModuleType("boto3")
boto3_falso.client = MagicMock()
boto3_falso.resource = MagicMock()

botocore_falso = types.ModuleType("botocore")
botocore_falso.__path__ = []

excepciones_falsas = types.ModuleType("botocore.exceptions")
config_falso = types.ModuleType("botocore.config")
config_falso.Config = MagicMock()


class ClientErrorFalso(Exception):
    def __init__(self, respuesta, operacion):
        self.response = respuesta
        super().__init__(operacion)


excepciones_falsas.ClientError = ClientErrorFalso

ruta = (
    Path(__file__).resolve().parents[1]
    / "lambda"
    / "enviar_notificacion"
    / "lambda_function.py"
)

with patch.dict(sys.modules, {
    "boto3": boto3_falso,
    "botocore": botocore_falso,
    "botocore.exceptions": excepciones_falsas,
    "botocore.config": config_falso,
}):
    spec = importlib.util.spec_from_file_location(
        "servitech_enviar_notificacion", ruta
    )
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    replay_spec = importlib.util.spec_from_file_location("replay_sms_prueba", Path(__file__).resolve().parents[1] / "scripts" / "replay_dlq.py")
    replay = importlib.util.module_from_spec(replay_spec)
    replay_spec.loader.exec_module(replay)


class PruebasEnviarNotificacion(unittest.TestCase):

    def setUp(self):
        env = patch.dict(modulo.os.environ, {"SMS_RELEVANT_STATES": '["Terminado"]'})
        env.start()
        self.addCleanup(env.stop)
        self.tabla = MagicMock()
        self.sns = MagicMock()
        self.sns.publish.return_value = {"MessageId": "sns-123"}

        self.event_id = str(uuid.uuid4())
        self.mensaje = {
            "messageId": "sqs-123",
            "body": json.dumps({
                "source": "servitech.servicios",
                "detail-type": "ServicioEstadoActualizado",
                "detail": {
                    "event_id": self.event_id,
                    "servicio_id": 25,
                    "version": 1,
                    "estado": "Terminado",
                    "cliente_sub": "cliente-prueba",
                    "telefono_verificado_e164": "+51999999999",
                },
            }),
        }

    def test_publicacion_correcta(self):
        modulo.procesar_mensaje(
            self.mensaje, self.tabla, self.sns
        )

        self.assertEqual(self.tabla.update_item.call_count, 2)
        self.sns.publish.assert_called_once()
        reservation = self.tabla.update_item.call_args_list[0].kwargs
        self.assertIn("REMOVE caduca_en", reservation["UpdateExpression"])
        self.assertNotIn("bloqueo_hasta <", reservation["ConditionExpression"])

    def test_estado_no_relevante_no_reserva_ni_envia(self):
        with patch.dict(modulo.os.environ, {"SMS_RELEVANT_STATES": "[]"}):
            modulo.procesar_mensaje(self.mensaje, self.tabla, self.sns)
        self.tabla.update_item.assert_not_called()
        self.sns.publish.assert_not_called()

    def test_eventbridge_propaga_error_para_onfailure(self):
        with patch.object(modulo, "procesar_mensaje", side_effect=RuntimeError("SNS")), patch.dict(modulo.os.environ, {"NOTIFICACIONES_TABLE": "prueba"}):
            with self.assertRaises(RuntimeError):
                modulo.lambda_handler(json.loads(self.mensaje["body"]), None)

    def test_telefono_invalido(self):
        evento = json.loads(self.mensaje["body"])
        evento["detail"]["telefono_verificado_e164"] = "123"
        self.mensaje["body"] = json.dumps(evento)

        with self.assertRaises(ValueError):
            modulo.procesar_mensaje(
                self.mensaje, self.tabla, self.sns
            )

        self.sns.publish.assert_not_called()

    def test_error_sns_no_marca_enviado(self):
        self.sns.publish.side_effect = RuntimeError(
            "Fallo simulado de SNS"
        )

        with self.assertRaises(RuntimeError):
            modulo.procesar_mensaje(
                self.mensaje, self.tabla, self.sns
            )

        self.assertEqual(self.tabla.update_item.call_args.kwargs["ExpressionAttributeValues"][":revision"], "REVISION")

    def test_evento_ya_enviado_no_duplica_sms(self):
        self.tabla.update_item.side_effect = ClientErrorFalso(
            {
                "Error": {
                    "Code": "ConditionalCheckFailedException"
                }
            },
            "UpdateItem",
        )
        self.tabla.get_item.return_value = {
            "Item": {"estado_envio": "ENVIADO"}
        }

        modulo.procesar_mensaje(
            self.mensaje, self.tabla, self.sns
        )

        self.sns.publish.assert_not_called()

    def test_respuesta_sin_message_id_se_bloquea_para_revision(self):
        self.sns.publish.return_value = {}
        with self.assertRaises(modulo.RevisionManual):
            modulo.procesar_mensaje(self.mensaje, self.tabla, self.sns)
        self.assertEqual(self.tabla.update_item.call_args.kwargs["ExpressionAttributeValues"][":revision"], "REVISION")

    def test_fallo_despues_de_publish_no_permite_reenvio_por_reserva_vencida(self):
        # Reserva confirmada, SNS acepta y la persistencia de confirmación falla.
        self.tabla.update_item.side_effect = [None, RuntimeError("DynamoDB"), None]
        with self.assertRaises(modulo.RevisionManual):
            modulo.procesar_mensaje(self.mensaje, self.tabla, self.sns)
        self.assertEqual(self.tabla.update_item.call_args.kwargs["ExpressionAttributeValues"][":sns_id"], "sns-123")
        conflict = ClientErrorFalso({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        self.tabla.update_item.side_effect = [conflict, None]
        self.tabla.get_item.return_value = {"Item": {"estado_envio": "PUBLICANDO", "bloqueo_hasta": 0}}
        with self.assertRaises(modulo.RevisionManual):
            modulo.procesar_mensaje(self.mensaje, self.tabla, self.sns)
        self.sns.publish.assert_called_once()

    def test_reserva_incierta_heredada_no_se_recupera_automaticamente(self):
        conflict = ClientErrorFalso({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        for state in ("EN_PROCESO", "FALLIDO", "REVISION"):
            with self.subTest(state=state):
                self.tabla.update_item.side_effect = [conflict, None]
                self.tabla.get_item.return_value = {"Item": {"estado_envio": state, "bloqueo_hasta": 0}}
                with self.assertRaises(modulo.RevisionManual):
                    modulo.procesar_mensaje(self.mensaje, self.tabla, self.sns)
        self.sns.publish.assert_not_called()

    def test_sdk_sns_no_reintenta_publish(self):
        with patch.dict(modulo.os.environ, {"NOTIFICACIONES_TABLE": "prueba"}), patch.object(modulo, "procesar_mensaje"):
            modulo.lambda_handler(json.loads(self.mensaje["body"]), None)
        self.assertEqual(config_falso.Config.call_args.kwargs["retries"], {"total_max_attempts": 1})

    def test_revision_operativa_exige_reserva_vencida_y_conserva_evento(self):
        event = json.loads(self.mensaje["body"])
        self.tabla.get_item.return_value = {"Item": {"estado_envio": "REVISION", "bloqueo_hasta": 0}}
        replay.resolve_sms(self.tabla, event, "retry", "revision-test")
        request = self.tabla.update_item.call_args.kwargs
        self.assertEqual(request["Key"], {"event_id": self.event_id})
        self.assertEqual(request["ExpressionAttributeValues"][":decision"], "REINTENTO_AUTORIZADO")
        replay.resolve_sms(self.tabla, event, "close", "revision-test")
        self.assertEqual(self.tabla.update_item.call_args.kwargs["ExpressionAttributeValues"][":decision"], "CERRADO_REVISION")
        self.tabla.get_item.return_value["Item"]["bloqueo_hasta"] = 99999999999
        with self.assertRaises(ValueError):
            replay.resolve_sms(self.tabla, event, "retry", "revision-test")
        self.sns.publish.assert_not_called()

    def test_respuesta_parcial_sqs(self):
        with (
            patch.object(
                modulo,
                "procesar_mensaje",
                side_effect=[None, RuntimeError("Fallo")],
            ),
            patch.dict(
                modulo.os.environ,
                {"NOTIFICACIONES_TABLE": "tabla-prueba"},
            ),
        ):
            respuesta = modulo.lambda_handler(
                {
                    "Records": [
                        {"messageId": "mensaje-1"},
                        {"messageId": "mensaje-2"},
                    ]
                },
                None,
            )

        self.assertEqual(
            respuesta,
            {
                "batchItemFailures": [
                    {"itemIdentifier": "mensaje-2"}
                ]
            },
        )


if __name__ == "__main__":
    unittest.main()
