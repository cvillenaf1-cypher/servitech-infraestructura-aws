"""Guardas del despliegue manual; nunca publicar valores del plan."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys


OPTIONAL_VARIABLES = {
    "database_app_secret_kms_key_arn", "database_storage_kms_key_arn",
    "create_database_storage_kms_key", "lambda4_reserved_concurrency",
    "log_retention_days", "operational_alarm_actions", "sms_relevant_states",
    "backup_configuration", "backup_copy", "frontend_domain", "api_gateway_logging",
}


class ReleaseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def validate_database_app_secret_arn(value, account_id, region, workspace):
    """Validar el ARN del secreto sin imprimir ni transformar su valor."""
    require(
        value == value.strip(),
        "DATABASE_APP_SECRET_ARN contiene espacios en blanco al inicio o al final; vuelve a guardar el secreto sin espacios.",
    )
    pattern = (
        r"^arn:[^:]+:secretsmanager:"
        + re.escape(region)
        + ":"
        + re.escape(account_id)
        + r":secret:servitech-"
        + re.escape(workspace)
        + r"[-/].+-[A-Za-z0-9]{6}$"
    )
    require(
        re.fullmatch(pattern, value) is not None,
        "DATABASE_APP_SECRET_ARN no cumple el formato requerido para la cuenta, región y ambiente seleccionados.",
    )


def release_branch():
    branch = {"dev": "development", "prod": "main"}.get(os.environ["TF_WORKSPACE"])
    require(branch is not None and os.environ["GITHUB_REF"] == f"refs/heads/{branch}",
            "DEV exige development y PROD exige main; default esta bloqueado.")
    return branch


def prepare():
    env = os.environ
    workspace = env["TF_WORKSPACE"]
    release_branch()
    require(env["TF_OPERATION"] in {"plan", "apply"}, "Operacion no admitida.")
    expected_environment = f"{workspace}-plan" if env["TF_OPERATION"] == "plan" else workspace
    require(env.get("OIDC_ENVIRONMENT") == expected_environment,
            "El Environment OIDC debe corresponder al workspace y a la operacion: dev-plan/prod-plan o dev/prod.")
    require(env.get("DEPLOYMENT_READY") == "true",
            "Falta confirmar inventario de estados y aprovisionamiento administrativo (DEPLOYMENT_READY).")
    require(re.fullmatch(r"[0-9]{12}", env.get("AWS_ACCOUNT_ID", "")),
            "Falta AWS_ACCOUNT_ID de la cuenta principal.")
    role = env.get("AWS_ROLE_ARN", "")
    require(re.fullmatch(r"arn:[^:]+:iam::" + env["AWS_ACCOUNT_ID"] + r":role/.+", role),
            "El rol OIDC de esta operacion debe pertenecer a la cuenta principal.")
    require(env.get("AWS_REGION") and env.get("TF_STATE_BUCKET")
            and env.get("DATABASE_APP_SECRET_ARN"), "Faltan variables o secretos del ambiente.")
    validate_database_app_secret_arn(
        env["DATABASE_APP_SECRET_ARN"], env["AWS_ACCOUNT_ID"], env["AWS_REGION"], workspace
    )
    if env["TF_OPERATION"] == "apply":
        require(re.fullmatch(r"[0-9a-f]{40}", env.get("REVIEWED_COMMIT", ""))
                and env["REVIEWED_COMMIT"] == env["GITHUB_SHA"],
                "El commit actual debe coincidir exactamente con el SHA revisado.")
        require(re.fullmatch(r"[0-9a-f]{64}", env.get("REVIEWED_DIGEST", "")),
                "Falta la huella SHA256 del plan revisado.")
    try:
        config = json.loads(env.get("TF_CONFIG_JSON") or "{}")
    except (TypeError, ValueError):
        raise ReleaseError("TF_CONFIG_JSON debe contener un objeto JSON válido.") from None
    require(isinstance(config, dict),
            "TF_CONFIG_JSON debe contener un objeto JSON, no una lista ni un valor escalar.")
    require(not config.keys() - OPTIONAL_VARIABLES,
            "TF_CONFIG_JSON contiene variables no admitidas; no puede sobrescribir cuenta, secreto, stage o proyecto.")
    logging = config.get("api_gateway_logging", {})
    require(isinstance(logging, dict),
            "TF_CONFIG_JSON.api_gateway_logging debe ser un objeto.")
    require(not logging.keys() - {"existing_cloudwatch_role_arn"},
            "TF_CONFIG_JSON.api_gateway_logging contiene claves no admitidas.")
    require(workspace != "prod" or logging.get("existing_cloudwatch_role_arn"),
            "PROD necesita el rol de logs regionales previamente configurado por DEV.")
    config["api_gateway_logging"] = dict(logging, manage_regional_account=workspace == "dev")
    config.update(primary_account_id=env["AWS_ACCOUNT_ID"], aws_region=env["AWS_REGION"],
                  database_app_secret_arn=env["DATABASE_APP_SECRET_ARN"])
    path = Path(env["TF_CONFIG_FILE"])
    path.write_text(json.dumps(config, sort_keys=True), encoding="utf-8")
    path.chmod(0o600)


def review(verify=False):
    env = os.environ
    plan = json.loads(Path(env["TF_PLAN_JSON"]).read_text(encoding="utf-8"))
    require(plan.get("errored") is not True, "El plan contiene errores.")
    # Timestamp y metadatos STS cambian entre ejecuciones/roles de plan y apply.
    # Este root usa solo account_id de aws_caller_identity. Nunca se normalizan
    # atributos de recursos administrados, politicas ni la cuenta de identidad.
    plan.pop("timestamp", None)
    normalize_identity(plan)
    payload = dict(commit=env["GITHUB_SHA"], workspace=env["TF_WORKSPACE"],
                   bucket=env["TF_STATE_BUCKET"], account=env["AWS_ACCOUNT_ID"],
                   region=env["AWS_REGION"], plan=plan)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if verify:
        require(env.get("REVIEWED_COMMIT") == env["GITHUB_SHA"]
                and hmac.compare_digest(digest, env.get("REVIEWED_DIGEST", "")),
                "El plan ha cambiado: ejecutar plan y repetir la revision antes de apply.")
    lines = [f"Commit: `{env['GITHUB_SHA']}`. Ambiente: `{env['TF_WORKSPACE']}`.",
             f"Huella de la revisión JSON privada: `{digest}`."]
    if not verify:
        release_branch()
        private = Path(env["TF_PRIVATE_DIR"])
        with Path(env["TF_PLAN_FILE"]).open("rb") as stream:
            binary_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if env["TF_OPERATION"] == "apply":
            require(env["GITHUB_SHA"] == env["REVIEWED_COMMIT"]
                    and hmac.compare_digest(env["REVIEWED_DIGEST"], binary_digest),
                    "SHA256 del binario o commit revisado diferente.")
            require((private / "review.sha256").read_text() == digest,
                    "La revision JSON no coincide con la del PLAN autenticado.")
            run_id = env["REVIEWED_RUN_ID"]
        else:
            (private / "review.sha256").write_text(digest)
            run_id = env["GITHUB_RUN_ID"]
        lines.extend([f"SHA256 del plan binario: `{binary_digest}`.", f"Run ID de PLAN: `{run_id}`."])
    lines.extend(["",
                  "Solo tipos, nombres estaticos y acciones; sin valores ni indices.", ""])
    allowed_actions = {"no-op", "create", "read", "update", "delete", "forget"}
    for change in plan.get("resource_changes", []):
        actions = change["change"]["actions"]
        require(set(actions) <= allowed_actions, "Accion de Terraform no reconocida.")
        if actions != ["no-op"]:
            label = f"{change['type']}.{change['name']}"
            require(re.fullmatch(r"[A-Za-z0-9_.-]+", label), "Identificador no publicable.")
            lines.append(f"- `{label}`: {', '.join(actions)}")
    lines.extend(["", "Revisar tambien los valores del plan por acceso administrativo privado.",
                  "Apply exige el commit, SHA256 binario y run ID revisados del mismo ambiente.", ""])
    with Path(env["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write("\n".join(lines))
    print("Plan privado comprobado; huellas disponibles en el resumen.")


def normalize_identity(node):
    if isinstance(node, dict):
        if node.get("mode") == "data" and node.get("type") == "aws_caller_identity":
            candidates = [node.get("values")]
            change = node.get("change", {})
            candidates.extend([change.get("before"), change.get("after")])
            for values in candidates:
                if isinstance(values, dict):
                    values.pop("arn", None)
                    values.pop("user_id", None)
        for value in node.values():
            normalize_identity(value)
    elif isinstance(node, list):
        for value in node:
            normalize_identity(value)


if __name__ == "__main__":
    try:
        {"prepare": prepare, "review": review, "verify": lambda: review(verify=True)}[sys.argv[1]]()
    except ReleaseError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OSError):
        # No imprimir excepciones: pueden incluir valores de TF_CONFIG_JSON/plan.
        print("Validacion de despliegue fallida; revisar rama, revision, huella y configuracion del ambiente por un canal privado.", file=sys.stderr)
        sys.exit(1)
