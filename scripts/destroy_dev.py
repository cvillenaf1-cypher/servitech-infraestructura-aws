#!/usr/bin/env python3
"""Preparacion y transferencia autenticada de planes de destruccion DEV."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ENV = os.environ
SHARED = {
    "aws_api_gateway_account.regional_logs[0]",
    "aws_iam_role.regional_api_logs[0]",
    "aws_iam_role_policy_attachment.regional_api_logs[0]",
}
LEGACY = {
    "aws_api_gateway_account.logs",
    "aws_iam_role.api_logs",
    "aws_iam_role_policy_attachment.api_logs",
}
PLAN_NAME = "destroy.tfplan"
PACKAGE_NAME = "destroy-package.zip"


class DestroyError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise DestroyError(message)


def private():
    return Path(ENV["TF_PRIVATE_DIR"])


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def state_addresses():
    path = private() / "state-list.txt"
    require(path.is_file(), "No se encontro el inventario privado del estado DEV.")
    return sorted(x.strip() for x in path.read_text(encoding="utf-8").splitlines() if x.strip())


def state_digest(addresses):
    return hashlib.sha256(("\n".join(addresses) + "\n").encode()).hexdigest()


def terraform_version():
    result = subprocess.run(["terraform", "version", "-json"], capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo comprobar la version de Terraform.")
    return json.loads(result.stdout)["terraform_version"]


def replace_once(path, pattern, replacement, expected=1):
    file = Path(path)
    source = file.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, replacement, source, flags=re.MULTILINE)
    require(count == expected, f"Configuracion inesperada en {file}: coincidencias {count}, esperadas {expected}.")
    file.write_text(updated, encoding="utf-8")


def remove_resource_block(source, resource_type, resource_name):
    pattern = re.compile(
        rf'(?m)^resource "{re.escape(resource_type)}" "{re.escape(resource_name)}" \{{'
    )
    match = pattern.search(source)
    require(match is not None, f"No se encontro resource {resource_type}.{resource_name}.")
    start = match.start()
    brace = source.find("{", match.start())
    depth = 0
    quoted = False
    escaped = False
    line_comment = False
    block_comment = False
    index = brace
    while index < len(source):
        char = source[index]
        nxt = source[index + 1] if index + 1 < len(source) else ""
        if line_comment:
            if char == "\n":
                line_comment = False
        elif block_comment:
            if char == "*" and nxt == "/":
                block_comment = False
                index += 1
        elif quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == "/" and nxt == "/":
            line_comment = True
            index += 1
        elif char == "#":
            line_comment = True
        elif char == "/" and nxt == "*":
            block_comment = True
            index += 1
        elif char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = index + 1
                while end < len(source) and source[end] in "\r\n":
                    end += 1
                return source[:start] + source[end:]
        index += 1
    raise DestroyError(f"Bloque Terraform sin cerrar: {resource_type}.{resource_name}.")


def prepare_config():
    root = Path("terraform")
    addresses = state_addresses()
    require(addresses, "El estado DEV esta vacio; no hay recursos administrados para destruir.")
    require(not (set(addresses) & LEGACY),
            "El estado contiene direcciones regionales antiguas. Deben migrarse antes de destruir DEV.")
    account = "aws_api_gateway_account.regional_logs[0]"
    role = "aws_iam_role.regional_api_logs[0]"
    attachment = "aws_iam_role_policy_attachment.regional_api_logs[0]"
    require(account in addresses,
            "El estado DEV no contiene el singleton regional de API Gateway; se bloquea la destruccion por seguridad.")
    require((role in addresses) == (attachment in addresses),
            "El rol regional y su policy attachment no coinciden en el estado; se requiere revision manual.")

    total = 0
    for path in root.rglob("*.tf"):
        source = path.read_text(encoding="utf-8")
        updated, count = re.subn(
            r"(?m)^(\s*prevent_destroy\s*=\s*)true(\s*(?:#.*)?$)",
            r"\1false\2",
            source,
        )
        if count:
            path.write_text(updated, encoding="utf-8")
            total += count
    require(total == 5, f"Se esperaban cinco prevent_destroy; se encontraron {total}.")

    replace_once(root / "database.tf",
                 r"^([ \t]*deletion_protection[ \t]*=[ \t]*)true([ \t]*)$",
                 r"\1false")
    replace_once(root / "database.tf",
                 r"^([ \t]*skip_final_snapshot[ \t]*=[ \t]*)false([ \t]*)$",
                 r"\1true")
    db = root / "database.tf"
    source = db.read_text(encoding="utf-8")
    require("delete_automated_backups" not in source,
            "database.tf ya contiene delete_automated_backups; revisar antes de continuar.")
    source = re.sub(
        r"(?m)^([ \t]*skip_final_snapshot[ \t]*=[ \t]*true[ \t]*)$",
        r"(?m)^([ \t]*skip_final_snapshot[ \t]*=[ \t]*true[ \t]*)$",
        source,
        count=1,
    )
    snapshot_expr = '"' + chr(36) + '{local.name_prefix}-postgres-final"'
    require(source.count(snapshot_expr) == 1, "Identificador del snapshot final RDS inesperado.")
    source = source.replace(snapshot_expr, "null", 1)
    db.write_text(source, encoding="utf-8")

    replace_once(root / "cognito.tf",
                 r'^[ \t]*deletion_protection[ \t]*=[ \t]*"ACTIVE"[ \t]*$',
                 '  deletion_protection = "INACTIVE"')
    for filename in ("frontend.tf", "storage.tf"):
        path = root / filename
        source = path.read_text(encoding="utf-8")
        require("force_destroy" not in source, f"{filename} ya contiene force_destroy; revisar.")
        updated, count = re.subn(
            r'(?m)^(resource "aws_s3_bucket" "[^"]+" \{[ \t]*)$',
            r"\1\n  force_destroy = true",
            source,
        )
        require(count == 1, f"Se esperaba un bucket S3 en {filename}; encontrados: {count}.")
        path.write_text(updated, encoding="utf-8")

    replace_once(root / "backup.tf",
                 r"^[ \t]*force_destroy[ \t]*=[ \t]*false[ \t]*$",
                 "  force_destroy = true")
    for filename in ("backup.tf", "database.tf"):
        replace_once(root / filename,
                     r"^([ \t]*deletion_window_in_days[ \t]*=[ \t]*)30([ \t]*)$",
                     r"^([ \t]*deletion_window_in_days[ \t]*=[ \t]*)30([ \t]*)$",

    monitoring = root / "monitoring.tf"
    source = monitoring.read_text(encoding="utf-8")
    for resource_type, resource_name in (
        ("aws_api_gateway_account", "regional_logs"),
        ("aws_iam_role", "regional_api_logs"),
        ("aws_iam_role_policy_attachment", "regional_api_logs"),
    ):
        source = remove_resource_block(source, resource_type, resource_name)
        source += (
            f"\nremoved {{\n  from = {resource_type}.{resource_name}\n"
            "  lifecycle { destroy = false }\n}\n"
        )
    monitoring.write_text(source, encoding="utf-8")

    api = root / "api.tf"
    source = api.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"(?m)^\s*depends_on\s*=\s*\[aws_api_gateway_account\.regional_logs\]\s*\r?\n",
        "",
        source,
    )
    require(count == 1, "No se encontro la dependencia del singleton regional en api.tf.")
    api.write_text(updated, encoding="utf-8")

    context = {
        "state_addresses": addresses,
        "shared_addresses": sorted(set(addresses) & SHARED),
        "state_sha256": state_digest(addresses),
        "config_sha256": digest(ENV["TF_CONFIG_FILE"]),
    }
    (private() / "context.json").write_text(json.dumps(context, sort_keys=True), encoding="utf-8")
    print("Configuracion temporal de destruccion validada; no se modifican archivos del repositorio.")


def load_context():
    path = private() / "context.json"
    require(path.is_file(), "Falta el contexto privado de destruccion.")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_plan(plan):
    require(plan.get("errored") is not True, "Terraform marco el plan como erroneo.")
    context = load_context()
    expected_state = set(context["state_addresses"])
    shared = set(context["shared_addresses"])
    deletes, forgets, unexpected = set(), set(), []
    for item in plan.get("resource_changes", []):
        if item.get("mode", "managed") != "managed":
            continue
        address = item.get("address", "")
        actions = item.get("change", {}).get("actions", [])
        if actions == ["delete"]:
            deletes.add(address)
        elif actions == ["forget"]:
            forgets.add(address)
        elif actions in (["no-op"], []):
            continue
        else:
            unexpected.append((address, actions))
    require(not unexpected,
            "El plan contiene acciones inesperadas; solo se permiten delete y forget de los recursos regionales preservados.")
    require(deletes == expected_state - shared,
            "Las eliminaciones del plan no coinciden exactamente con los recursos DEV del estado.")
    require(forgets == shared,
            "El plan no conserva exactamente los recursos regionales compartidos.")
    return sorted(deletes), sorted(forgets)


def review():
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    plan_digest = digest(ENV["TF_PLAN_FILE"])
    context = load_context()
    manifest = {
        "commit": ENV["GITHUB_SHA"],
        "run_id": ENV["GITHUB_RUN_ID"],
        "attempt": ENV["GITHUB_RUN_ATTEMPT"],
        "branch": "development",
        "repository": ENV["GITHUB_REPOSITORY"],
        "workspace": "dev",
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "bucket": ENV["TF_STATE_BUCKET"],
        "terraform": terraform_version(),
        "config_sha256": context["config_sha256"],
        "state_sha256": context["state_sha256"],
        "state_addresses": context["state_addresses"],
        "shared_addresses": context["shared_addresses"],
        "delete_addresses": deletes,
        "forget_addresses": forgets,
        "plan_sha256": plan_digest,
    }
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    with Path(ENV["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write("# Plan de destruccion ServiTech DEV\n\n")
        stream.write(f"Commit: {manifest['commit']}  \n")
        stream.write(f"Run ID: {manifest['run_id']}  \n")
        stream.write(f"SHA256 del plan: {plan_digest}\n\n")
        stream.write(f"Recursos DEV que se eliminaran: {len(deletes)}\n\n")
        for address in deletes:
            stream.write(f"- {address}\n")
        stream.write("\n## Recursos regionales que se conservan\n\n")
        for address in forgets:
            stream.write(f"- {address} (se reimportara al estado DEV al terminar)\n")
        stream.write(
            "\n## Impacto irreversible\n\n"
            "- RDS: se elimina sin snapshot final y se eliminan los backups automatizados.\n"
            "- Cognito: se elimina el User Pool y sus usuarios.\n"
            "- S3: se vacian los buckets, incluidas versiones y delete markers.\n"
            "- AWS Backup: se eliminan los recovery points del vault DEV.\n"
            "- Las CMK administradas por DEV se programan para borrado con la ventana minima de 7 dias de AWS.\n"
            "- Se conserva el backend S3 y su objeto de estado; los recursos regionales de API Gateway se reimportan.\n"
            "\nPara continuar, ejecutar destroy con el commit, digest y Run ID anteriores y escribir "
            "DESTROY-DEV-AND-DATA.\n"
        )
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"digest={plan_digest}\ncommit={manifest['commit']}\nrun_id={manifest['run_id']}\n")
    print(f"Plan validado: {len(deletes)} recursos DEV para eliminar.")


def seal():
    archive = private() / PACKAGE_NAME
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
        bundle.write(ENV["TF_PLAN_FILE"], PLAN_NAME)
        bundle.write(private() / "manifest.json", "manifest.json")
    encrypted = private() / "reviewed.enc"
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "seal", str(archive), str(encrypted)])
    require(result.returncode == 0 and encrypted.is_file(), "No se pudo cifrar el plan privado.")


def gh_api(path):
    result = subprocess.run(
        ["gh", "api", f"repos/{ENV['GITHUB_REPOSITORY']}/actions/{path}"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "GitHub no pudo verificar la ejecucion o el artefacto PLAN.")
    return json.loads(result.stdout)


def source():
    run_id = ENV["REVIEWED_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", run_id), "Run ID PLAN no valido.")
    run = gh_api(f"runs/{run_id}")
    require(str(run.get("id")) == run_id, "Run ID de origen diferente.")
    require(run.get("path") == ".github/workflows/destroy-dev.yml", "Workflow de origen diferente.")
    require(run.get("event") == "workflow_dispatch"
            and run.get("display_title") == "Destroy DEV / plan",
            "La ejecucion indicada no es un PLAN de destruccion DEV.")
    require(run.get("head_branch") == "development"
            and run.get("head_sha") == ENV["GITHUB_SHA"] == ENV["REVIEWED_COMMIT"],
            "El PLAN debe pertenecer al mismo commit actual de development.")
    require(run.get("status") == "completed" and run.get("conclusion") == "success",
            "La ejecucion PLAN no termino correctamente.")
    attempt = str(run.get("run_attempt", ""))
    require(re.fullmatch(r"[1-9][0-9]*", attempt), "Intento PLAN no valido.")
    name = f"dev-destroy-plan-{run_id}-{attempt}"
    listing = gh_api(f"runs/{run_id}/artifacts?name={name}")
    artifacts = listing.get("artifacts", [])
    require(listing.get("total_count") == 1 and len(artifacts) == 1,
            "El artefacto cifrado PLAN falta o es ambiguo.")
    artifact = artifacts[0]
    require(artifact.get("name") == name and artifact.get("expired") is False,
            "El artefacto PLAN expiro o su nombre no coincide.")
    expires = datetime.fromisoformat(artifact["expires_at"])
    require(expires > datetime.now(timezone.utc), "El artefacto PLAN expiro.")
    origin = artifact.get("workflow_run")
    if origin:
        require(str(origin.get("id")) == run_id
                and origin.get("head_branch") == "development"
                and origin.get("head_sha") == run.get("head_sha"),
                "El artefacto no corresponde al PLAN verificado.")
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"name={name}\nattempt={attempt}\nartifact_id={artifact['id']}\n")


def restore():
    encrypted = private() / "download" / "reviewed.enc"
    require(encrypted.is_file(), "No se encontro el artefacto cifrado.")
    archive = private() / PACKAGE_NAME
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "restore", str(encrypted), str(archive)])
    require(result.returncode == 0 and archive.is_file(), "No se pudo autenticar el plan cifrado.")
    with zipfile.ZipFile(archive) as bundle:
        require(sorted(bundle.namelist()) == ["destroy.tfplan", "manifest.json"],
                "El paquete contiene archivos inesperados.")
        manifest = json.loads(bundle.read("manifest.json"))
        plan_bytes = bundle.read(PLAN_NAME)
    require(manifest.get("commit") == ENV["REVIEWED_COMMIT"] == ENV["GITHUB_SHA"],
            "El commit del plan no coincide.")
    require(manifest.get("run_id") == ENV["REVIEWED_RUN_ID"],
            "El Run ID del plan no coincide.")
    require(manifest.get("repository") == ENV["GITHUB_REPOSITORY"]
            and manifest.get("branch") == "development"
            and manifest.get("workspace") == "dev",
            "El contexto del plan no corresponde a DEV.")
    require(manifest.get("account") == ENV["AWS_ACCOUNT_ID"]
            and manifest.get("region") == ENV["AWS_REGION"]
            and manifest.get("bucket") == ENV["TF_STATE_BUCKET"],
            "La cuenta, region o backend del plan cambiaron.")
    require(manifest.get("config_sha256") == digest(ENV["TF_CONFIG_FILE"]),
            "La configuracion privada cambio desde el PLAN.")
    require(manifest.get("terraform") == terraform_version(),
            "La version de Terraform cambio desde el PLAN.")
    plan_path = Path(ENV["TF_PLAN_FILE"])
    plan_path.write_bytes(plan_bytes)
    plan_path.chmod(0o600)
    require(digest(plan_path) == ENV["REVIEWED_DIGEST"] == manifest.get("plan_sha256"),
            "La huella SHA256 del plan no coincide.")
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    print("Artefacto PLAN autenticado y vinculado al commit revisado.")


def verify():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    context = load_context()
    require(context["state_sha256"] == manifest.get("state_sha256")
            and context["state_addresses"] == manifest.get("state_addresses"),
            "El estado DEV cambio desde el PLAN; generar un PLAN nuevo.")
    require(context["shared_addresses"] == manifest.get("shared_addresses"),
            "Los recursos regionales compartidos cambiaron desde el PLAN.")
    require(context["config_sha256"] == manifest.get("config_sha256"),
            "La configuracion privada cambio desde el PLAN.")
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    require(deletes == manifest.get("delete_addresses")
            and forgets == manifest.get("forget_addresses"),
            "El contenido del plan restaurado no coincide con el resumen revisado.")
    require(digest(ENV["TF_PLAN_FILE"]) == ENV["REVIEWED_DIGEST"],
            "El binario del plan no coincide con el digest aprobado.")
    print("Plan, estado remoto, configuracion y recursos preservados verificados.")


def state_resources():
    result = subprocess.run(["terraform", "show", "-json"], cwd="terraform",
                            capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo leer el estado DEV para desactivar protecciones.")
    root = json.loads(result.stdout)
    resources = {}

    def walk(module):
        for resource in module.get("resources", []):
            resources[resource.get("address")] = resource.get("values", {})
        for child in module.get("child_modules", []):
            walk(child)

    walk(root.get("values", {}).get("root_module", {}))
    return resources


def disable_protections():
    resources = state_resources()
    rds = resources.get("aws_db_instance.postgres")
    if rds:
        identifier = rds.get("identifier") or rds.get("id")
        require(identifier == "servitech-dev-postgres",
                "El identificador RDS no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "rds", "describe-db-instances", "--db-instance-identifier", identifier,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de RDS.")
        instances = json.loads(result.stdout).get("DBInstances", [])
        require(len(instances) == 1, "No se encontro una unica instancia RDS DEV.")
        if instances[0].get("DeletionProtection"):
            result = subprocess.run(
                ["aws", "rds", "modify-db-instance", "--db-instance-identifier", identifier,
                 "--no-deletion-protection", "--apply-immediately", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado RDS.")
            result = subprocess.run(
                ["aws", "rds", "wait", "db-instance-available", "--db-instance-identifier", identifier,
                 "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "RDS no volvio al estado available tras desactivar la proteccion.")

    pool = resources.get("aws_cognito_user_pool.servitech")
    if pool:
        pool_id = pool.get("id")
        require(pool_id and pool.get("name") == "servitech-dev-usuarios",
                "El User Pool no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "cognito-idp", "describe-user-pool", "--user-pool-id", pool_id,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de Cognito.")
        user_pool = json.loads(result.stdout).get("UserPool", {})
        require(user_pool.get("Name") == "servitech-dev-usuarios",
                "El nombre del User Pool no corresponde a DEV.")
        if user_pool.get("DeletionProtection") == "ACTIVE":
            result = subprocess.run(
                ["aws", "cognito-idp", "update-user-pool", "--user-pool-id", pool_id,
                 "--deletion-protection", "INACTIVE", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado Cognito.")
    print("Protecciones RDS y Cognito desactivadas despues de la aprobacion de GitHub.")


def restore_shared():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    shared = set(manifest.get("shared_addresses", []))
    require("aws_api_gateway_account.regional_logs[0]" in shared,
            "El plan no contenia el singleton regional esperado.")
    result = subprocess.run(
        ["git", "checkout", "--", "terraform/backup.tf", "terraform/cognito.tf",
         "terraform/database.tf", "terraform/frontend.tf", "terraform/storage.tf",
         "terraform/monitoring.tf", "terraform/api.tf"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "No se pudo restaurar la configuracion Terraform original del runner.")

    common = ["-input=false", "-lock-timeout=5m",
              "-var-file=environments/dev.tfvars", f"-var-file={ENV['TF_CONFIG_FILE']}"]

    def import_resource(address, identifier):
        result = subprocess.run(
            ["terraform", "import", *common, address, identifier],
            cwd="terraform", capture_output=True, text=True,
        )
        require(result.returncode == 0, f"No se pudo reimportar el recurso regional {address}.")

    role_name = "servitech-dev-api-logs"
    policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
    if "aws_iam_role.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role.regional_api_logs[0]", role_name)
    if "aws_iam_role_policy_attachment.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role_policy_attachment.regional_api_logs[0]", f"{role_name}/{policy_arn}")
    import_resource("aws_api_gateway_account.regional_logs[0]", ENV["AWS_ACCOUNT_ID"])

    result = subprocess.run(["terraform", "state", "list"], cwd="terraform", capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo verificar el estado DEV despues de reimportar.")
    actual = sorted(x.strip() for x in result.stdout.splitlines() if x.strip())
    require(actual == sorted(shared),
            "El estado DEV final no contiene exactamente los recursos regionales preservados.")
    print("Estado remoto conservado; recursos regionales compartidos reimportados y verificados.")


def main():
    commands = {
        "prepare-config": prepare_config,
        "review": review,
        "seal": seal,
        "source": source,
        "restore": restore,
        "verify": verify,
        "disable-protections": disable_protections,
        "restore-shared": restore_shared,
    }
    require(len(sys.argv) == 2 and sys.argv[1] in commands, "Operacion del helper no valida.")
    commands[sys.argv[1]]()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except DestroyError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, zipfile.BadZipFile):
        print("Fallo una validacion privada del proceso Destroy DEV; no se continua.", file=sys.stderr)
        sys.exit(1)
,
                 '  deletion_protection = "INACTIVE"')
    for filename in ("frontend.tf", "storage.tf"):
        path = root / filename
        source = path.read_text(encoding="utf-8")
        require("force_destroy" not in source, f"{filename} ya contiene force_destroy; revisar.")
        updated, count = re.subn(
            r'(?m)^(resource "aws_s3_bucket" "[^"]+" \{\s*)$',
            r"\1\n  force_destroy = true",
            source,
        )
        require(count == 1, f"Se esperaba un bucket S3 en {filename}; encontrados: {count}.")
        path.write_text(updated, encoding="utf-8")

    replace_once(root / "backup.tf",
                 r"^\s*force_destroy\s*=\s*false\s*$",
                 "  force_destroy = true")
    for filename in ("backup.tf", "database.tf"):
        replace_once(root / filename,
                     r"^(\s*deletion_window_in_days\s*=\s*)30(\s*)$",
                     r"\g<1>7")

    monitoring = root / "monitoring.tf"
    source = monitoring.read_text(encoding="utf-8")
    for resource_type, resource_name in (
        ("aws_api_gateway_account", "regional_logs"),
        ("aws_iam_role", "regional_api_logs"),
        ("aws_iam_role_policy_attachment", "regional_api_logs"),
    ):
        source = remove_resource_block(source, resource_type, resource_name)
        source += (
            f"\nremoved {{\n  from = {resource_type}.{resource_name}\n"
            "  lifecycle { destroy = false }\n}\n"
        )
    monitoring.write_text(source, encoding="utf-8")

    api = root / "api.tf"
    source = api.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"(?m)^\s*depends_on\s*=\s*\[aws_api_gateway_account\.regional_logs\]\s*\r?\n",
        "",
        source,
    )
    require(count == 1, "No se encontro la dependencia del singleton regional en api.tf.")
    api.write_text(updated, encoding="utf-8")

    context = {
        "state_addresses": addresses,
        "shared_addresses": sorted(set(addresses) & SHARED),
        "state_sha256": state_digest(addresses),
        "config_sha256": digest(ENV["TF_CONFIG_FILE"]),
    }
    (private() / "context.json").write_text(json.dumps(context, sort_keys=True), encoding="utf-8")
    print("Configuracion temporal de destruccion validada; no se modifican archivos del repositorio.")


def load_context():
    path = private() / "context.json"
    require(path.is_file(), "Falta el contexto privado de destruccion.")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_plan(plan):
    require(plan.get("errored") is not True, "Terraform marco el plan como erroneo.")
    context = load_context()
    expected_state = set(context["state_addresses"])
    shared = set(context["shared_addresses"])
    deletes, forgets, unexpected = set(), set(), []
    for item in plan.get("resource_changes", []):
        if item.get("mode", "managed") != "managed":
            continue
        address = item.get("address", "")
        actions = item.get("change", {}).get("actions", [])
        if actions == ["delete"]:
            deletes.add(address)
        elif actions == ["forget"]:
            forgets.add(address)
        elif actions in (["no-op"], []):
            continue
        else:
            unexpected.append((address, actions))
    require(not unexpected,
            "El plan contiene acciones inesperadas; solo se permiten delete y forget de los recursos regionales preservados.")
    require(deletes == expected_state - shared,
            "Las eliminaciones del plan no coinciden exactamente con los recursos DEV del estado.")
    require(forgets == shared,
            "El plan no conserva exactamente los recursos regionales compartidos.")
    return sorted(deletes), sorted(forgets)


def review():
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    plan_digest = digest(ENV["TF_PLAN_FILE"])
    context = load_context()
    manifest = {
        "commit": ENV["GITHUB_SHA"],
        "run_id": ENV["GITHUB_RUN_ID"],
        "attempt": ENV["GITHUB_RUN_ATTEMPT"],
        "branch": "development",
        "repository": ENV["GITHUB_REPOSITORY"],
        "workspace": "dev",
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "bucket": ENV["TF_STATE_BUCKET"],
        "terraform": terraform_version(),
        "config_sha256": context["config_sha256"],
        "state_sha256": context["state_sha256"],
        "state_addresses": context["state_addresses"],
        "shared_addresses": context["shared_addresses"],
        "delete_addresses": deletes,
        "forget_addresses": forgets,
        "plan_sha256": plan_digest,
    }
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    with Path(ENV["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write("# Plan de destruccion ServiTech DEV\n\n")
        stream.write(f"Commit: {manifest['commit']}  \n")
        stream.write(f"Run ID: {manifest['run_id']}  \n")
        stream.write(f"SHA256 del plan: {plan_digest}\n\n")
        stream.write(f"Recursos DEV que se eliminaran: {len(deletes)}\n\n")
        for address in deletes:
            stream.write(f"- {address}\n")
        stream.write("\n## Recursos regionales que se conservan\n\n")
        for address in forgets:
            stream.write(f"- {address} (se reimportara al estado DEV al terminar)\n")
        stream.write(
            "\n## Impacto irreversible\n\n"
            "- RDS: se elimina sin snapshot final y se eliminan los backups automatizados.\n"
            "- Cognito: se elimina el User Pool y sus usuarios.\n"
            "- S3: se vacian los buckets, incluidas versiones y delete markers.\n"
            "- AWS Backup: se eliminan los recovery points del vault DEV.\n"
            "- Las CMK administradas por DEV se programan para borrado con la ventana minima de 7 dias de AWS.\n"
            "- Se conserva el backend S3 y su objeto de estado; los recursos regionales de API Gateway se reimportan.\n"
            "\nPara continuar, ejecutar destroy con el commit, digest y Run ID anteriores y escribir "
            "DESTROY-DEV-AND-DATA.\n"
        )
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"digest={plan_digest}\ncommit={manifest['commit']}\nrun_id={manifest['run_id']}\n")
    print(f"Plan validado: {len(deletes)} recursos DEV para eliminar.")


def seal():
    archive = private() / PACKAGE_NAME
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
        bundle.write(ENV["TF_PLAN_FILE"], PLAN_NAME)
        bundle.write(private() / "manifest.json", "manifest.json")
    encrypted = private() / "reviewed.enc"
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "seal", str(archive), str(encrypted)])
    require(result.returncode == 0 and encrypted.is_file(), "No se pudo cifrar el plan privado.")


def gh_api(path):
    result = subprocess.run(
        ["gh", "api", f"repos/{ENV['GITHUB_REPOSITORY']}/actions/{path}"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "GitHub no pudo verificar la ejecucion o el artefacto PLAN.")
    return json.loads(result.stdout)


def source():
    run_id = ENV["REVIEWED_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", run_id), "Run ID PLAN no valido.")
    run = gh_api(f"runs/{run_id}")
    require(str(run.get("id")) == run_id, "Run ID de origen diferente.")
    require(run.get("path") == ".github/workflows/destroy-dev.yml", "Workflow de origen diferente.")
    require(run.get("event") == "workflow_dispatch"
            and run.get("display_title") == "Destroy DEV / plan",
            "La ejecucion indicada no es un PLAN de destruccion DEV.")
    require(run.get("head_branch") == "development"
            and run.get("head_sha") == ENV["GITHUB_SHA"] == ENV["REVIEWED_COMMIT"],
            "El PLAN debe pertenecer al mismo commit actual de development.")
    require(run.get("status") == "completed" and run.get("conclusion") == "success",
            "La ejecucion PLAN no termino correctamente.")
    attempt = str(run.get("run_attempt", ""))
    require(re.fullmatch(r"[1-9][0-9]*", attempt), "Intento PLAN no valido.")
    name = f"dev-destroy-plan-{run_id}-{attempt}"
    listing = gh_api(f"runs/{run_id}/artifacts?name={name}")
    artifacts = listing.get("artifacts", [])
    require(listing.get("total_count") == 1 and len(artifacts) == 1,
            "El artefacto cifrado PLAN falta o es ambiguo.")
    artifact = artifacts[0]
    require(artifact.get("name") == name and artifact.get("expired") is False,
            "El artefacto PLAN expiro o su nombre no coincide.")
    expires = datetime.fromisoformat(artifact["expires_at"])
    require(expires > datetime.now(timezone.utc), "El artefacto PLAN expiro.")
    origin = artifact.get("workflow_run")
    if origin:
        require(str(origin.get("id")) == run_id
                and origin.get("head_branch") == "development"
                and origin.get("head_sha") == run.get("head_sha"),
                "El artefacto no corresponde al PLAN verificado.")
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"name={name}\nattempt={attempt}\nartifact_id={artifact['id']}\n")


def restore():
    encrypted = private() / "download" / "reviewed.enc"
    require(encrypted.is_file(), "No se encontro el artefacto cifrado.")
    archive = private() / PACKAGE_NAME
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "restore", str(encrypted), str(archive)])
    require(result.returncode == 0 and archive.is_file(), "No se pudo autenticar el plan cifrado.")
    with zipfile.ZipFile(archive) as bundle:
        require(sorted(bundle.namelist()) == ["destroy.tfplan", "manifest.json"],
                "El paquete contiene archivos inesperados.")
        manifest = json.loads(bundle.read("manifest.json"))
        plan_bytes = bundle.read(PLAN_NAME)
    require(manifest.get("commit") == ENV["REVIEWED_COMMIT"] == ENV["GITHUB_SHA"],
            "El commit del plan no coincide.")
    require(manifest.get("run_id") == ENV["REVIEWED_RUN_ID"],
            "El Run ID del plan no coincide.")
    require(manifest.get("repository") == ENV["GITHUB_REPOSITORY"]
            and manifest.get("branch") == "development"
            and manifest.get("workspace") == "dev",
            "El contexto del plan no corresponde a DEV.")
    require(manifest.get("account") == ENV["AWS_ACCOUNT_ID"]
            and manifest.get("region") == ENV["AWS_REGION"]
            and manifest.get("bucket") == ENV["TF_STATE_BUCKET"],
            "La cuenta, region o backend del plan cambiaron.")
    require(manifest.get("config_sha256") == digest(ENV["TF_CONFIG_FILE"]),
            "La configuracion privada cambio desde el PLAN.")
    require(manifest.get("terraform") == terraform_version(),
            "La version de Terraform cambio desde el PLAN.")
    plan_path = Path(ENV["TF_PLAN_FILE"])
    plan_path.write_bytes(plan_bytes)
    plan_path.chmod(0o600)
    require(digest(plan_path) == ENV["REVIEWED_DIGEST"] == manifest.get("plan_sha256"),
            "La huella SHA256 del plan no coincide.")
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    print("Artefacto PLAN autenticado y vinculado al commit revisado.")


def verify():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    context = load_context()
    require(context["state_sha256"] == manifest.get("state_sha256")
            and context["state_addresses"] == manifest.get("state_addresses"),
            "El estado DEV cambio desde el PLAN; generar un PLAN nuevo.")
    require(context["shared_addresses"] == manifest.get("shared_addresses"),
            "Los recursos regionales compartidos cambiaron desde el PLAN.")
    require(context["config_sha256"] == manifest.get("config_sha256"),
            "La configuracion privada cambio desde el PLAN.")
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    require(deletes == manifest.get("delete_addresses")
            and forgets == manifest.get("forget_addresses"),
            "El contenido del plan restaurado no coincide con el resumen revisado.")
    require(digest(ENV["TF_PLAN_FILE"]) == ENV["REVIEWED_DIGEST"],
            "El binario del plan no coincide con el digest aprobado.")
    print("Plan, estado remoto, configuracion y recursos preservados verificados.")


def state_resources():
    result = subprocess.run(["terraform", "show", "-json"], cwd="terraform",
                            capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo leer el estado DEV para desactivar protecciones.")
    root = json.loads(result.stdout)
    resources = {}

    def walk(module):
        for resource in module.get("resources", []):
            resources[resource.get("address")] = resource.get("values", {})
        for child in module.get("child_modules", []):
            walk(child)

    walk(root.get("values", {}).get("root_module", {}))
    return resources


def disable_protections():
    resources = state_resources()
    rds = resources.get("aws_db_instance.postgres")
    if rds:
        identifier = rds.get("identifier") or rds.get("id")
        require(identifier == "servitech-dev-postgres",
                "El identificador RDS no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "rds", "describe-db-instances", "--db-instance-identifier", identifier,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de RDS.")
        instances = json.loads(result.stdout).get("DBInstances", [])
        require(len(instances) == 1, "No se encontro una unica instancia RDS DEV.")
        if instances[0].get("DeletionProtection"):
            result = subprocess.run(
                ["aws", "rds", "modify-db-instance", "--db-instance-identifier", identifier,
                 "--no-deletion-protection", "--apply-immediately", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado RDS.")
            result = subprocess.run(
                ["aws", "rds", "wait", "db-instance-available", "--db-instance-identifier", identifier,
                 "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "RDS no volvio al estado available tras desactivar la proteccion.")

    pool = resources.get("aws_cognito_user_pool.servitech")
    if pool:
        pool_id = pool.get("id")
        require(pool_id and pool.get("name") == "servitech-dev-usuarios",
                "El User Pool no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "cognito-idp", "describe-user-pool", "--user-pool-id", pool_id,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de Cognito.")
        user_pool = json.loads(result.stdout).get("UserPool", {})
        require(user_pool.get("Name") == "servitech-dev-usuarios",
                "El nombre del User Pool no corresponde a DEV.")
        if user_pool.get("DeletionProtection") == "ACTIVE":
            result = subprocess.run(
                ["aws", "cognito-idp", "update-user-pool", "--user-pool-id", pool_id,
                 "--deletion-protection", "INACTIVE", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado Cognito.")
    print("Protecciones RDS y Cognito desactivadas despues de la aprobacion de GitHub.")


def restore_shared():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    shared = set(manifest.get("shared_addresses", []))
    require("aws_api_gateway_account.regional_logs[0]" in shared,
            "El plan no contenia el singleton regional esperado.")
    result = subprocess.run(
        ["git", "checkout", "--", "terraform/backup.tf", "terraform/cognito.tf",
         "terraform/database.tf", "terraform/frontend.tf", "terraform/storage.tf",
         "terraform/monitoring.tf", "terraform/api.tf"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "No se pudo restaurar la configuracion Terraform original del runner.")

    common = ["-input=false", "-lock-timeout=5m",
              "-var-file=environments/dev.tfvars", f"-var-file={ENV['TF_CONFIG_FILE']}"]

    def import_resource(address, identifier):
        result = subprocess.run(
            ["terraform", "import", *common, address, identifier],
            cwd="terraform", capture_output=True, text=True,
        )
        require(result.returncode == 0, f"No se pudo reimportar el recurso regional {address}.")

    role_name = "servitech-dev-api-logs"
    policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
    if "aws_iam_role.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role.regional_api_logs[0]", role_name)
    if "aws_iam_role_policy_attachment.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role_policy_attachment.regional_api_logs[0]", f"{role_name}/{policy_arn}")
    import_resource("aws_api_gateway_account.regional_logs[0]", ENV["AWS_ACCOUNT_ID"])

    result = subprocess.run(["terraform", "state", "list"], cwd="terraform", capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo verificar el estado DEV despues de reimportar.")
    actual = sorted(x.strip() for x in result.stdout.splitlines() if x.strip())
    require(actual == sorted(shared),
            "El estado DEV final no contiene exactamente los recursos regionales preservados.")
    print("Estado remoto conservado; recursos regionales compartidos reimportados y verificados.")


def main():
    commands = {
        "prepare-config": prepare_config,
        "review": review,
        "seal": seal,
        "source": source,
        "restore": restore,
        "verify": verify,
        "disable-protections": disable_protections,
        "restore-shared": restore_shared,
    }
    require(len(sys.argv) == 2 and sys.argv[1] in commands, "Operacion del helper no valida.")
    commands[sys.argv[1]]()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except DestroyError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, zipfile.BadZipFile):
        print("Fallo una validacion privada del proceso Destroy DEV; no se continua.", file=sys.stderr)
        sys.exit(1)
,
            r"\1\n  force_destroy = true",
            source,
        )
        require(count == 1, f"Se esperaba un bucket S3 en {filename}; encontrados: {count}.")
        path.write_text(updated, encoding="utf-8")

    replace_once(root / "backup.tf",
                 r"^\s*force_destroy\s*=\s*false\s*$",
                 "  force_destroy = true")
    for filename in ("backup.tf", "database.tf"):
        replace_once(root / filename,
                     r"^(\s*deletion_window_in_days\s*=\s*)30(\s*)$",
                     r"\g<1>7")

    monitoring = root / "monitoring.tf"
    source = monitoring.read_text(encoding="utf-8")
    for resource_type, resource_name in (
        ("aws_api_gateway_account", "regional_logs"),
        ("aws_iam_role", "regional_api_logs"),
        ("aws_iam_role_policy_attachment", "regional_api_logs"),
    ):
        source = remove_resource_block(source, resource_type, resource_name)
        source += (
            f"\nremoved {{\n  from = {resource_type}.{resource_name}\n"
            "  lifecycle { destroy = false }\n}\n"
        )
    monitoring.write_text(source, encoding="utf-8")

    api = root / "api.tf"
    source = api.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"(?m)^\s*depends_on\s*=\s*\[aws_api_gateway_account\.regional_logs\]\s*\r?\n",
        "",
        source,
    )
    require(count == 1, "No se encontro la dependencia del singleton regional en api.tf.")
    api.write_text(updated, encoding="utf-8")

    context = {
        "state_addresses": addresses,
        "shared_addresses": sorted(set(addresses) & SHARED),
        "state_sha256": state_digest(addresses),
        "config_sha256": digest(ENV["TF_CONFIG_FILE"]),
    }
    (private() / "context.json").write_text(json.dumps(context, sort_keys=True), encoding="utf-8")
    print("Configuracion temporal de destruccion validada; no se modifican archivos del repositorio.")


def load_context():
    path = private() / "context.json"
    require(path.is_file(), "Falta el contexto privado de destruccion.")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_plan(plan):
    require(plan.get("errored") is not True, "Terraform marco el plan como erroneo.")
    context = load_context()
    expected_state = set(context["state_addresses"])
    shared = set(context["shared_addresses"])
    deletes, forgets, unexpected = set(), set(), []
    for item in plan.get("resource_changes", []):
        if item.get("mode", "managed") != "managed":
            continue
        address = item.get("address", "")
        actions = item.get("change", {}).get("actions", [])
        if actions == ["delete"]:
            deletes.add(address)
        elif actions == ["forget"]:
            forgets.add(address)
        elif actions in (["no-op"], []):
            continue
        else:
            unexpected.append((address, actions))
    require(not unexpected,
            "El plan contiene acciones inesperadas; solo se permiten delete y forget de los recursos regionales preservados.")
    require(deletes == expected_state - shared,
            "Las eliminaciones del plan no coinciden exactamente con los recursos DEV del estado.")
    require(forgets == shared,
            "El plan no conserva exactamente los recursos regionales compartidos.")
    return sorted(deletes), sorted(forgets)


def review():
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    plan_digest = digest(ENV["TF_PLAN_FILE"])
    context = load_context()
    manifest = {
        "commit": ENV["GITHUB_SHA"],
        "run_id": ENV["GITHUB_RUN_ID"],
        "attempt": ENV["GITHUB_RUN_ATTEMPT"],
        "branch": "development",
        "repository": ENV["GITHUB_REPOSITORY"],
        "workspace": "dev",
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "bucket": ENV["TF_STATE_BUCKET"],
        "terraform": terraform_version(),
        "config_sha256": context["config_sha256"],
        "state_sha256": context["state_sha256"],
        "state_addresses": context["state_addresses"],
        "shared_addresses": context["shared_addresses"],
        "delete_addresses": deletes,
        "forget_addresses": forgets,
        "plan_sha256": plan_digest,
    }
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    with Path(ENV["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write("# Plan de destruccion ServiTech DEV\n\n")
        stream.write(f"Commit: {manifest['commit']}  \n")
        stream.write(f"Run ID: {manifest['run_id']}  \n")
        stream.write(f"SHA256 del plan: {plan_digest}\n\n")
        stream.write(f"Recursos DEV que se eliminaran: {len(deletes)}\n\n")
        for address in deletes:
            stream.write(f"- {address}\n")
        stream.write("\n## Recursos regionales que se conservan\n\n")
        for address in forgets:
            stream.write(f"- {address} (se reimportara al estado DEV al terminar)\n")
        stream.write(
            "\n## Impacto irreversible\n\n"
            "- RDS: se elimina sin snapshot final y se eliminan los backups automatizados.\n"
            "- Cognito: se elimina el User Pool y sus usuarios.\n"
            "- S3: se vacian los buckets, incluidas versiones y delete markers.\n"
            "- AWS Backup: se eliminan los recovery points del vault DEV.\n"
            "- Las CMK administradas por DEV se programan para borrado con la ventana minima de 7 dias de AWS.\n"
            "- Se conserva el backend S3 y su objeto de estado; los recursos regionales de API Gateway se reimportan.\n"
            "\nPara continuar, ejecutar destroy con el commit, digest y Run ID anteriores y escribir "
            "DESTROY-DEV-AND-DATA.\n"
        )
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"digest={plan_digest}\ncommit={manifest['commit']}\nrun_id={manifest['run_id']}\n")
    print(f"Plan validado: {len(deletes)} recursos DEV para eliminar.")


def seal():
    archive = private() / PACKAGE_NAME
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
        bundle.write(ENV["TF_PLAN_FILE"], PLAN_NAME)
        bundle.write(private() / "manifest.json", "manifest.json")
    encrypted = private() / "reviewed.enc"
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "seal", str(archive), str(encrypted)])
    require(result.returncode == 0 and encrypted.is_file(), "No se pudo cifrar el plan privado.")


def gh_api(path):
    result = subprocess.run(
        ["gh", "api", f"repos/{ENV['GITHUB_REPOSITORY']}/actions/{path}"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "GitHub no pudo verificar la ejecucion o el artefacto PLAN.")
    return json.loads(result.stdout)


def source():
    run_id = ENV["REVIEWED_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", run_id), "Run ID PLAN no valido.")
    run = gh_api(f"runs/{run_id}")
    require(str(run.get("id")) == run_id, "Run ID de origen diferente.")
    require(run.get("path") == ".github/workflows/destroy-dev.yml", "Workflow de origen diferente.")
    require(run.get("event") == "workflow_dispatch"
            and run.get("display_title") == "Destroy DEV / plan",
            "La ejecucion indicada no es un PLAN de destruccion DEV.")
    require(run.get("head_branch") == "development"
            and run.get("head_sha") == ENV["GITHUB_SHA"] == ENV["REVIEWED_COMMIT"],
            "El PLAN debe pertenecer al mismo commit actual de development.")
    require(run.get("status") == "completed" and run.get("conclusion") == "success",
            "La ejecucion PLAN no termino correctamente.")
    attempt = str(run.get("run_attempt", ""))
    require(re.fullmatch(r"[1-9][0-9]*", attempt), "Intento PLAN no valido.")
    name = f"dev-destroy-plan-{run_id}-{attempt}"
    listing = gh_api(f"runs/{run_id}/artifacts?name={name}")
    artifacts = listing.get("artifacts", [])
    require(listing.get("total_count") == 1 and len(artifacts) == 1,
            "El artefacto cifrado PLAN falta o es ambiguo.")
    artifact = artifacts[0]
    require(artifact.get("name") == name and artifact.get("expired") is False,
            "El artefacto PLAN expiro o su nombre no coincide.")
    expires = datetime.fromisoformat(artifact["expires_at"])
    require(expires > datetime.now(timezone.utc), "El artefacto PLAN expiro.")
    origin = artifact.get("workflow_run")
    if origin:
        require(str(origin.get("id")) == run_id
                and origin.get("head_branch") == "development"
                and origin.get("head_sha") == run.get("head_sha"),
                "El artefacto no corresponde al PLAN verificado.")
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"name={name}\nattempt={attempt}\nartifact_id={artifact['id']}\n")


def restore():
    encrypted = private() / "download" / "reviewed.enc"
    require(encrypted.is_file(), "No se encontro el artefacto cifrado.")
    archive = private() / PACKAGE_NAME
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "restore", str(encrypted), str(archive)])
    require(result.returncode == 0 and archive.is_file(), "No se pudo autenticar el plan cifrado.")
    with zipfile.ZipFile(archive) as bundle:
        require(sorted(bundle.namelist()) == ["destroy.tfplan", "manifest.json"],
                "El paquete contiene archivos inesperados.")
        manifest = json.loads(bundle.read("manifest.json"))
        plan_bytes = bundle.read(PLAN_NAME)
    require(manifest.get("commit") == ENV["REVIEWED_COMMIT"] == ENV["GITHUB_SHA"],
            "El commit del plan no coincide.")
    require(manifest.get("run_id") == ENV["REVIEWED_RUN_ID"],
            "El Run ID del plan no coincide.")
    require(manifest.get("repository") == ENV["GITHUB_REPOSITORY"]
            and manifest.get("branch") == "development"
            and manifest.get("workspace") == "dev",
            "El contexto del plan no corresponde a DEV.")
    require(manifest.get("account") == ENV["AWS_ACCOUNT_ID"]
            and manifest.get("region") == ENV["AWS_REGION"]
            and manifest.get("bucket") == ENV["TF_STATE_BUCKET"],
            "La cuenta, region o backend del plan cambiaron.")
    require(manifest.get("config_sha256") == digest(ENV["TF_CONFIG_FILE"]),
            "La configuracion privada cambio desde el PLAN.")
    require(manifest.get("terraform") == terraform_version(),
            "La version de Terraform cambio desde el PLAN.")
    plan_path = Path(ENV["TF_PLAN_FILE"])
    plan_path.write_bytes(plan_bytes)
    plan_path.chmod(0o600)
    require(digest(plan_path) == ENV["REVIEWED_DIGEST"] == manifest.get("plan_sha256"),
            "La huella SHA256 del plan no coincide.")
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    print("Artefacto PLAN autenticado y vinculado al commit revisado.")


def verify():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    context = load_context()
    require(context["state_sha256"] == manifest.get("state_sha256")
            and context["state_addresses"] == manifest.get("state_addresses"),
            "El estado DEV cambio desde el PLAN; generar un PLAN nuevo.")
    require(context["shared_addresses"] == manifest.get("shared_addresses"),
            "Los recursos regionales compartidos cambiaron desde el PLAN.")
    require(context["config_sha256"] == manifest.get("config_sha256"),
            "La configuracion privada cambio desde el PLAN.")
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    require(deletes == manifest.get("delete_addresses")
            and forgets == manifest.get("forget_addresses"),
            "El contenido del plan restaurado no coincide con el resumen revisado.")
    require(digest(ENV["TF_PLAN_FILE"]) == ENV["REVIEWED_DIGEST"],
            "El binario del plan no coincide con el digest aprobado.")
    print("Plan, estado remoto, configuracion y recursos preservados verificados.")


def state_resources():
    result = subprocess.run(["terraform", "show", "-json"], cwd="terraform",
                            capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo leer el estado DEV para desactivar protecciones.")
    root = json.loads(result.stdout)
    resources = {}

    def walk(module):
        for resource in module.get("resources", []):
            resources[resource.get("address")] = resource.get("values", {})
        for child in module.get("child_modules", []):
            walk(child)

    walk(root.get("values", {}).get("root_module", {}))
    return resources


def disable_protections():
    resources = state_resources()
    rds = resources.get("aws_db_instance.postgres")
    if rds:
        identifier = rds.get("identifier") or rds.get("id")
        require(identifier == "servitech-dev-postgres",
                "El identificador RDS no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "rds", "describe-db-instances", "--db-instance-identifier", identifier,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de RDS.")
        instances = json.loads(result.stdout).get("DBInstances", [])
        require(len(instances) == 1, "No se encontro una unica instancia RDS DEV.")
        if instances[0].get("DeletionProtection"):
            result = subprocess.run(
                ["aws", "rds", "modify-db-instance", "--db-instance-identifier", identifier,
                 "--no-deletion-protection", "--apply-immediately", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado RDS.")
            result = subprocess.run(
                ["aws", "rds", "wait", "db-instance-available", "--db-instance-identifier", identifier,
                 "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "RDS no volvio al estado available tras desactivar la proteccion.")

    pool = resources.get("aws_cognito_user_pool.servitech")
    if pool:
        pool_id = pool.get("id")
        require(pool_id and pool.get("name") == "servitech-dev-usuarios",
                "El User Pool no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "cognito-idp", "describe-user-pool", "--user-pool-id", pool_id,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de Cognito.")
        user_pool = json.loads(result.stdout).get("UserPool", {})
        require(user_pool.get("Name") == "servitech-dev-usuarios",
                "El nombre del User Pool no corresponde a DEV.")
        if user_pool.get("DeletionProtection") == "ACTIVE":
            result = subprocess.run(
                ["aws", "cognito-idp", "update-user-pool", "--user-pool-id", pool_id,
                 "--deletion-protection", "INACTIVE", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado Cognito.")
    print("Protecciones RDS y Cognito desactivadas despues de la aprobacion de GitHub.")


def restore_shared():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    shared = set(manifest.get("shared_addresses", []))
    require("aws_api_gateway_account.regional_logs[0]" in shared,
            "El plan no contenia el singleton regional esperado.")
    result = subprocess.run(
        ["git", "checkout", "--", "terraform/backup.tf", "terraform/cognito.tf",
         "terraform/database.tf", "terraform/frontend.tf", "terraform/storage.tf",
         "terraform/monitoring.tf", "terraform/api.tf"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "No se pudo restaurar la configuracion Terraform original del runner.")

    common = ["-input=false", "-lock-timeout=5m",
              "-var-file=environments/dev.tfvars", f"-var-file={ENV['TF_CONFIG_FILE']}"]

    def import_resource(address, identifier):
        result = subprocess.run(
            ["terraform", "import", *common, address, identifier],
            cwd="terraform", capture_output=True, text=True,
        )
        require(result.returncode == 0, f"No se pudo reimportar el recurso regional {address}.")

    role_name = "servitech-dev-api-logs"
    policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
    if "aws_iam_role.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role.regional_api_logs[0]", role_name)
    if "aws_iam_role_policy_attachment.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role_policy_attachment.regional_api_logs[0]", f"{role_name}/{policy_arn}")
    import_resource("aws_api_gateway_account.regional_logs[0]", ENV["AWS_ACCOUNT_ID"])

    result = subprocess.run(["terraform", "state", "list"], cwd="terraform", capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo verificar el estado DEV despues de reimportar.")
    actual = sorted(x.strip() for x in result.stdout.splitlines() if x.strip())
    require(actual == sorted(shared),
            "El estado DEV final no contiene exactamente los recursos regionales preservados.")
    print("Estado remoto conservado; recursos regionales compartidos reimportados y verificados.")


def main():
    commands = {
        "prepare-config": prepare_config,
        "review": review,
        "seal": seal,
        "source": source,
        "restore": restore,
        "verify": verify,
        "disable-protections": disable_protections,
        "restore-shared": restore_shared,
    }
    require(len(sys.argv) == 2 and sys.argv[1] in commands, "Operacion del helper no valida.")
    commands[sys.argv[1]]()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except DestroyError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, zipfile.BadZipFile):
        print("Fallo una validacion privada del proceso Destroy DEV; no se continua.", file=sys.stderr)
        sys.exit(1)
,
                 '  deletion_protection = "INACTIVE"')
    for filename in ("frontend.tf", "storage.tf"):
        path = root / filename
        source = path.read_text(encoding="utf-8")
        require("force_destroy" not in source, f"{filename} ya contiene force_destroy; revisar.")
        updated, count = re.subn(
            r'(?m)^(resource "aws_s3_bucket" "[^"]+" \{\s*)$',
            r"\1\n  force_destroy = true",
            source,
        )
        require(count == 1, f"Se esperaba un bucket S3 en {filename}; encontrados: {count}.")
        path.write_text(updated, encoding="utf-8")

    replace_once(root / "backup.tf",
                 r"^\s*force_destroy\s*=\s*false\s*$",
                 "  force_destroy = true")
    for filename in ("backup.tf", "database.tf"):
        replace_once(root / filename,
                     r"^(\s*deletion_window_in_days\s*=\s*)30(\s*)$",
                     r"\g<1>7")

    monitoring = root / "monitoring.tf"
    source = monitoring.read_text(encoding="utf-8")
    for resource_type, resource_name in (
        ("aws_api_gateway_account", "regional_logs"),
        ("aws_iam_role", "regional_api_logs"),
        ("aws_iam_role_policy_attachment", "regional_api_logs"),
    ):
        source = remove_resource_block(source, resource_type, resource_name)
        source += (
            f"\nremoved {{\n  from = {resource_type}.{resource_name}\n"
            "  lifecycle { destroy = false }\n}\n"
        )
    monitoring.write_text(source, encoding="utf-8")

    api = root / "api.tf"
    source = api.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"(?m)^\s*depends_on\s*=\s*\[aws_api_gateway_account\.regional_logs\]\s*\r?\n",
        "",
        source,
    )
    require(count == 1, "No se encontro la dependencia del singleton regional en api.tf.")
    api.write_text(updated, encoding="utf-8")

    context = {
        "state_addresses": addresses,
        "shared_addresses": sorted(set(addresses) & SHARED),
        "state_sha256": state_digest(addresses),
        "config_sha256": digest(ENV["TF_CONFIG_FILE"]),
    }
    (private() / "context.json").write_text(json.dumps(context, sort_keys=True), encoding="utf-8")
    print("Configuracion temporal de destruccion validada; no se modifican archivos del repositorio.")


def load_context():
    path = private() / "context.json"
    require(path.is_file(), "Falta el contexto privado de destruccion.")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_plan(plan):
    require(plan.get("errored") is not True, "Terraform marco el plan como erroneo.")
    context = load_context()
    expected_state = set(context["state_addresses"])
    shared = set(context["shared_addresses"])
    deletes, forgets, unexpected = set(), set(), []
    for item in plan.get("resource_changes", []):
        if item.get("mode", "managed") != "managed":
            continue
        address = item.get("address", "")
        actions = item.get("change", {}).get("actions", [])
        if actions == ["delete"]:
            deletes.add(address)
        elif actions == ["forget"]:
            forgets.add(address)
        elif actions in (["no-op"], []):
            continue
        else:
            unexpected.append((address, actions))
    require(not unexpected,
            "El plan contiene acciones inesperadas; solo se permiten delete y forget de los recursos regionales preservados.")
    require(deletes == expected_state - shared,
            "Las eliminaciones del plan no coinciden exactamente con los recursos DEV del estado.")
    require(forgets == shared,
            "El plan no conserva exactamente los recursos regionales compartidos.")
    return sorted(deletes), sorted(forgets)


def review():
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    plan_digest = digest(ENV["TF_PLAN_FILE"])
    context = load_context()
    manifest = {
        "commit": ENV["GITHUB_SHA"],
        "run_id": ENV["GITHUB_RUN_ID"],
        "attempt": ENV["GITHUB_RUN_ATTEMPT"],
        "branch": "development",
        "repository": ENV["GITHUB_REPOSITORY"],
        "workspace": "dev",
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "bucket": ENV["TF_STATE_BUCKET"],
        "terraform": terraform_version(),
        "config_sha256": context["config_sha256"],
        "state_sha256": context["state_sha256"],
        "state_addresses": context["state_addresses"],
        "shared_addresses": context["shared_addresses"],
        "delete_addresses": deletes,
        "forget_addresses": forgets,
        "plan_sha256": plan_digest,
    }
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    with Path(ENV["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write("# Plan de destruccion ServiTech DEV\n\n")
        stream.write(f"Commit: {manifest['commit']}  \n")
        stream.write(f"Run ID: {manifest['run_id']}  \n")
        stream.write(f"SHA256 del plan: {plan_digest}\n\n")
        stream.write(f"Recursos DEV que se eliminaran: {len(deletes)}\n\n")
        for address in deletes:
            stream.write(f"- {address}\n")
        stream.write("\n## Recursos regionales que se conservan\n\n")
        for address in forgets:
            stream.write(f"- {address} (se reimportara al estado DEV al terminar)\n")
        stream.write(
            "\n## Impacto irreversible\n\n"
            "- RDS: se elimina sin snapshot final y se eliminan los backups automatizados.\n"
            "- Cognito: se elimina el User Pool y sus usuarios.\n"
            "- S3: se vacian los buckets, incluidas versiones y delete markers.\n"
            "- AWS Backup: se eliminan los recovery points del vault DEV.\n"
            "- Las CMK administradas por DEV se programan para borrado con la ventana minima de 7 dias de AWS.\n"
            "- Se conserva el backend S3 y su objeto de estado; los recursos regionales de API Gateway se reimportan.\n"
            "\nPara continuar, ejecutar destroy con el commit, digest y Run ID anteriores y escribir "
            "DESTROY-DEV-AND-DATA.\n"
        )
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"digest={plan_digest}\ncommit={manifest['commit']}\nrun_id={manifest['run_id']}\n")
    print(f"Plan validado: {len(deletes)} recursos DEV para eliminar.")


def seal():
    archive = private() / PACKAGE_NAME
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
        bundle.write(ENV["TF_PLAN_FILE"], PLAN_NAME)
        bundle.write(private() / "manifest.json", "manifest.json")
    encrypted = private() / "reviewed.enc"
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "seal", str(archive), str(encrypted)])
    require(result.returncode == 0 and encrypted.is_file(), "No se pudo cifrar el plan privado.")


def gh_api(path):
    result = subprocess.run(
        ["gh", "api", f"repos/{ENV['GITHUB_REPOSITORY']}/actions/{path}"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "GitHub no pudo verificar la ejecucion o el artefacto PLAN.")
    return json.loads(result.stdout)


def source():
    run_id = ENV["REVIEWED_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", run_id), "Run ID PLAN no valido.")
    run = gh_api(f"runs/{run_id}")
    require(str(run.get("id")) == run_id, "Run ID de origen diferente.")
    require(run.get("path") == ".github/workflows/destroy-dev.yml", "Workflow de origen diferente.")
    require(run.get("event") == "workflow_dispatch"
            and run.get("display_title") == "Destroy DEV / plan",
            "La ejecucion indicada no es un PLAN de destruccion DEV.")
    require(run.get("head_branch") == "development"
            and run.get("head_sha") == ENV["GITHUB_SHA"] == ENV["REVIEWED_COMMIT"],
            "El PLAN debe pertenecer al mismo commit actual de development.")
    require(run.get("status") == "completed" and run.get("conclusion") == "success",
            "La ejecucion PLAN no termino correctamente.")
    attempt = str(run.get("run_attempt", ""))
    require(re.fullmatch(r"[1-9][0-9]*", attempt), "Intento PLAN no valido.")
    name = f"dev-destroy-plan-{run_id}-{attempt}"
    listing = gh_api(f"runs/{run_id}/artifacts?name={name}")
    artifacts = listing.get("artifacts", [])
    require(listing.get("total_count") == 1 and len(artifacts) == 1,
            "El artefacto cifrado PLAN falta o es ambiguo.")
    artifact = artifacts[0]
    require(artifact.get("name") == name and artifact.get("expired") is False,
            "El artefacto PLAN expiro o su nombre no coincide.")
    expires = datetime.fromisoformat(artifact["expires_at"])
    require(expires > datetime.now(timezone.utc), "El artefacto PLAN expiro.")
    origin = artifact.get("workflow_run")
    if origin:
        require(str(origin.get("id")) == run_id
                and origin.get("head_branch") == "development"
                and origin.get("head_sha") == run.get("head_sha"),
                "El artefacto no corresponde al PLAN verificado.")
    with Path(ENV["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"name={name}\nattempt={attempt}\nartifact_id={artifact['id']}\n")


def restore():
    encrypted = private() / "download" / "reviewed.enc"
    require(encrypted.is_file(), "No se encontro el artefacto cifrado.")
    archive = private() / PACKAGE_NAME
    cipher = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", str(cipher), "restore", str(encrypted), str(archive)])
    require(result.returncode == 0 and archive.is_file(), "No se pudo autenticar el plan cifrado.")
    with zipfile.ZipFile(archive) as bundle:
        require(sorted(bundle.namelist()) == ["destroy.tfplan", "manifest.json"],
                "El paquete contiene archivos inesperados.")
        manifest = json.loads(bundle.read("manifest.json"))
        plan_bytes = bundle.read(PLAN_NAME)
    require(manifest.get("commit") == ENV["REVIEWED_COMMIT"] == ENV["GITHUB_SHA"],
            "El commit del plan no coincide.")
    require(manifest.get("run_id") == ENV["REVIEWED_RUN_ID"],
            "El Run ID del plan no coincide.")
    require(manifest.get("repository") == ENV["GITHUB_REPOSITORY"]
            and manifest.get("branch") == "development"
            and manifest.get("workspace") == "dev",
            "El contexto del plan no corresponde a DEV.")
    require(manifest.get("account") == ENV["AWS_ACCOUNT_ID"]
            and manifest.get("region") == ENV["AWS_REGION"]
            and manifest.get("bucket") == ENV["TF_STATE_BUCKET"],
            "La cuenta, region o backend del plan cambiaron.")
    require(manifest.get("config_sha256") == digest(ENV["TF_CONFIG_FILE"]),
            "La configuracion privada cambio desde el PLAN.")
    require(manifest.get("terraform") == terraform_version(),
            "La version de Terraform cambio desde el PLAN.")
    plan_path = Path(ENV["TF_PLAN_FILE"])
    plan_path.write_bytes(plan_bytes)
    plan_path.chmod(0o600)
    require(digest(plan_path) == ENV["REVIEWED_DIGEST"] == manifest.get("plan_sha256"),
            "La huella SHA256 del plan no coincide.")
    (private() / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    print("Artefacto PLAN autenticado y vinculado al commit revisado.")


def verify():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    context = load_context()
    require(context["state_sha256"] == manifest.get("state_sha256")
            and context["state_addresses"] == manifest.get("state_addresses"),
            "El estado DEV cambio desde el PLAN; generar un PLAN nuevo.")
    require(context["shared_addresses"] == manifest.get("shared_addresses"),
            "Los recursos regionales compartidos cambiaron desde el PLAN.")
    require(context["config_sha256"] == manifest.get("config_sha256"),
            "La configuracion privada cambio desde el PLAN.")
    plan = json.loads((private() / "destroy-plan.json").read_text(encoding="utf-8"))
    deletes, forgets = validate_plan(plan)
    require(deletes == manifest.get("delete_addresses")
            and forgets == manifest.get("forget_addresses"),
            "El contenido del plan restaurado no coincide con el resumen revisado.")
    require(digest(ENV["TF_PLAN_FILE"]) == ENV["REVIEWED_DIGEST"],
            "El binario del plan no coincide con el digest aprobado.")
    print("Plan, estado remoto, configuracion y recursos preservados verificados.")


def state_resources():
    result = subprocess.run(["terraform", "show", "-json"], cwd="terraform",
                            capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo leer el estado DEV para desactivar protecciones.")
    root = json.loads(result.stdout)
    resources = {}

    def walk(module):
        for resource in module.get("resources", []):
            resources[resource.get("address")] = resource.get("values", {})
        for child in module.get("child_modules", []):
            walk(child)

    walk(root.get("values", {}).get("root_module", {}))
    return resources


def disable_protections():
    resources = state_resources()
    rds = resources.get("aws_db_instance.postgres")
    if rds:
        identifier = rds.get("identifier") or rds.get("id")
        require(identifier == "servitech-dev-postgres",
                "El identificador RDS no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "rds", "describe-db-instances", "--db-instance-identifier", identifier,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de RDS.")
        instances = json.loads(result.stdout).get("DBInstances", [])
        require(len(instances) == 1, "No se encontro una unica instancia RDS DEV.")
        if instances[0].get("DeletionProtection"):
            result = subprocess.run(
                ["aws", "rds", "modify-db-instance", "--db-instance-identifier", identifier,
                 "--no-deletion-protection", "--apply-immediately", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado RDS.")
            result = subprocess.run(
                ["aws", "rds", "wait", "db-instance-available", "--db-instance-identifier", identifier,
                 "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "RDS no volvio al estado available tras desactivar la proteccion.")

    pool = resources.get("aws_cognito_user_pool.servitech")
    if pool:
        pool_id = pool.get("id")
        require(pool_id and pool.get("name") == "servitech-dev-usuarios",
                "El User Pool no corresponde a DEV; se cancela.")
        result = subprocess.run(
            ["aws", "cognito-idp", "describe-user-pool", "--user-pool-id", pool_id,
             "--region", ENV["AWS_REGION"], "--output", "json"],
            capture_output=True, text=True,
        )
        require(result.returncode == 0, "No se pudo consultar la proteccion de Cognito.")
        user_pool = json.loads(result.stdout).get("UserPool", {})
        require(user_pool.get("Name") == "servitech-dev-usuarios",
                "El nombre del User Pool no corresponde a DEV.")
        if user_pool.get("DeletionProtection") == "ACTIVE":
            result = subprocess.run(
                ["aws", "cognito-idp", "update-user-pool", "--user-pool-id", pool_id,
                 "--deletion-protection", "INACTIVE", "--region", ENV["AWS_REGION"]],
                capture_output=True, text=True,
            )
            require(result.returncode == 0, "No se pudo desactivar la proteccion de borrado Cognito.")
    print("Protecciones RDS y Cognito desactivadas despues de la aprobacion de GitHub.")


def restore_shared():
    manifest = json.loads((private() / "manifest.json").read_text(encoding="utf-8"))
    shared = set(manifest.get("shared_addresses", []))
    require("aws_api_gateway_account.regional_logs[0]" in shared,
            "El plan no contenia el singleton regional esperado.")
    result = subprocess.run(
        ["git", "checkout", "--", "terraform/backup.tf", "terraform/cognito.tf",
         "terraform/database.tf", "terraform/frontend.tf", "terraform/storage.tf",
         "terraform/monitoring.tf", "terraform/api.tf"],
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, "No se pudo restaurar la configuracion Terraform original del runner.")

    common = ["-input=false", "-lock-timeout=5m",
              "-var-file=environments/dev.tfvars", f"-var-file={ENV['TF_CONFIG_FILE']}"]

    def import_resource(address, identifier):
        result = subprocess.run(
            ["terraform", "import", *common, address, identifier],
            cwd="terraform", capture_output=True, text=True,
        )
        require(result.returncode == 0, f"No se pudo reimportar el recurso regional {address}.")

    role_name = "servitech-dev-api-logs"
    policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
    if "aws_iam_role.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role.regional_api_logs[0]", role_name)
    if "aws_iam_role_policy_attachment.regional_api_logs[0]" in shared:
        import_resource("aws_iam_role_policy_attachment.regional_api_logs[0]", f"{role_name}/{policy_arn}")
    import_resource("aws_api_gateway_account.regional_logs[0]", ENV["AWS_ACCOUNT_ID"])

    result = subprocess.run(["terraform", "state", "list"], cwd="terraform", capture_output=True, text=True)
    require(result.returncode == 0, "No se pudo verificar el estado DEV despues de reimportar.")
    actual = sorted(x.strip() for x in result.stdout.splitlines() if x.strip())
    require(actual == sorted(shared),
            "El estado DEV final no contiene exactamente los recursos regionales preservados.")
    print("Estado remoto conservado; recursos regionales compartidos reimportados y verificados.")


def main():
    commands = {
        "prepare-config": prepare_config,
        "review": review,
        "seal": seal,
        "source": source,
        "restore": restore,
        "verify": verify,
        "disable-protections": disable_protections,
        "restore-shared": restore_shared,
    }
    require(len(sys.argv) == 2 and sys.argv[1] in commands, "Operacion del helper no valida.")
    commands[sys.argv[1]]()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except DestroyError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, zipfile.BadZipFile):
        print("Fallo una validacion privada del proceso Destroy DEV; no se continua.", file=sys.stderr)
        sys.exit(1)
