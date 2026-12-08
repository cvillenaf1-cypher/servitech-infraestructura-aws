import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, MagicMock

# Evita necesitar AWS o PostgreSQL para estas pruebas.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda" / "shared"))

sys.modules.setdefault("boto3", types.ModuleType("boto3"))
sys.modules.setdefault("psycopg2", types.ModuleType("psycopg2"))

ruta = (
    Path(__file__).resolve().parents[1]
    / "lambda"
    / "consultar_servicio"
    / "lambda_function.py"
)

spec = importlib.util.spec_from_file_location("consultar_prueba", ruta)
modulo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(modulo)


class CursorFalso:
    def __init__(self, resultado):
        self.resultado = resultado
        self.consulta = ""
        self.parametros = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, consulta, parametros):
        self.consulta = consulta
        self.parametros = parametros

    def fetchone(self):
        return self.resultado


class ConexionFalsa:
    def __init__(self, resultado):
        self.cursor_falso = CursorFalso(resultado)

    def cursor(self):
        return self.cursor_falso

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def evento(sub=None):
    datos = {"pathParameters": {"id": "10"}}

    if sub is not None:
        datos["requestContext"] = {
            "authorizer": {"claims": {"sub": sub, "cognito:groups": "Cliente"}}
        }

    return datos


class TestConsultarServicio(unittest.TestCase):

    def test_sin_autenticacion(self):
        with patch.object(
            modulo,
            "get_connection",
            side_effect=AssertionError("No debe consultar la BD"),
        ):
            resultado = modulo.lambda_handler(evento(), None)

        self.assertEqual(resultado["statusCode"], 401)

    def test_filtro_por_propietario(self):
        conexion = ConexionFalsa(None)

        with patch.object(
            modulo, "get_connection", return_value=conexion
        ):
            resultado = modulo.lambda_handler(
                evento("cliente-123"), None
            )

        self.assertEqual(resultado["statusCode"], 404)
        self.assertIn(
            "cliente_sub", conexion.cursor_falso.consulta
        )
        self.assertEqual(
            conexion.cursor_falso.parametros,
            (10, "cliente-123"),
        )

    def test_consulta_autorizada(self):
        servicio = (
            10,
            "Ana",
            "Laptop",
            "Pantalla dañada",
            datetime(2026, 11, 24),
            "SERIE-PRUEBA", datetime(2026, 11, 24), "Revisado", "Pendiente",
            None, "Recibido", 0, "A",
        )

        conexion = ConexionFalsa(servicio)

        with patch.object(
            modulo, "get_connection", return_value=conexion
        ):
            resultado = modulo.lambda_handler(
                evento("cliente-123"), None
            )

        self.assertEqual(resultado["statusCode"], 200)
        datos = json.loads(resultado["body"])
        self.assertEqual(datos["id"], 10)
        self.assertEqual(datos["numero_serie"], "SERIE-PRUEBA")
        self.assertEqual(datos["estado"], "Recibido")

    def test_suscripcion_consulta_permisos_y_devuelve_identidad_confiable(self):
        row = (10, "Ana", "Laptop", "Pantalla", datetime(2026, 11, 24))
        connection = ConexionFalsa(row)
        request = {"internalOperation": "authorizeSubscription", "servicioId": "10", "identity": {"claims": {"sub": "cliente-123", "cognito:groups": ["Cliente"]}}}
        with patch.object(modulo, "get_connection", return_value=connection):
            result = modulo.lambda_handler(request, None)
        self.assertEqual(result, {"servicioId": "10", "audienciaSub": "cliente-123"})
        self.assertIn("auth_site.activa", connection.cursor_falso.consulta)

    def test_http_no_puede_solicitar_audiencia_interna(self):
        request = evento("cliente-123")
        request["internalOperation"] = "eventAudience"
        request["servicioId"] = "10"
        connection = ConexionFalsa(None)
        with patch.object(modulo, "get_connection", return_value=connection), patch.object(modulo, "event_audience") as audience:
            result = modulo.lambda_handler(request, None)
        self.assertEqual(result["statusCode"], 404)
        audience.assert_not_called()

    def test_audiencia_cliente_solo_propietario_asignaciones_solo_operativas(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("owner", ["Cliente"]), ("staff", ["Administrador"])]
        with patch.object(modulo, "get_connection", return_value=connection):
            result = modulo.event_audience(10, "anterior")
        query, params = cursor.execute.call_args.args
        self.assertEqual(params, (10, "Administrador", "Técnico", "anterior"))
        self.assertIn("WHERE a.rol IN (%s, %s)", query)
        self.assertIn("svc.cliente_sub AS sub, 'Cliente'", query)
        self.assertIn("s.activa", query)
        self.assertIn("a.activo", query)
        self.assertEqual(result["candidates"][0], {"sub": "owner", "roles": ["Cliente"]})


if __name__ == "__main__":
    unittest.main()
