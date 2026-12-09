
import json
import logging
import os

import boto3
import psycopg2
from botocore.config import Config

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

TAMANO_LOTE = 10

CONFIG_EVENTBRIDGE = Config(
    connect_timeout=3,
    read_timeout=6,
    retries={"max_attempts": 2},
)


def get_connection():
    region = os.environ["AWS_REGION"]
    host = os.environ["DB_HOST"]
    port = int(os.environ["DB_PORT"])
    usuario = os.environ["DB_USER"]

    token = boto3.client(
        "rds", region_name=region
    ).generate_db_auth_token(
        DBHostname=host,
        Port=port,
        DBUsername=usuario,
        Region=region,
    )

    return psycopg2.connect(
        host=host,
        port=port,
        dbname=os.environ["DB_NAME"],
        user=usuario,
        password=token,
        sslmode="verify-full",
        sslrootcert="/var/task/amazon-trust-roots.pem",
        connect_timeout=5,
    )


def reclamar_pendientes(connection):
    # SKIP LOCKED evita que dos trabajadores
    # reserven simultaneamente la misma fila.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH pendientes AS (
                SELECT event_id
                FROM public.servicio_outbox
                WHERE publicado_en IS NULL
                  AND disponible_desde <= CURRENT_TIMESTAMP
                ORDER BY disponible_desde, creado_en, event_id
                LIMIT %s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE public.servicio_outbox AS o
            SET intentos = o.intentos + 1,
                disponible_desde =
                    CURRENT_TIMESTAMP + INTERVAL '3 minutes'
            FROM pendientes AS p
            WHERE o.event_id = p.event_id
            RETURNING
                o.event_id,
                o.servicio_id,
                o.version,
                o.cliente_sub,
                o.estado,
                o.telefono_verificado_e164,
                o.disponible_desde,
                o.intentos;
            """,
            (TAMANO_LOTE,),
        )
        filas = cursor.fetchall()

    connection.commit()
    return filas


def marcar_publicado(connection, event_id, reservado_hasta):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE public.servicio_outbox
            SET publicado_en = CURRENT_TIMESTAMP
            WHERE event_id = %s
              AND publicado_en IS NULL
              AND disponible_desde = %s;
            """,
            (event_id, reservado_hasta),
        )
        actualizado = cursor.rowcount == 1

    connection.commit()
    return actualizado


def reprogramar(connection, event_id, reservado_hasta, intentos):
    # Espera progresiva de 1 a 60 minutos.
    segundos = min(
        60 * (2 ** min(max(intentos - 1, 0), 6)),
        3600,
    )

    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE public.servicio_outbox
            SET disponible_desde =
                CURRENT_TIMESTAMP + (%s * INTERVAL '1 second')
            WHERE event_id = %s
              AND publicado_en IS NULL
              AND disponible_desde = %s;
            """,
            (segundos, event_id, reservado_hasta),
        )

    connection.commit()


def publicar_pendiente(connection, cliente_eventbridge, fila):
    (
        event_id,
        servicio_id,
        version,
        cliente_sub,
        estado,
        telefono,
        reservado_hasta,
        intentos,
    ) = fila

    detalle = {
        "event_id": str(event_id),
        "servicio_id": servicio_id,
        "version": int(version),
        "cliente_sub": cliente_sub,
        "estado": estado,
        "telefono_verificado_e164": telefono,
    }

    try:
        respuesta = cliente_eventbridge.put_events(
            Entries=[{
                "Source": "servitech.servicios",
                "DetailType": "ServicioEstadoActualizado",
                "Detail": json.dumps(detalle),
                "EventBusName": os.environ["EVENT_BUS_ARN"],
            }]
        )

        entradas = respuesta.get("Entries", [])

        if (
            respuesta.get("FailedEntryCount", 1) != 0
            or len(entradas) != 1
            or not entradas[0].get("EventId")
        ):
            raise RuntimeError(
                "EventBridge no confirmo la publicacion"
            )

        if not marcar_publicado(
            connection, event_id, reservado_hasta
        ):
            raise RuntimeError(
                "No se pudo confirmar la reserva del evento"
            )

        logger.info(
            "Evento publicado correctamente: %s",
            event_id,
        )
        return True

    except Exception:
        connection.rollback()

        reprogramar(
            connection,
            event_id,
            reservado_hasta,
            intentos,
        )

        print(json.dumps({"outbox_failure": 1}))
        return False


def dispatch_pending(event, context):
    connection = get_connection()

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.servicio_outbox WHERE publicado_en IS NULL;")
            pending_count = cursor.fetchone()[0]
        connection.commit()
        print(json.dumps({"outbox_pending": pending_count}))
        pendientes = reclamar_pendientes(connection)

        if not pendientes:
            logger.info("No hay eventos pendientes")
            return {
                "procesados": 0,
                "publicados": 0,
                "fallidos": 0,
            }

        cliente_eventbridge = boto3.client(
            "events",
            config=CONFIG_EVENTBRIDGE,
        )

        publicados = 0

        for fila in pendientes:
            if context is not None and context.get_remaining_time_in_millis() < 15000:
                break  # Las reservas no publicadas vencen autom?ticamente.
            if publicar_pendiente(
                connection, cliente_eventbridge, fila
            ):
                publicados += 1

        return {
            "procesados": len(pendientes),
            "publicados": publicados,
            "fallidos": len(pendientes) - publicados,
        }

    except Exception:
        connection.rollback()
        logger.error("Fallo general al procesar el outbox")
        raise

    finally:
        connection.close()
