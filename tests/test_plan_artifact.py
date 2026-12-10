"""Contrato entre dos runners aislados, con Terraform y la API de Actions simulados."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import plan_artifact as artifact

WORKFLOW = (ROOT / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
BASH = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else "bash"
PLAN = b"\x00\xffprivate-plan-marker"
# Vectores públicos de prueba, no se genera ni se lee una clave de Environment.
VECTOR = "00" * 32
CONFIG = "private-config-marker"
SHA = "a" * 40
DIGEST = hashlib.sha256(PLAN).hexdigest()


def step_body(name):
    after = WORKFLOW.split(f"name: {name}\n", 1)[1].split("        run: |\n", 1)[1]
    return textwrap.dedent(after.split("\n      - ", 1)[0].split("\n  apply:", 1)[0])


class TransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        # El stub falla si APPLY intenta generar otro plan; comprueba además los bytes usados.
        stub = self.bin / "terraform"
        stub.write_text("""#!/usr/bin/env bash
set -eu
echo "$1" >> "$TRACE"
case "$1" in
  version) echo '{"terraform_version":"1.16.2"}' ;;
  show)
    cmp -s "$TF_PLAN_FILE" "$REFERENCE"
    [[ "$4" == "$TF_PLAN_FILE" ]]
    echo '{"resource_changes":[],"private":"private-plan-marker"}' ;;
  apply)
    [[ "$*" == "apply -input=false -lock-timeout=5m $TF_PLAN_FILE" ]]
    cmp "$TF_PLAN_FILE" "$REFERENCE"
    echo private-plan-marker >&2
    exit "${RESULT:-0}" ;;
  *) exit 99 ;;
esac
""", newline="\n")
        stub.chmod(0o700)
        if os.name == "nt":
            (self.bin / "terraform.cmd").write_text(f'@"{BASH}" "%~dp0terraform" %*\n')
        self.reference = self.root / "reference"
        self.reference.write_bytes(PLAN)
        self.plan = self.runner("plan")
        self.apply = self.runner("apply")
        self.run_step("review", self.plan)
        self.run_helper("seal", self.plan)
        self.encrypted = Path(self.apply["TF_PRIVATE_DIR"]) / "download/reviewed.enc"
        self.encrypted.parent.mkdir()
        shutil.copy(Path(self.plan["TF_PRIVATE_DIR"]) / "reviewed.enc", self.encrypted)

    def runner(self, operation, workspace="dev", branch="development"):
        runner = self.root / workspace / operation
        private = runner / "servitech.12345678"
        private.mkdir(parents=True)
        (runner / "terraform").mkdir()
        env = dict(os.environ, TF_OPERATION=operation, GITHUB_RUN_ID="123" if operation == "plan" else "456",
                   GITHUB_RUN_ATTEMPT="1", PLAN_ATTEMPT="1", REVIEWED_RUN_ID="123", TF_WORKSPACE=workspace,
                   REVIEWED_COMMIT=SHA, GITHUB_SHA=SHA, REVIEWED_DIGEST=DIGEST, GITHUB_REF=f"refs/heads/{branch}",
                   GITHUB_REPOSITORY="example/repo", PRIVATE_REPOSITORY="true", TF_STATE_BUCKET="bucket",
                   AWS_ACCOUNT_ID="123456789012", AWS_REGION="us-east-2", TF_CONFIG_JSON=CONFIG,
                   TF_PLAN_ENCRYPTION_KEY=VECTOR, TF_PRIVATE_DIR=private.as_posix(), TF_CONFIG_FILE=str(private / "config"),
                   TF_PLAN_FILE=str(private / "servitech.tfplan"), TF_PRIVATE_LOG=str(private / "log"),
                   TF_PLAN_JSON=str(private / "plan.json"), GITHUB_STEP_SUMMARY=str(runner / "summary"),
                   RUNNER_TEMP=runner.as_posix(), TRACE=str(runner / "trace"), REFERENCE=str(self.reference),
                   PATH=str(self.bin) + os.pathsep + os.environ["PATH"])
        Path(env["TF_CONFIG_FILE"]).write_text(CONFIG)
        if operation == "plan":
            (runner / "build").mkdir()
            for name in artifact.PACKAGES:
                with zipfile.ZipFile(runner / f"build/{name}.zip", "w") as archive:
                    archive.writestr("lambda_function.py", name)
            Path(env["TF_PLAN_FILE"]).write_bytes(PLAN)
            Path(env["TF_PLAN_JSON"]).write_text('{"resource_changes":[],"private":"private-plan-marker"}')
        return env

    def invoke(self, args, env, cwd, success=True):
        proc = subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True)
        logs = proc.stdout + proc.stderr
        for sensitive in (VECTOR, CONFIG, "private-plan-marker"):
            self.assertFalse(sensitive in logs, "Salida con datos privados")
        self.assertEqual(proc.returncode == 0, success, logs)
        return logs

    def run_helper(self, command, env, success=True):
        return self.invoke([sys.executable, ROOT / "scripts/plan_artifact.py", command],
                           env, env["RUNNER_TEMP"], success)

    def run_step(self, name, env, success=True):
        if name == "review":
            return self.invoke([sys.executable, ROOT / "scripts/terraform_release.py", name],
                               env, env["RUNNER_TEMP"], success)
        cwd = Path(env["RUNNER_TEMP"])
        if name in {"Revisar el binario restaurado", "Aplicar exclusivamente el plan comprobado"}:
            cwd /= "terraform"
        return self.invoke([BASH, "-eo", "pipefail", "-c", step_body(name)], env, cwd, success)

    def cleanup_runner(self, env):
        self.run_step("Eliminar archivos privados del runner", env)
        self.assertFalse(Path(env["TF_PRIVATE_DIR"]).exists())
        self.assertFalse(list((Path(env["RUNNER_TEMP"]) / "build").glob("*.zip")))

    def test_apply_only_uses_restored_binary_and_zips_and_cleans_up(self):
        self.assertNotIn(PLAN, self.encrypted.read_bytes())
        apply_job = WORKFLOW.split("\n  apply:\n", 1)[1]
        self.assertNotRegex(apply_job, r"terraform\s+plan\b|build_lambdas_ci|Preparar plan privado")
        self.run_helper("restore", self.apply)
        for name in artifact.PACKAGES:
            path = Path(f"build/{name}.zip")
            self.assertEqual((Path(self.plan["RUNNER_TEMP"]) / path).read_bytes(),
                             (Path(self.apply["RUNNER_TEMP"]) / path).read_bytes())
        self.run_step("Revisar el binario restaurado", self.apply)
        self.run_step("review", self.apply)
        self.run_step("Aplicar exclusivamente el plan comprobado", self.apply)
        self.assertEqual(Path(self.apply["TRACE"]).read_text().splitlines(), ["version", "show", "apply"])
        self.assertNotIn("private-plan-marker", Path(self.apply["GITHUB_STEP_SUMMARY"]).read_text())
        self.cleanup_runner(self.plan)
        self.cleanup_runner(self.apply)

    def test_prod_applies_its_own_plan_and_refuses_cross_environment_in_both_directions(self):
        # Mismos SHA, run, configuración y vector de cifrado a propósito:
        # la separación del manifiesto debe funcionar incluso sin claves distintas.
        prod_plan = self.runner("plan", "prod", "main")
        prod_apply = self.runner("apply", "prod", "main")
        self.run_step("review", prod_plan)
        self.run_helper("seal", prod_plan)
        prod_package = Path(prod_plan["TF_PRIVATE_DIR"]) / "reviewed.enc"
        prod_download = Path(prod_apply["TF_PRIVATE_DIR"]) / "download/reviewed.enc"
        prod_download.parent.mkdir()
        shutil.copy(self.encrypted, prod_download)
        shutil.copy(prod_package, self.encrypted)
        for target in (self.apply, prod_apply):
            with self.subTest(target=target["TF_WORKSPACE"]):
                self.assertIn("Manifiesto diferente", self.run_helper("restore", target, False))
                self.assertFalse(Path(target["TF_PLAN_FILE"]).exists())
                self.assertFalse((Path(target["RUNNER_TEMP"]) / "build").exists())
        shutil.copy(prod_package, prod_download)
        self.run_helper("restore", prod_apply)
        self.run_step("Revisar el binario restaurado", prod_apply)
        self.run_step("review", prod_apply)
        self.run_step("Aplicar exclusivamente el plan comprobado", prod_apply)
        self.assertEqual(Path(prod_apply["TRACE"]).read_text().splitlines(), ["version", "version", "show", "apply"])
        self.cleanup_runner(prod_apply)

    def test_rejects_wrong_key_tampering_and_missing_artifact(self):
        bad_key = dict(self.apply, TF_PLAN_ENCRYPTION_KEY="11" * 32)
        self.assertIn("AES-256-GCM", self.run_helper("restore", bad_key, False))
        data = bytearray(self.encrypted.read_bytes())
        data[15] ^= 1
        self.encrypted.write_bytes(data)
        self.assertIn("AES-256-GCM", self.run_helper("restore", self.apply, False))
        self.encrypted.unlink()
        self.assertIn("Falta el artefacto", self.run_helper("restore", self.apply, False))
        self.assertFalse(Path(self.apply["TF_PLAN_FILE"]).exists())
        self.cleanup_runner(self.apply)

    def test_context_and_reviewed_hash_must_match(self):
        for key, value, diagnostic in [
            ("REVIEWED_DIGEST", "b" * 64, "SHA256"), ("GITHUB_SHA", "b" * 40, "commit"),
            ("REVIEWED_RUN_ID", "124", "run_id"), ("TF_WORKSPACE", "prod", "DEV"),
            ("GITHUB_REF", "refs/heads/main", "development"), ("PLAN_ATTEMPT", "2", "attempt"),
            ("AWS_ACCOUNT_ID", "123456789013", "account"), ("AWS_REGION", "us-west-2", "region"),
            ("TF_STATE_BUCKET", "other", "bucket"),
        ]:
            with self.subTest(key=key):
                self.assertIn(diagnostic, self.run_helper("restore", dict(self.apply, **{key: value}), False))
        Path(self.apply["TF_CONFIG_FILE"]).write_text("different")
        self.assertIn("config_sha256", self.run_helper("restore", self.apply, False))
        self.assertFalse(Path(self.apply["TF_PLAN_FILE"]).exists())

    def test_each_authenticated_payload_must_match_its_own_hash(self):
        # Simular un productor con manifiesto inconsistente (pero GCM válido).
        changed = self.root / "changed.zip"
        original = self.root / "original.zip"
        cipher = ["node", ROOT / "scripts/plan_cipher.mjs"]
        self.invoke([*cipher, "restore", self.encrypted, original], self.apply, self.root)
        with zipfile.ZipFile(original) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        for name in [artifact.PLAN, *(f"build/{p}.zip" for p in artifact.PACKAGES)]:
            with self.subTest(member=name):
                with zipfile.ZipFile(changed, "w") as archive:
                    for entry, contents in members.items():
                        archive.writestr(entry, contents + b"x" if entry == name else contents)
                self.encrypted.unlink()
                self.invoke([*cipher, "seal", changed, self.encrypted], self.apply, self.root)
                self.assertIn(name, self.run_helper("restore", self.apply, False))
                self.assertFalse(Path(self.apply["TF_PLAN_FILE"]).exists())

    def test_stale_apply_fails_without_fallback_and_cleans_up(self):
        self.run_helper("restore", self.apply)
        self.run_step("Revisar el binario restaurado", self.apply)
        self.run_step("review", self.apply)
        self.run_step("Aplicar exclusivamente el plan comprobado", dict(self.apply, RESULT="1"), False)
        self.assertEqual(Path(self.apply["TRACE"]).read_text().splitlines(), ["version", "show", "apply"])
        self.cleanup_runner(self.apply)


class SourceTests(unittest.TestCase):
    def check(self, *, workspace="dev", branch="development", run_changes=None, artifact_changes=None,
              count=1, plan_job="success", **env_changes):
        repo = {"id": 10}
        name = f"{workspace}-plan-123-1"
        run = dict(id=123, repository=repo, head_repository=repo, path=".github/workflows/deploy-dev.yml",
                   head_branch=branch, head_sha=SHA, run_attempt=1, event="workflow_dispatch",
                   display_title=f"Deploy {workspace} / plan", status="completed", conclusion="success")
        item = dict(name=name, expired=False, expires_at="2099-01-01T00:00:00Z", id=11,
                    workflow_run=dict(id=123, repository_id=10, head_branch=branch, head_sha=SHA))
        run.update(run_changes or {})
        item.update(artifact_changes or {})
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            env = dict(TF_WORKSPACE=workspace, GITHUB_REF=f"refs/heads/{branch}", PRIVATE_REPOSITORY="true",
                       GITHUB_REPOSITORY_ID="10", GITHUB_SHA=SHA, REVIEWED_COMMIT=SHA,
                       REVIEWED_RUN_ID="123", GITHUB_OUTPUT=str(output))
            env.update(env_changes)
            with patch.dict(os.environ, env), patch.object(artifact, "api", side_effect=[
                run, {"jobs": [{"name": "plan", "status": "completed", "conclusion": plan_job}]},
                {"total_count": count, "artifacts": [item] if count else []}
            ]) as api:
                artifact.source()
                self.assertEqual([c.args[0] for c in api.call_args_list],
                                 ["runs/123", "runs/123/attempts/1/jobs", f"runs/123/artifacts?name={name}"])
                self.assertIn(f"name={name}\n", output.read_text())

    def test_source_and_immutable_artifact_identity(self):
        self.check(EXPECTED_ARTIFACT_ID="11")

    def test_prod_accepts_its_main_plan(self):
        self.check(workspace="prod", branch="main", EXPECTED_ARTIFACT_ID="11")

    def test_source_rejects_foreign_environment_branch_or_artifact(self):
        for workspace, branch, other, other_branch in (
            ("dev", "development", "prod", "main"), ("prod", "main", "dev", "development")
        ):
            for change in ({"run_changes": {"display_title": f"Deploy {other} / plan"}},
                           {"run_changes": {"head_branch": other_branch}},
                           {"artifact_changes": {"name": f"{other}-plan-123-1"}}):
                with self.subTest(target=workspace, change=change), self.assertRaises(artifact.ReleaseError):
                    self.check(workspace=workspace, branch=branch, **change)

    def test_plan_upload_is_scoped_to_the_selected_environment(self):
        publish = WORKFLOW.split("      - name: Cifrar el plan revisado", 1)[1].split("      - &cleanup", 1)[0]
        self.assertNotIn("        if:", publish)
        self.assertIn("name: ${{ inputs.environment }}-plan-${{ github.run_id }}-${{ github.run_attempt }}", publish)

    def test_rejects_invalid_run_and_artifact_metadata(self):
        for key, value in [
            ("id", 124), ("head_sha", "b" * 40), ("head_branch", "main"),
            ("repository", {"id": 22}), ("head_repository", {"id": 22}), ("status", "in_progress"),
            ("conclusion", "failure"), ("conclusion", "cancelled"), ("display_title", "Deploy dev / apply"),
            ("event", "pull_request"), ("path", ".github/workflows/other.yml"),
        ]:
            with self.subTest(key=key), self.assertRaises(artifact.ReleaseError):
                self.check(run_changes={key: value})
        for change in ({"count": 0}, {"EXPECTED_ARTIFACT_ID": "12"}, {"REVIEWED_RUN_ID": "../123"},
                       {"plan_job": "skipped"}, {"PRIVATE_REPOSITORY": "false"},
                       {"artifact_changes": {"workflow_run": {"id": 456}}},
                       {"artifact_changes": {"name": "other"}}, {"artifact_changes": {"expired": True}},
                       {"artifact_changes": {"expires_at": "2020-01-01T00:00:00Z"}}):
            with self.subTest(change=change), self.assertRaises(artifact.ReleaseError):
                self.check(**change)
