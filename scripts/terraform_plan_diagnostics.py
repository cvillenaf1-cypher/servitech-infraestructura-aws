"""Diagnóstico público de terraform plan. Ningún campo de texto libre es publicable."""

import gzip
import json
import re
import shutil
import sys
from functools import lru_cache
from pathlib import Path


ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\x5c)|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
# Nombres públicos del SDK y operaciones habituales, incluso sin modelos locales de AWS CLI.
OPERATIONS = {
    "ACM": "DescribeCertificate ListCertificates ListTagsForCertificate",
    "API Gateway": "GET GetAccount GetRestApi GetResource GetStage GetMethod GetIntegration GetAuthorizer GetDeployment",
    "ApiGatewayV2": "GET GetApi GetStage GetIntegration",
    "AppSync": "GetGraphqlApi GetResolver GetDataSource",
    "Backup": "GetBackupPlan GetBackupSelection DescribeBackupVault GetBackupVaultAccessPolicy",
    "CloudFront": "GetDistribution GetDistributionConfig GetCachePolicy GetOriginAccessControl DescribeFunction ListTagsForResource",
    "CloudWatch": "DescribeAlarms ListTagsForResource",
    "CloudWatch Logs": "DescribeLogGroups DescribeMetricFilters DescribeResourcePolicies GetDelivery",
    "Cognito Identity Provider": "DescribeUserPool DescribeUserPoolClient GetGroup",
    "DynamoDB": "DescribeTable DescribeTimeToLive GetItem PutItem",
    "EC2": "DescribeInstances DescribeVpcs DescribeSubnets DescribeSecurityGroups DescribeSecurityGroupRules DescribeRouteTables DescribeVpcEndpoints",
    "EventBridge": "DescribeEventBus DescribeRule ListTargetsByRule",
    "IAM": "GetRole GetRolePolicy GetPolicy GetPolicyVersion ListAttachedRolePolicies PassRole",
    "KMS": "DescribeKey GetKeyPolicy GetKeyRotationStatus ListAliases ListResourceTags Decrypt",
    "Lambda": "GetFunction GetPolicy GetFunctionConfiguration GetFunctionEventInvokeConfig",
    "RDS": "DescribeDBInstances DescribeDBSubnetGroups DescribeDBProxies DescribeDBProxyTargets ListTagsForResource",
    "Route 53": "GetHostedZone ListHostedZones ListResourceRecordSets",
    "S3": "HeadBucket HeadObject GetObject GetBucketLocation GetBucketPolicy GetBucketVersioning ListBucket ListObjectsV2",
    "Scheduler": "GetSchedule GetScheduleGroup",
    "Secrets Manager": "GetSecretValue DescribeSecret ListSecretVersionIds",
    "SNS": "GetTopicAttributes",
    "SQS": "GetQueueAttributes GetQueueUrl",
    "STS": "GetCallerIdentity AssumeRole AssumeRoleWithWebIdentity",
    "WAFV2": "GetWebACL GetWebACLForResource GetLoggingConfiguration",
}
ALIASES = {service.replace(" ", "").lower(): service for service in OPERATIONS}
ALIASES.update({"logs": "CloudWatch Logs", "events": "EventBridge", "cognito-idp": "Cognito Identity Provider"})
SERVICE_PATTERN = "|".join(sorted(map(re.escape, OPERATIONS.keys() | ALIASES.keys()), key=len, reverse=True))
CLI_NAMES = {"CloudWatch Logs": "logs", "EventBridge": "events", "Cognito Identity Provider": "cognito-idp"}
CODES = frozenset("""
    AccessDenied AccessDeniedException UnauthorizedOperation Client.UnauthorizedOperation
    AuthorizationError InvalidClientTokenId ExpiredToken ExpiredTokenException SignatureDoesNotMatch
    NoSuchEntity NoSuchBucket NoSuchKey NotFound ResourceNotFoundException ValidationError
    ValidationException Throttling ThrottlingException RequestLimitExceeded TooManyRequestsException
    InvalidVpcID.NotFound InvalidSubnetID.NotFound InvalidGroup.NotFound InvalidInstanceID.NotFound
    DBInstanceNotFound DBInstanceNotFoundFault KMSInvalidStateException NotFoundException
    NoSuchDistribution ForbiddenException BadRequestException InvalidParameterException
    InvalidParameterValue InvalidParameterCombination InvalidParameterValueException
    ConditionalCheckFailedException InternalError InternalFailure ServiceUnavailable
""".split())


@lru_cache(maxsize=len(OPERATIONS))
def aws_vocabulary(service):
    """Ampliar los catálogos con datos del AWS CLI v2 del runner, sin invocarlo ni usar la red."""
    operations = set(OPERATIONS[service].split())
    codes = set(CODES)
    aws = shutil.which("aws")
    if aws:
        data = Path(aws).resolve().parent / "awscli" / "botocore" / "data"
        name = CLI_NAMES.get(service, service.replace(" ", "").lower())
        for path in sorted((data / name).glob("*/service-2.json*"), reverse=True):
            if path.name not in ("service-2.json", "service-2.json.gz"):
                continue
            opener = gzip.open if path.suffix == ".gz" else open
            try:
                with opener(path, "rt", encoding="utf-8") as f:
                    model = json.load(f)
                operations.update(model["operations"])
                for shape, spec in model["shapes"].items():
                    if spec.get("exception"):
                        codes.add(spec.get("error", {}).get("code", shape))
                break
            except (OSError, ValueError, KeyError):
                continue
    return operations, codes


RULES = (
    (r"not authorized|access.?denied|unauthorizedoperation|explicit deny|identity-based policy", "IAM: permiso denegado"),
    (r"credential|invalidclienttokenid|expiredtoken|signaturedoesnotmatch", "AWS: autenticacion o sesion"),
    (r"state lock|ConditionalCheckFailedException", "Backend: bloqueo del estado"),
    (r"\bbackend\b|remote state|state snapshot|load state|save state|refreshing state|existing workspaces", "Backend: acceso o configuracion del estado"),
    (r"operation error|api error|aws provider", "Proveedor AWS: fallo de API"),
    (r"plugin did not respond|failed to load plugin|plugin crashed|rpc error|panic:|fatal error:", "Ejecucion: fallo interno de Terraform o del plugin"),
    (r"deadline exceeded|timed? ?out|connection refused|no such host", "Conexion: timeout, DNS o servicio inaccesible"),
    (r"prevent_destroy|instance cannot be destroyed", "Lifecycle: prevent_destroy impide destruir o reemplazar"),
    (r"resource precondition failed|resource postcondition failed|check block assertion failed", "Terraform: condicion del recurso incumplida"),
    (r"no matching .+ found|empty result", "Proveedor: consulta sin resultados"),
)
TF_MESSAGES = (
    "Invalid index", "Unsupported attribute", "Invalid value for input variable", "Missing required argument",
    "Unsupported argument", "Reference to undeclared resource", "Invalid function argument", "Error in function call",
    "Invalid for_each argument", "Invalid count argument", "Inconsistent conditional result types",
    "Invalid provider configuration", "Provider produced invalid plan", "Inconsistent dependency lock file",
    "Cycle:", "Invalid reference", "Invalid expression", "Unsupported block type", "Missing resource instance key",
    "Invalid combination of arguments", "Conflicting configuration arguments", "Invalid Attribute Value",
    "Failed to read variables file", "Invalid value for variable", "Insufficient feature blocks",
)
STAGES = {"version": "inicio", "refresh_start": "lectura de estado", "refresh_complete": "lectura de estado",
          "planned_change": "calculo de cambios", "change_summary": "resumen de cambios"}
ERROR_EVENTS = {"apply_errored", "provision_errored", "refresh_errored", "ephemeral_op_errored"}
EVENT_TYPES = ERROR_EVENTS | STAGES.keys() | {
    "diagnostic", "log", "outputs", "resource_drift", "apply_start", "apply_progress", "apply_complete",
    "provision_start", "provision_progress", "provision_complete", "refresh_progress", "test_status",
}


def aws_fields(text):
    fields = []
    codes = set(CODES)
    # Formato de lectura del proveedor anterior al SDK v2, por ejemplo
    # "reading RDS DB Instance ... when calling the DescribeDBInstances operation".
    reading = re.search(rf"\b(?:reading|listing|describing|getting)\s+(?:AWS\s+)?({SERVICE_PATTERN})\b", text, re.I | re.ASCII)
    if reading:
        service = ALIASES[reading[1].replace(" ", "").lower()]
        fields.append("Servicio: " + service)
        operations, service_codes = aws_vocabulary(service)
        codes.update(service_codes)
        call = re.search(r"\b(?:when calling (?:the )?|error calling )(\w+)", text, re.I | re.ASCII)
        if call and call[1] in operations:
            fields.append("Operacion: " + call[1])
    # SDK v2 (operation error SERVICE: OP, ...), y accion requerida en una denegacion IAM.
    for pattern, label in (
        (r"\boperation error ([\w -]+?)\s*:\s*([\w-]+)", "Operacion"),
        (r"\b(?:perform|action)\s*:?\s*[\"']?([\w-]+):([\w-]+)", "Accion IAM"),
    ):
        for match in re.finditer(pattern, text, re.I | re.ASCII):
            service = ALIASES.get(match[1].replace(" ", "").lower())
            if service:
                operations, service_codes = aws_vocabulary(service)
                codes.update(service_codes)
                fields.append("Servicio: " + service)
                if match[2] in operations:
                    fields.append(f"{label}: {match[2]}")
                else:
                    fields.append(label + ": no catalogada")
    for token in re.findall(r"(?<![\w.-])[A-Za-z][A-Za-z0-9.-]*", text):
        if token.rstrip(".") in codes:
            fields.append("Codigo AWS: " + token.rstrip("."))
    for status in re.findall(r"\b(?:status\s*code|http(?:\s+status)?)\s*[:=]?\s*([45][0-9]{2})\b", text, re.I):
        fields.append("HTTP " + status)
    return fields


def config_context(directory):
    """Usar solo nombres estáticos declarados en la configuración de este root."""
    declarations = {}
    addresses = set()
    variable_declarations = {}
    for path in directory.glob("*.tf"):
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.tf", path.name):
            continue
        declarations[path.name] = {}
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = re.fullmatch(r'\s*(resource|data)\s+"([\w-]+)"\s+"([\w-]+)"\s*\{\s*', line, re.ASCII)
            if match:
                address = ("data." if match[1] == "data" else "") + f"{match[2]}.{match[3]}"
                addresses.add(address)
                declarations[path.name][number] = address
            variable = re.fullmatch(r'\s*variable\s+"([A-Za-z_][A-Za-z0-9_-]*)"\s*\{\s*', line, re.ASCII)
            if variable:
                variable_declarations[variable[1]] = (path.name, number)
    return declarations, addresses, variable_declarations


def mapping(value):
    return value if isinstance(value, dict) else {}


def context(event, diag, declarations, addresses, variable_declarations, text):
    fields = []
    source = mapping(diag.get("range"))
    filename = source.get("filename")
    if isinstance(filename, str):
        filename = filename.removeprefix("./")
    line = mapping(source.get("start")).get("line")
    resource = mapping(event.get("hook")).get("resource") or event.get("resource")
    address = diag.get("address") or mapping(resource).get("addr")
    if isinstance(filename, str) and filename in declarations and type(line) is int and 0 < line < 1_000_000:
        fields.append(f"{filename}:{line}")
        address = address or declarations[filename].get(line)
    if not address:
        match = re.search(r"\b(?:with|Resource)\s+((?:data\.)?[\w-]+\.[\w-]+)(?=[\s,\[])", text)
        address = match[1] if match else None
    if isinstance(address, str):
        base = address.partition("[")[0]
        if base in addresses:
            fields.append("Recurso: " + base)

    # El detalle puede mencionar var.nombre; solo se publica si ese nombre
    # existe como declaración estática en este root Terraform.
    seen_variables = set()
    for match in re.finditer(r"\bvar\.([A-Za-z_][A-Za-z0-9_-]*)\b", text, re.ASCII):
        name = match[1]
        if name in variable_declarations and name not in seen_variables:
            seen_variables.add(name)
            variable_file, variable_line = variable_declarations[name]
            fields.append("Variable: " + name)
            fields.append(f"Declaracion de variable: {variable_file}:{variable_line}")
    return fields


def records(stream):
    """NDJSON, objetos JSON formateados y bloques de texto multilínea de stderr."""
    pending = []
    plain = []
    depth = 0
    for raw in stream:
        line = ANSI.sub("", raw).strip()
        if not line:
            continue
        if line.startswith("{") and (not pending or not raw[0].isspace()):
            try:
                event = json.loads(line)
            except ValueError:
                pass
            else:
                # También recupera un evento NDJSON tras un registro truncado.
                if not pending or "@level" in event or "type" in event:
                    if plain or pending:
                        yield " ".join(plain + pending)
                        plain.clear()
                        pending.clear()
                        depth = 0
                    yield event
                    continue
        if not pending and not line.startswith("{"):
            if plain and re.match(r"^[│\s]*Error:", line, re.I):
                yield " ".join(plain)
                plain.clear()
            line = line.removeprefix("│").strip()
            plain.append(line)
            continue
        pending.append(line)
        # Las llaves dentro de cadenas (incluido detail) no delimitan objetos.
        syntax = re.sub(r'"(?:[^"\\]|\\.)*"', "", line)
        depth += syntax.count("{") - syntax.count("}")
        if depth <= 0:
            try:
                event = json.loads("\n".join(pending))
            except ValueError:
                plain.extend(pending)
            else:
                if plain:
                    yield " ".join(plain)
                    plain.clear()
                yield event
            pending.clear()
            depth = 0
    if plain or pending:
        yield " ".join(plain + pending)


def diagnose(streams, directory):
    declarations, addresses, variable_declarations = config_context(directory)
    phase = "sin eventos de progreso"
    seen = set()
    for channel, stream in streams:
        for event in records(stream):
            fields = []
            if isinstance(event, dict):
                kind = event.get("type")
                kind = kind if isinstance(kind, str) and kind in EVENT_TYPES else "tipo no catalogado"
                phase = STAGES.get(kind, phase)
                diag = mapping(event.get("diagnostic"))
                if diag.get("severity") != "error" and event.get("@level") != "error" and kind not in ERROR_EVENTS:
                    continue
                origin = f"Evento JSON: {kind} (error)"
                text = " ".join(s for s in (diag.get("summary"), diag.get("detail"), event.get("@message"))
                                if isinstance(s, str))
                fields = context(event, diag, declarations, addresses, variable_declarations, text)
            elif isinstance(event, str):
                origin = "Texto no estructurado: " + channel
                text = event
            else:
                continue
            text = " ".join(ANSI.sub("", text).split())
            labels = [label for pattern, label in RULES if re.search(pattern, text, re.I)]
            labels.extend(msg for msg in TF_MESSAGES if msg.lower() in text.lower())
            labels.extend(aws_fields(text))
            message = "; ".join(dict.fromkeys([origin, *(labels or ["causa sin clasificar"]), *fields]))
            if message not in seen:
                print(message)
                seen.add(message)
    if not seen:
        print("El proceso termino sin evento de error ni mensaje de ejecucion.")
    print("Ultima fase observada: " + phase + ".")


if __name__ == "__main__":
    with (open(sys.argv[1], encoding="utf-8", errors="replace") as stdout,
          open(sys.argv[2], encoding="utf-8", errors="replace") as stderr):
        diagnose((("stdout", stdout), ("stderr", stderr)), Path.cwd())
