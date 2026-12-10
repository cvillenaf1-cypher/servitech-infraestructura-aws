"""Auditar el workspace dev sin publicar datos de instancias ni mensajes de las CLI."""

import json
import os
import re
import subprocess
import sys
from collections import Counter


REQUIRED_TYPES = (
    "aws_db_instance", "aws_vpc", "aws_subnet", "aws_security_group", "aws_s3_bucket",
    "aws_lambda_function", "aws_api_gateway_rest_api",
)
RDS_STATUSES = frozenset("""
    available backing-up configuring-enhanced-monitoring configuring-iam-database-auth
    configuring-log-exports converting-to-vpc creating delete-precheck deleting failed
    inaccessible-encryption-credentials inaccessible-encryption-credentials-recoverable
    incompatible-create incompatible-network incompatible-option-group incompatible-parameters
    incompatible-restore insufficient-capacity maintenance modifying moving-to-vpc rebooting
    renaming reset-master-credentials resetting-master-credentials restore-error starting
    stopped stopping storage-config-upgrade storage-full storage-initialization storage-optimization
    upgrading
""".split())

# Los índices de for_each pueden contener puntos, corchetes y comillas escapadas.
IDENT = r"[^\W\d][\w-]*"
INDEX = r'(?:\[(?:[0-9]+|"(?:[^"\\\x00-\x1f]|\\.)*")\])?'
ADDRESS = re.compile(rf"(?:module\.{IDENT}{INDEX}\.)*(?P<data>data\.)?(?P<type>{IDENT})\.{IDENT}{INDEX}")


class AuditError(Exception):
    pass


def terraform(args, failure, *, capture=True):
    result = subprocess.run(["terraform", *args], stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    if result.returncode:
        raise AuditError(failure)
    return result.stdout


def state_summary(listing, aws_types):
    total = 0
    counts = Counter()
    for line in listing.decode("utf-8").split("\n"):
        if not line.strip():
            continue
        match = ADDRESS.fullmatch(line.rstrip("\r"))
        if not match:
            raise AuditError("Formato de direccion no reconocido; no se publicaron conteos parciales.")
        if match["data"]:
            continue
        total += 1
        kind = match["type"]
        if kind.startswith("aws_"):
            # Un tipo retirado o desconocido no es texto seguro para el log.
            label = kind if kind in aws_types or kind in REQUIRED_TYPES else "AWS (tipo fuera del esquema instalado)"
            counts[label] += 1

    lines = [f"Total de instancias de recursos administrados: {total}", "Cantidad por tipo AWS:"]
    lines.extend(f"  {kind}: {count}" for kind, count in sorted(counts.items()))
    lines.append("Presencia en el estado:")
    lines.extend(f"  {kind}: {'si' if counts[kind] else 'no'}" for kind in REQUIRED_TYPES)
    return lines


def rds_summary():
    result = subprocess.run([
        "aws", "rds", "describe-db-instances", "--db-instance-identifier", "servitech-dev-postgres",
        "--query", "DBInstances[0].DBInstanceStatus", "--output", "json", "--no-cli-pager", "--color", "off",
    ], capture_output=True)
    if result.returncode:
        if re.match(rb"(?:aws: \[ERROR\]:?\s+)?An error occurred \(DBInstanceNotFound(?:Fault)?\) when calling "
                    rb"the DescribeDBInstances operation:", result.stderr.lstrip()):
            return "RDS: existe=no; estado=no aplica"
        raise AuditError("RDS: existencia y estado no comprobados (fallo de consulta).")
    status = json.loads(result.stdout)
    if not isinstance(status, str) or not status:
        raise AuditError("RDS: existencia y estado no comprobados (respuesta no valida).")
    return "RDS: existe=si; estado=" + (status if status in RDS_STATUSES else "no catalogado")


def audit():
    bucket = os.environ.get("TF_STATE_BUCKET")
    region = os.environ.get("AWS_REGION")
    if not bucket or not region or os.environ.get("TF_WORKSPACE") != "dev":
        raise AuditError("Configuracion del backend o del workspace DEV incompleta.")
    terraform(["init", "-input=false", "-no-color", "-reconfigure", "-lockfile=readonly",
               f"-backend-config=bucket={bucket}", f"-backend-config=region={region}"],
              "No se pudo inicializar el backend DEV.", capture=False)
    if terraform(["workspace", "show"], "No se pudo consultar el workspace.").strip() != b"dev":
        raise AuditError("El workspace activo no es DEV.")
    listing = terraform(["state", "list"], "No se pudo leer el estado DEV.")
    # El esquema local proporciona nombres públicos sin depender de qué recursos
    # siguen declarados en el HCL. No contiene valores del estado.
    schema = json.loads(terraform(["providers", "schema", "-json"], "No se pudo leer el esquema del proveedor."))
    aws_types = schema["provider_schemas"]["registry.terraform.io/hashicorp/aws"]["resource_schemas"]
    if not isinstance(aws_types, dict):
        raise AuditError("Esquema del proveedor AWS no valido.")
    print("\n".join(state_summary(listing, aws_types)))
    print(rds_summary())


def main():
    try:
        audit()
    except AuditError as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError):
        # Las excepciones de procesos y de decodificación pueden contener datos privados.
        print("Auditoria no completada; no se publica la salida privada.", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
