
import importlib.util
import io
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch


# Simulamos las librerias AWS para probar sin credenciales.
botocore = types.ModuleType("botocore")
botocore.__path__ = []

auth = types.ModuleType("botocore.auth")
auth.SigV4Auth = MagicMock()

awsrequest = types.ModuleType("botocore.awsrequest")
awsrequest.AWSRequest = MagicMock()

session = types.ModuleType("botocore.session")
session.get_session = MagicMock()

ruta = (
    Path(__file__).resolve().parents[1]
    / "lambda"
    / "publicar_tiempo_real"
    / "lambda_function.py"
)

with patch.dict(sys.modules, {
    "botocore": botocore,
    "botocore.auth": auth,
    "botocore.awsrequest": awsrequest,
    "botocore.session": session,
}):
    spec = importlib.util.spec_from_file_location(
        "servitech_publicar_tiempo_real", ruta
    )
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)


class PruebasPublicarTiempoReal(unittest.TestCase):

    def setUp(self):
        self.client = MagicMock()
        self.candidates = [{"sub": "cliente-123", "roles": ["Cliente"]}]
        self.invoke_error = False
        def invoke(**kwargs):
            after = json.loads(kwargs["Payload"]).get("afterSub", "")
            result = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps({"candidates": [c for c in self.candidates if c["sub"] > after]}).encode())}
            if self.invoke_error:
                result["FunctionError"] = "Unhandled"
            return result
        self.client.invoke.side_effect = invoke
        self.progress = {}
        self.table = MagicMock()
        def update(**kwargs):
            values = kwargs.get("ExpressionAttributeValues", {})
            expression = kwargs["UpdateExpression"]
            if expression.startswith("SET lease_until"):
                if self.progress.get("lease_until", 0) >= values[":now"]:
                    raise RuntimeError("Lease ocupado")
                self.progress.update(token=values[":token"], lease_until=values[":lease"])
            elif expression.startswith("SET cursor_sub"):
                self.progress["cursor_sub"] = values[":cursor"]
            elif expression.startswith("SET done"):
                self.progress["done"] = True
            elif expression == "REMOVE lease_until":
                self.progress.pop("lease_until", None)
            else:
                raise AssertionError(expression)
            return {"Attributes": self.progress.copy()}
        self.table.update_item.side_effect = update
        resource = patch.object(modulo.boto3, "resource", create=True)
        resource.start().return_value.Table.return_value = self.table
        self.addCleanup(resource.stop)
        factory = patch.object(modulo.boto3, "client", return_value=self.client, create=True)
        factory.start()
        self.addCleanup(factory.stop)
        env = patch.dict(modulo.os.environ, {"CONSULTAR_SERVICIO_FUNCTION": "consulta-prueba", "REALTIME_PROGRESS_TABLE": "progreso-prueba"})
        env.start()
        self.addCleanup(env.stop)
        self.real_enabled = modulo.usuario_habilitado
        enabled = patch.object(modulo, "usuario_habilitado", return_value=True)
        self.enabled = enabled.start()
        self.addCleanup(enabled.stop)
        self.event_id = str(uuid.uuid4())

        self.evento = {
            "source": "servitech.servicios",
            "detail-type": "ServicioEstadoActualizado",
            "detail": {
                "event_id": self.event_id,
                "servicio_id": 25,
                "version": 2,
                "estado": "Terminado",
                "cliente_sub": "cliente-123",
                "telefono_verificado_e164": "+51999999999",
            },
        }

    def test_evento_valido(self):
        datos = modulo.preparar_evento(self.evento)

        self.assertEqual(datos["eventId"], self.event_id)
        self.assertEqual(datos["servicioId"], "25")
        self.assertEqual(datos["version"], "2")
        self.assertEqual(datos["estado"], "Terminado")
        self.assertEqual(datos["clienteSub"], "cliente-123")

    def test_no_expone_telefono(self):
        datos = modulo.preparar_evento(self.evento)

        self.assertNotIn("telefono", datos)
        self.assertNotIn("telefono_verificado_e164", datos)

    def test_rechaza_evento_desconocido(self):
        self.evento["source"] = "otro.sistema"

        with self.assertRaises(ValueError):
            modulo.preparar_evento(self.evento)

    def test_rechaza_version_invalida(self):
        self.evento["detail"]["version"] = 0

        with self.assertRaises(ValueError):
            modulo.preparar_evento(self.evento)

    def test_publicacion_correcta(self):
        with patch.object(
            modulo, "publicar_en_appsync"
        ) as publicar:
            resultado = modulo.lambda_handler(
                self.evento, None
            )

        publicar.assert_called_once()
        self.assertEqual(publicar.call_args.args[0]["audienciaSub"], "cliente-123")
        self.assertEqual(resultado["statusCode"], 200)
        self.assertEqual(resultado["event_id"], self.event_id)

    def test_permiso_cognito_revocado_no_publica(self):
        self.enabled.return_value = False
        with patch.object(modulo, "publicar_en_appsync") as publicar:
            modulo.lambda_handler(self.evento, None)
        publicar.assert_not_called()

    def test_grupos_actuales_y_cuenta_habilitada_sin_cache_de_claims(self):
        cognito = MagicMock()
        users = MagicMock()
        groups = MagicMock()
        users.paginate.return_value = [{"Users": [{"Username": "user-test"}]}]
        groups.paginate.return_value = [{"Groups": [{"GroupName": "Cliente"}]}]
        cognito.get_paginator.side_effect = lambda name: users if name == "list_users" else groups
        cognito.admin_get_user.return_value = {
            "Enabled": True, "UserAttributes": [{"Name": "sub", "Value": "cliente-123"}],
        }
        candidate = {"sub": "cliente-123", "roles": ["Cliente"]}
        with patch.dict(modulo.os.environ, {"COGNITO_USER_POOL_ID": "pool-test"}):
            self.assertTrue(self.real_enabled(cognito, candidate))
            groups.paginate.return_value = [{"Groups": []}]
            self.assertFalse(self.real_enabled(cognito, candidate))
            cognito.admin_get_user.return_value["Enabled"] = False
            self.assertFalse(self.real_enabled(cognito, candidate))

    def test_fallo_consulta_no_publica(self):
        self.invoke_error = True
        with patch.object(modulo, "publicar_en_appsync") as publicar:
            with self.assertRaises(RuntimeError):
                modulo.lambda_handler(self.evento, None)
        publicar.assert_not_called()

    def test_reintento_retoma_cursor_sin_republicar_prefijo(self):
        self.candidates = [{"sub": sub, "roles": ["Cliente"]} for sub in ("a", "b", "c")]
        context = MagicMock()
        context.get_remaining_time_in_millis.side_effect = [20000, 20000, 10000]
        with patch.object(modulo, "publicar_en_appsync") as publish:
            with self.assertRaises(RuntimeError):
                modulo.lambda_handler(self.evento, context)
            self.assertEqual(self.progress["cursor_sub"], "a")
            modulo.lambda_handler(self.evento, None)
        self.assertEqual([c.args[0]["audienciaSub"] for c in publish.call_args_list], ["a", "b", "c"])
        self.assertTrue(self.progress["done"])

    def test_evento_completado_no_republica_y_lease_impide_concurrencia(self):
        self.progress["done"] = True
        with patch.object(modulo, "publicar_en_appsync") as publish:
            modulo.lambda_handler(self.evento, None)
        publish.assert_not_called()
        self.client.invoke.assert_not_called()
        self.progress["lease_until"] = 99999999999
        with self.assertRaises(RuntimeError):
            modulo.lambda_handler(self.evento, None)

    def test_error_appsync_se_propaga(self):
        with patch.object(
            modulo,
            "publicar_en_appsync",
            side_effect=RuntimeError("Fallo AppSync"),
        ):
            with self.assertRaises(RuntimeError):
                modulo.lambda_handler(self.evento, None)


if __name__ == "__main__":
    unittest.main()
