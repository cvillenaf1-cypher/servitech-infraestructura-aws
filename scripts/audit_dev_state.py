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


def classify_backend_error(output):
    """Clasifica errores de stdout y stderr sin publicar texto de AWS/Terraform."""
    message = output.decode("utf-8", errors="ignore").lower()
    if any(token in message for token in ("accessdenied", "access denied", "403 forbidden", "status code: 403")):
        if "kms" in message or "decrypt" in message:
            return "Acceso denegado por permisos de descifrado KMS del estado."
        return "Acceso denegado al backend S3; revisar permisos de lectura y bloqueo."
    if any(token in message for token in ("nosuchbucket", "no such bucket", "bucket does not exist")):
        return "El bucket configurado para el estado no existe o no es accesible."
    if any(token in message for token in ("nosuchkey", "no such key", "specified key does not exist")):
        return "No se encontró el objeto de estado esperado en la ruta configurada."
    if any(token in message for token in ("invalid location constraint", "incorrect region", "permanentredirect", "301")):
        return "La región del backend S3 no coincide con la región del bucket."
    if any(token in message for token in ("timeout", "timed out", "connection refused", "could not connect", "no such host")):
        return "No se pudo establecer conexión con el backend remoto."
    if any(token in message for token in ("lockfile", ".tflock", "conditionalrequestconflict")):
        return "Falló el acceso al archivo de bloqueo S3 del estado."
    if "kms" in message or "decrypt" in message:
        return "Falló la operación de cifrado/descifrado KMS del estado."
    return "Falló la inicialización del backend; causa no clasificada (detalle privado omitido)."


def terraform(args, failure, *, capture=True, env=None):
    result = subprocess.run(
        ["terraform", *args],
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=env,
    )
    if result.returncode:
        if args and args[0] == "init":
            diagnostic = classify_backend_error(result.stdout + b"\\n" + result.stderr)
            raise AuditError(f"{failure} {diagnostic}")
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
    configured_workspace = os.environ.get("TF_WORKSPACE")
    if not bucket or not region or configured_workspace not in (None, "dev"):
        raise AuditError("Configuracion del backend o del workspace DEV incompleta.")

    # Igual que deploy-simple.yml: init y selección explícita, sin heredar TF_WORKSPACE.
    terraform_env = os.environ.copy()
    terraform_env.pop("TF_WORKSPACE", None)
    terraform(["init", "-input=false", "-no-color", "-reconfigure", "-lockfile=readonly",
               f"-backend-config=bucket={bucket}", f"-backend-config=region={region}"],
              "No se pudo inicializar el backend DEV.", capture=True, env=terraform_env)
    terraform(["workspace", "select", "dev"], "No se pudo seleccionar el workspace DEV.", env=terraform_env)
    if terraform(["workspace", "show"], "No se pudo consultar el workspace DEV.", env=terraform_env).strip() != b"dev":
        raise AuditError("El workspace activo no es DEV.")
    listing = terraform(["state", "list"], "No se pudo leer el estado DEV.", env=terraform_env)
    # El esquema local proporciona nombres públicos sin depender de qué recursos
    # siguen declarados en el HCL. No contiene valores del estado.
    schema = json.loads(terraform(["providers", "schema", "-json"], "No se pudo leer el esquema del proveedor.", env=terraform_env))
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
