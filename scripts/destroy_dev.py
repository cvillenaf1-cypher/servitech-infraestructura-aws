#!/usr/bin/env python3
"""Helper pequeno para preparar, revisar y ejecutar el Destroy de DEV."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TF = ROOT / "terraform"
PRIVATE = Path(os.environ["TF_PRIVATE_DIR"])
PLAN = PRIVATE / "destroy.tfplan"
SHARED = {
    "aws_api_gateway_account.regional_logs[0]",
    "aws_iam_role.regional_api_logs[0]",
    "aws_iam_role_policy_attachment.regional_api_logs[0]",
}
PACKAGES = (
    "registrar_servicio", "consultar_servicio", "actualizar_diagnostico",
    "actualizar_estado", "gestionar_evidencias", "enviar_notificacion",
    "publicar_tiempo_real",
)


class DestroyError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise DestroyError(message)


def run(args, cwd=TF, capture=False):
    result = subprocess.run(
        args, cwd=cwd, text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if result.returncode:
        detail = result.stderr.strip()[-600:] if capture and result.stderr else ""
        raise DestroyError(f"Fallo {Path(args[0]).name}. {detail}")
    return result.stdout if capture else ""


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def terraform_version():
    return json.loads(run(["terraform", "version", "-json"], capture=True))["terraform_version"]


def config_fingerprint():
    h = hashlib.sha256()
    files = sorted(
        p for p in TF.rglob("*")
        if p.is_file() and ".terraform" not in p.parts
        and (p.suffix in {".tf", ".tfvars", ".hcl"} or p.name == ".terraform.lock.hcl")
    )
    for path in files:
        h.update(path.relative_to(TF).as_posix().encode() + b"\0")
        h.update(path.read_bytes())
    return h.hexdigest()


def addresses():
    return sorted(x.strip() for x in run(["terraform", "state", "list"], capture=True).splitlines() if x.strip())


def state_identity():
    state = json.loads(run(["terraform", "state", "pull"], capture=True))
    return state["lineage"], state["serial"]


def config_hash():
    return digest(os.environ["TF_CONFIG_FILE"])


def replace_once(path, old, new):
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    require(count == 1, f"Configuracion inesperada en {path.relative_to(ROOT)}: {count} coincidencias.")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def prepare():
    total = 0
    # Solo preparar el modulo raiz DEV; el root independiente backup-destination es de otra cuenta/workspace.
    for path in TF.glob("*.tf"):
        text = path.read_text(encoding="utf-8")
        updated, count = re.subn(r"\bprevent_destroy\s*=\s*true\b", "prevent_destroy = false", text)
        if count:
            path.write_text(updated, encoding="utf-8")
            total += count
    require(total == 5, f"Se esperaban cinco prevent_destroy; se encontraron {total}.")

    db = TF / "database.tf"
    replace_once(db, "deletion_protection    = true", "deletion_protection    = false")
    old = "skip_final_snapshot       = false\n  final_snapshot_identifier = " + chr(34) + chr(36) + "{local.name_prefix}-postgres-final" + chr(34)
    new = "skip_final_snapshot       = true\n  delete_automated_backups  = true\n  final_snapshot_identifier = null"
    replace_once(db, old, new)
    replace_once(TF / "cognito.tf", 'deletion_protection = "ACTIVE"', 'deletion_protection = "INACTIVE"')
    replace_once(TF / "frontend.tf",
                 'resource "aws_s3_bucket" "frontend" {\n',
                 'resource "aws_s3_bucket" "frontend" {\n  force_destroy = true\n')
    replace_once(TF / "storage.tf",
                 'resource "aws_s3_bucket" "evidencias" {\n',
                 'resource "aws_s3_bucket" "evidencias" {\n  force_destroy = true\n')
    replace_once(TF / "backup.tf", "force_destroy = false", "force_destroy = true")
    replace_once(TF / "backup.tf", "deletion_window_in_days = 30", "deletion_window_in_days = 7")
    replace_once(db, "deletion_window_in_days = 30", "deletion_window_in_days = 7")
    replace_once(
        TF / "api.tf",
        "  depends_on = [aws_api_gateway_account.regional_logs]\n",
        "",
    )
    run(["terraform", "fmt", "-recursive"])
    print("Configuracion temporal preparada; se conserva el singleton regional de API Gateway.")


def plan_changes(plan_json):
    plan = json.loads(Path(plan_json).read_text(encoding="utf-8"))
    require(plan.get("errored") is not True, "Terraform marco el plan como erroneo.")
    deleted, unexpected = set(), []
    for item in plan.get("resource_changes", []):
        if item.get("mode", "managed") != "managed":
            continue
        address = item.get("address", "")
        actions = item.get("change", {}).get("actions", [])
        if actions == ["delete"]:
            deleted.add(address)
        elif actions not in (["no-op"], []):
            unexpected.append((address, actions))
    require(not unexpected, f"El plan contiene acciones inesperadas: {unexpected[:6]}")
    return deleted


def context(run_id=None, attempt=None, commit=None):
    return {
        "repository": os.environ["GITHUB_REPOSITORY"],
        "commit": commit or os.environ["GITHUB_SHA"],
        "run_id": run_id or os.environ["GITHUB_RUN_ID"],
        "attempt": attempt or os.environ["GITHUB_RUN_ATTEMPT"],
        "branch": "development",
        "workspace": "dev",
        "account": os.environ["AWS_ACCOUNT_ID"],
        "region": os.environ["AWS_REGION"],
        "bucket": os.environ["TF_STATE_BUCKET"],
        "terraform": terraform_version(),
        "config_sha256": config_hash(),
        "terraform_sha256": config_fingerprint(),
    }


def make_plan():
    before = addresses()
    require(before, "El estado DEV esta vacio; no hay nada que destruir.")
    require(SHARED.issubset(set(before)),
            "Falta un recurso regional compartido esperado; se cancela por seguridad.")
    targets = sorted(
        address for address in before
        if not address.startswith("data.") and address not in SHARED
    )
    require(targets, "No hay recursos DEV propios para eliminar.")

    command = [
        "terraform", "plan", "-destroy", "-input=false", "-lock-timeout=5m",
        "-var-file=environments/dev.tfvars",
        "-var-file=" + os.environ["TF_CONFIG_FILE"],
        "-out=" + str(PLAN),
    ] + ["-target=" + item for item in targets]
    run(command)
    plan_json = PRIVATE / "destroy-plan.json"
    plan_json.write_text(run(["terraform", "show", "-json", str(PLAN)], capture=True), encoding="utf-8")
    deleted = plan_changes(plan_json)
    require(deleted == set(targets),
            "El plan no elimina exactamente los recursos DEV propios y preserva los recursos regionales.")
    require(addresses() == before, "El estado DEV cambio durante la generacion del plan.")
    lineage, serial = state_identity()

    manifest = context()
    manifest.update({
        "state_lineage": lineage,
        "state_serial": serial,
        "state_addresses": before,
        "delete_addresses": sorted(deleted),
        "shared_addresses": sorted(SHARED),
        "plan_sha256": digest(PLAN),
    })
    (PRIVATE / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")

    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write("# Destroy DEV - plan para revision\n\n")
        summary.write(f"Recursos que se eliminaran: {len(deleted)}\n\n")
        for address in sorted(deleted):
            summary.write(f"- {address}\n")
        summary.write("\n## Recursos que se conservaran\n\n")
        for address in sorted(SHARED):
            summary.write(f"- {address} (configuracion regional compartida de API Gateway)\n")
        summary.write(
            "\n## Efectos irreversibles\n\n"
            "- RDS: sin snapshot final y sin backups automatizados.\n"
            "- Cognito: se eliminan el User Pool y sus usuarios.\n"
            "- S3: se vacian los buckets, incluidas versiones.\n"
            "- AWS Backup: se intentan eliminar los recovery points; Vault Lock puede impedirlo.\n"
            "- KMS: las claves quedan programadas para borrado en 7 dias.\n"
            "- Se conserva el backend S3 y el estado Terraform remoto.\n\n"
            "El siguiente trabajo espera aprobacion del Environment dev antes de destruir.\n"
        )
    print(f"Plan validado: {len(deleted)} recursos. Aun no se ha eliminado nada.")


def package_files():
    files = {"destroy.tfplan": PLAN}
    for name in PACKAGES:
        path = ROOT / "build" / (name + ".zip")
        require(path.is_file(), f"Falta build/{name}.zip.")
        files["build/" + name + ".zip"] = path
    return files


def seal():
    files = package_files()
    manifest_path = PRIVATE / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files_sha256"] = {name: digest(path) for name, path in files.items()}
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    archive_path = PRIVATE / "destroy-package.zip"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(PLAN, "destroy.tfplan")
        archive.write(manifest_path, "manifest.json")
        for name, path in files.items():
            if name != "destroy.tfplan":
                archive.write(path, name)
    encrypted = PRIVATE / "reviewed.enc"
    run(["node", str(ROOT / "scripts" / "plan_cipher.mjs"), "seal",
         str(archive_path), str(encrypted)], cwd=ROOT)
    require(encrypted.is_file(), "No se genero el artefacto cifrado.")


def restore():
    encrypted = PRIVATE / "download" / "reviewed.enc"
    require(encrypted.is_file(), "No se encontro el artefacto cifrado.")
    archive_path = PRIVATE / "destroy-package.zip"
    run(["node", str(ROOT / "scripts" / "plan_cipher.mjs"), "restore",
         str(encrypted), str(archive_path)], cwd=ROOT)
    with zipfile.ZipFile(archive_path) as archive:
        expected = sorted(["destroy.tfplan", "manifest.json"] +
                          ["build/" + name + ".zip" for name in PACKAGES])
        require(sorted(archive.namelist()) == expected, "El paquete tiene archivos faltantes o inesperados.")
        manifest = json.loads(archive.read("manifest.json"))
        reviewed_context = context(
            run_id=os.environ["REVIEWED_RUN_ID"],
            attempt=os.environ["PLAN_ATTEMPT"],
            commit=os.environ["REVIEWED_COMMIT"],
        )
        for key, value in reviewed_context.items():
            require(manifest.get(key) == value, f"El contexto del plan cambio: {key}.")
        require(manifest.get("shared_addresses") == sorted(SHARED),
                "El plan no conserva los recursos regionales compartidos.")
        for name in expected:
            if name == "manifest.json":
                continue
            data = archive.read(name)
            require(hashlib.sha256(data).hexdigest() == manifest["files_sha256"].get(name),
                    f"Integridad incorrecta en {name}.")
            target = PLAN if name == "destroy.tfplan" else ROOT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o600)
    (PRIVATE / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    require(digest(PLAN) == manifest["plan_sha256"], "La huella SHA256 del plan no coincide.")


def verify():
    manifest = json.loads((PRIVATE / "manifest.json").read_text(encoding="utf-8"))
    require(addresses() == manifest["state_addresses"],
            "El estado DEV cambio desde el plan; genera un plan nuevo.")
    lineage, serial = state_identity()
    require(lineage == manifest["state_lineage"] and serial == manifest["state_serial"],
            "La revision del estado remoto cambio desde el plan.")
    require(digest(PLAN) == manifest["plan_sha256"], "El binario del plan cambio.")
    restored = PRIVATE / "restored-plan.json"
    restored.write_text(run(["terraform", "show", "-json", str(PLAN)], capture=True), encoding="utf-8")
    require(plan_changes(restored) == set(manifest["delete_addresses"]),
            "El plan restaurado no coincide con los recursos revisados.")
    print("Plan, commit, artefacto y estado remoto verificados.")


def state_resources():
    state = json.loads(run(["terraform", "show", "-json"], capture=True))
    resources = {}

    def visit(module):
        for item in module.get("resources", []):
            resources[item.get("address")] = item.get("values", {})
        for child in module.get("child_modules", []):
            visit(child)

    visit(state.get("values", {}).get("root_module", {}))
    return resources


def aws_json(command, message):
    try:
        return json.loads(run(command, capture=True))
    except (json.JSONDecodeError, DestroyError) as error:
        raise DestroyError(message) from error


def disable_protections():
    resources = state_resources()
    rds = resources.get("aws_db_instance.postgres")
    if rds:
        identifier = rds.get("identifier")
        require(identifier == "servitech-dev-postgres", "La instancia RDS no corresponde a DEV.")
        response = aws_json(
            ["aws", "rds", "describe-db-instances", "--db-instance-identifier", identifier,
             "--region", os.environ["AWS_REGION"], "--output", "json"],
            "No se pudo verificar RDS DEV.",
        )
        instances = response.get("DBInstances", [])
        require(len(instances) == 1 and instances[0].get("DBInstanceIdentifier") == identifier,
                "No se encontro exactamente la instancia RDS DEV.")
        if instances[0].get("DeletionProtection"):
            run(["aws", "rds", "modify-db-instance", "--db-instance-identifier", identifier,
                 "--no-deletion-protection", "--apply-immediately", "--region", os.environ["AWS_REGION"]])
            run(["aws", "rds", "wait", "db-instance-available", "--db-instance-identifier",
                 identifier, "--region", os.environ["AWS_REGION"]])

    pool = resources.get("aws_cognito_user_pool.servitech")
    if pool:
        pool_id = pool.get("id")
        require(pool_id and pool.get("name") == "servitech-dev-usuarios",
                "El User Pool no corresponde a DEV.")
        response = aws_json(
            ["aws", "cognito-idp", "describe-user-pool", "--user-pool-id", pool_id,
             "--region", os.environ["AWS_REGION"], "--output", "json"],
            "No se pudo verificar Cognito DEV.",
        )
        user_pool = response.get("UserPool", {})
        require(user_pool.get("Name") == "servitech-dev-usuarios",
                "El User Pool remoto no corresponde a DEV.")
        if user_pool.get("DeletionProtection") == "ACTIVE":
            run(["aws", "cognito-idp", "update-user-pool", "--user-pool-id", pool_id,
                 "--deletion-protection", "INACTIVE", "--region", os.environ["AWS_REGION"]])
    print("Protecciones RDS y Cognito desactivadas despues de la aprobacion.")


def verify_empty():
    remaining = {address for address in addresses() if not address.startswith("data.")}
    require(remaining == SHARED, f"Quedan recursos administrados en DEV: {sorted(remaining)}")
    print("DEV sin recursos administrados propios. Se conserva API Gateway regional.")


def main():
    commands = {
        "prepare": prepare,
        "plan": make_plan,
        "seal": seal,
        "restore": restore,
        "verify": verify,
        "disable-protections": disable_protections,
        "verify-empty": verify_empty,
    }
    require(len(sys.argv) == 2 and sys.argv[1] in commands, "Operacion Destroy DEV no valida.")
    commands[sys.argv[1]]()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (DestroyError, OSError, ValueError, KeyError, TypeError, IndexError,
            AttributeError, RuntimeError, zipfile.BadZipFile) as error:
        print(f"Destroy DEV detenido: {error}", file=sys.stderr)
        sys.exit(1)
