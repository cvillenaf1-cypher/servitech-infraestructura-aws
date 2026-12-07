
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
}):
    spec = importlib.util.spec_from_file_location(
        "servitech_enviar_notificacion", ruta
    )
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)


class PruebasEnviarNotificacion(unittest.TestCase):

    def setUp(self):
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

        self.tabla.put_item.assert_called_once()
        self.sns.publish.assert_called_once()
        self.tabla.update_item.assert_called_once()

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

        self.tabla.update_item.assert_not_called()

    def test_evento_ya_enviado_no_duplica_sms(self):
        self.tabla.put_item.side_effect = ClientErrorFalso(
            {
                "Error": {
                    "Code": "ConditionalCheckFailedException"
                }
            },
            "PutItem",
        )
        self.tabla.get_item.return_value = {
            "Item": {"estado_envio": "ENVIADO"}
        }

        modulo.procesar_mensaje(
            self.mensaje, self.tabla, self.sns
        )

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
