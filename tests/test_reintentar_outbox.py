
import importlib.util
import json
import sys
import types
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch


# Dependencias AWS simuladas: no se necesita conexion real.
boto3_falso = types.ModuleType("boto3")
boto3_falso.client = MagicMock()

psycopg2_falso = types.ModuleType("psycopg2")
psycopg2_falso.connect = MagicMock()

botocore_falso = types.ModuleType("botocore")
botocore_falso.__path__ = []

config_falso = types.ModuleType("botocore.config")
config_falso.Config = MagicMock()

ruta = (
    Path(__file__).resolve().parents[1]
    / "lambda"
    / "shared"
    / "outbox_dispatch.py"
)

with patch.dict(sys.modules, {
    "boto3": boto3_falso,
    "psycopg2": psycopg2_falso,
    "botocore": botocore_falso,
    "botocore.config": config_falso,
}):
    spec = importlib.util.spec_from_file_location(
        "servitech_reintentar_outbox", ruta
    )
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)


class PruebasReintentarOutbox(unittest.TestCase):

    def setUp(self):
        self.conexion = MagicMock()
        self.cursor = MagicMock()
        self.conexion.cursor.return_value.__enter__.return_value = (
            self.cursor
        )

        self.cursor.fetchone.return_value = (0,)
        self.event_id = uuid.uuid4()
        self.fila = (
            self.event_id,
            25,
            2,
            "cliente-123",
            "Terminado",
            "+51999999999",
            datetime.now(timezone.utc),
            1,
        )

        self.eventbridge = MagicMock()

    def test_reserva_pendientes(self):
        self.cursor.fetchall.return_value = [self.fila]

        filas = modulo.reclamar_pendientes(self.conexion)

        self.assertEqual(len(filas), 1)
        self.conexion.commit.assert_called_once()

        consulta = self.cursor.execute.call_args.args[0]
        self.assertIn("FOR UPDATE SKIP LOCKED", consulta)
        self.assertIn("publicado_en IS NULL", consulta)

    def test_publicacion_exitosa(self):
        self.eventbridge.put_events.return_value = {
            "FailedEntryCount": 0,
            "Entries": [{"EventId": "aws-event-123"}],
        }

        with (
            patch.dict(
                modulo.os.environ,
                {"EVENT_BUS_ARN": "arn:aws:events:us-east-1:123:event-bus/test"},
            ),
            patch.object(
                modulo, "marcar_publicado", return_value=True
            ) as marcar,
            patch.object(modulo, "reprogramar") as reprogramar,
        ):
            resultado = modulo.publicar_pendiente(
                self.conexion, self.eventbridge, self.fila
            )

        self.assertTrue(resultado)
        marcar.assert_called_once()
        reprogramar.assert_not_called()

        entrada = self.eventbridge.put_events.call_args.kwargs[
            "Entries"
        ][0]

        detalle = json.loads(entrada["Detail"])

        self.assertEqual(detalle["event_id"], str(self.event_id))
        self.assertEqual(detalle["servicio_id"], 25)

    def test_fallo_eventbridge_reprograma(self):
        self.eventbridge.put_events.return_value = {
            "FailedEntryCount": 1,
            "Entries": [{"ErrorCode": "InternalFailure"}],
        }

        with (
            patch.dict(
                modulo.os.environ,
                {"EVENT_BUS_ARN": "bus-prueba"},
            ),
            patch.object(modulo, "marcar_publicado") as marcar,
            patch.object(modulo, "reprogramar") as reprogramar,
        ):
            resultado = modulo.publicar_pendiente(
                self.conexion, self.eventbridge, self.fila
            )

        self.assertFalse(resultado)
        marcar.assert_not_called()
        reprogramar.assert_called_once()
        self.conexion.rollback.assert_called()

    def test_reintento_progresivo(self):
        modulo.reprogramar(
            self.conexion,
            self.event_id,
            self.fila[6],
            3,
        )

        parametros = self.cursor.execute.call_args.args[1]
        self.assertEqual(parametros[0], 240)
        self.conexion.commit.assert_called_once()

    def test_sin_pendientes(self):
        with (
            patch.object(
                modulo, "get_connection",
                return_value=self.conexion,
            ),
            patch.object(
                modulo, "reclamar_pendientes",
                return_value=[],
            ),
        ):
            resultado = modulo.dispatch_pending({}, None)

        self.assertEqual(resultado["procesados"], 0)
        self.assertEqual(resultado["fallidos"], 0)
        self.conexion.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
