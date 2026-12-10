"""Transferir el PLAN autenticado entre runners del mismo ambiente."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from terraform_release import ReleaseError, release_branch, require


PACKAGES = (
    "registrar_servicio", "consultar_servicio", "actualizar_diagnostico",
    "actualizar_estado", "gestionar_evidencias", "enviar_notificacion", "publicar_tiempo_real",
)
PLAN = "servitech.tfplan"
ENV = os.environ


def artifact_branch():
    require(ENV["PRIVATE_REPOSITORY"] == "true", "Se requiere un repositorio privado.")
    return release_branch()


def api(path):
    result = subprocess.run(["gh", "api", f"repos/{ENV['GITHUB_REPOSITORY']}/actions/{path}"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    require(result.returncode == 0, "GitHub no pudo confirmar la ejecucion o el artefacto solicitado.")
    return json.loads(result.stdout)


def source():
    branch = artifact_branch()
    workspace = ENV["TF_WORKSPACE"]
    run_id = ENV["REVIEWED_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", run_id), "ID de ejecucion PLAN no valido.")
    run = api(f"runs/{run_id}")
    require(str(run["id"]) == run_id, "ID de ejecucion GitHub diferente.")
    for field in ("repository", "head_repository"):
        require(str(run[field]["id"]) == ENV["GITHUB_REPOSITORY_ID"], "Repositorio origen diferente.")
    require(run["path"] == ".github/workflows/deploy-dev.yml", "Workflow origen diferente.")
    # display_title procede del run-name del workflow en el mismo commit verificado.
    require(run["event"] == "workflow_dispatch" and run["display_title"] == f"Deploy {workspace} / plan",
            "La ejecucion origen no es una operacion PLAN del ambiente seleccionado.")
    require(run["head_branch"] == branch, "Rama origen diferente.")
    require(run["head_sha"] == ENV["GITHUB_SHA"] == ENV["REVIEWED_COMMIT"], "Commit origen diferente.")
    require(run["status"] == "completed" and run["conclusion"] == "success",
            "La ejecucion PLAN no termino correctamente.")
    attempt = str(run["run_attempt"])
    require(re.fullmatch(r"[1-9][0-9]*", attempt), "Intento de ejecucion PLAN no valido.")
    jobs = api(f"runs/{run_id}/attempts/{attempt}/jobs")["jobs"]
    require(any(job["name"] == "plan" and job["status"] == "completed" and job["conclusion"] == "success"
                for job in jobs), "El intento de origen no completo el job PLAN.")
    name = f"{workspace}-plan-{run_id}-{attempt}"
    listing = api(f"runs/{run_id}/artifacts?name={name}")
    require(listing["total_count"] == len(listing["artifacts"]) == 1,
            "Artefacto PLAN ausente o ambiguo.")
    artifact = listing["artifacts"][0]
    require(artifact["name"] == name, "Nombre del artefacto diferente.")
    # La consulta ya está acotada al run. Algunas respuestas incluyen además
    # la referencia inversa al workflow_run que publicó el artefacto.
    origin = artifact.get("workflow_run")
    if origin is not None:
        require(str(origin["id"]) == run_id and str(origin["repository_id"]) == ENV["GITHUB_REPOSITORY_ID"]
                and origin["head_branch"] == run["head_branch"] and origin["head_sha"] == run["head_sha"],
                "El artefacto no corresponde a la ejecucion PLAN verificada.")
    expires = datetime.fromisoformat(artifact["expires_at"])
    require(artifact["expired"] is False and expires > datetime.now(timezone.utc), "Artefacto PLAN expirado.")
    artifact_id = str(artifact["id"])
    require(re.fullmatch(r"[1-9][0-9]*", artifact_id), "ID de artefacto no valido.")
    if "EXPECTED_ARTIFACT_ID" in ENV:
        require(artifact_id == ENV["EXPECTED_ARTIFACT_ID"], "El artefacto de origen ha cambiado.")
    with Path(ENV["GITHUB_OUTPUT"]).open("a") as output:
        output.write(f"name={name}\nattempt={attempt}\nartifact_id={artifact_id}\n")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def context(run_id, attempt):
    branch = artifact_branch()
    terraform_env = {k: v for k, v in ENV.items() if k != "TF_PLAN_ENCRYPTION_KEY"}
    terraform = shutil.which("terraform")
    require(terraform is not None, "Terraform no esta disponible.")
    result = subprocess.run([terraform, "version", "-json"], env=terraform_env, capture_output=True)
    require(result.returncode == 0, "No se pudo comprobar la version de Terraform.")
    return dict(commit=ENV["GITHUB_SHA"], run_id=run_id, attempt=attempt, branch=branch,
                repository=ENV["GITHUB_REPOSITORY"], workspace=ENV["TF_WORKSPACE"], account=ENV["AWS_ACCOUNT_ID"],
                region=ENV["AWS_REGION"], bucket=ENV["TF_STATE_BUCKET"],
                terraform=json.loads(result.stdout)["terraform_version"],
                config_sha256=sha256(Path(ENV["TF_CONFIG_FILE"])))


def cipher(operation, source_file, destination):
    script = Path(__file__).with_name("plan_cipher.mjs")
    result = subprocess.run(["node", script, operation, source_file, destination])
    require(result.returncode == 0, "Paquete privado no disponible.")


def payload_files():
    files = {PLAN: Path(ENV["TF_PLAN_FILE"])}
    for package in PACKAGES:
        name = f"build/{package}.zip"
        files[name] = Path(name)
    return files


def seal():
    require(ENV["TF_OPERATION"] == "plan", "Solo PLAN puede publicar un paquete.")
    private = Path(ENV["TF_PRIVATE_DIR"])
    files = payload_files()
    manifest = context(ENV["GITHUB_RUN_ID"], ENV["GITHUB_RUN_ATTEMPT"])
    manifest["sha256"] = {name: sha256(path) for name, path in files.items()}
    manifest["review_sha256"] = (private / "review.sha256").read_text()
    with tempfile.TemporaryDirectory(dir=private) as temp:
        archive = Path(temp) / "package.zip"
        with zipfile.ZipFile(archive, "x") as bundle:
            for name, path in files.items():
                bundle.write(path, name)
            bundle.writestr("manifest.json", json.dumps(manifest))
        cipher("seal", archive, private / "reviewed.enc")


def restore():
    require(ENV["TF_OPERATION"] == "apply", "Solo APPLY puede restaurar un paquete.")
    private = Path(ENV["TF_PRIVATE_DIR"])
    files = payload_files()
    expected = context(ENV["REVIEWED_RUN_ID"], ENV["PLAN_ATTEMPT"])
    encrypted = private / "download" / "reviewed.enc"
    require(encrypted.is_file(), "Falta el artefacto cifrado solicitado.")
    with tempfile.TemporaryDirectory(dir=private) as temp:
        archive = Path(temp) / "package.zip"
        cipher("restore", encrypted, archive)
        with zipfile.ZipFile(archive) as bundle:
            require(sorted(bundle.namelist()) == sorted([*files, "manifest.json"]),
                    "Contenido del paquete diferente al plan y siete ZIP esperados.")
            manifest = json.loads(bundle.read("manifest.json"))
            for field, value in expected.items():
                require(manifest.get(field) == value, f"Manifiesto diferente: {field}.")
            require(manifest["sha256"][PLAN] == ENV["REVIEWED_DIGEST"], "SHA256 binario revisado diferente.")
            require(re.fullmatch(r"[a-f0-9]{64}", manifest["review_sha256"]), "Huella de revision no valida.")
            for name in files:
                with bundle.open(name) as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                require(digest == manifest["sha256"].get(name), f"Integridad SHA256 incorrecta: {name}.")
            # Solo rutas locales fijas, tras autenticar y verificar TODOS los miembros.
            for name, path in files.items():
                path.parent.mkdir(exist_ok=True)
                with path.open("xb") as dest, bundle.open(name) as stream:
                    shutil.copyfileobj(stream, dest)
            (private / "review.sha256").write_text(manifest["review_sha256"])


if __name__ == "__main__":
    os.umask(0o077)
    try:
        {"source": source, "seal": seal, "restore": restore}[sys.argv[1]]()
    except ReleaseError as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, zipfile.BadZipFile):
        sys.exit("Datos del paquete, metadatos o archivos privados no validos.")
