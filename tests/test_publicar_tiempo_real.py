
import importlib.util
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
        self.assertEqual(resultado["statusCode"], 200)
        self.assertEqual(resultado["event_id"], self.event_id)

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
