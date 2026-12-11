import io
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import audit_dev_state as audit


SECRET = "canario_privado"
TYPES = {"aws_db_instance", "aws_vpc", "aws_subnet", "aws_security_group", "aws_s3_bucket",
         "aws_lambda_function", "aws_api_gateway_rest_api", "aws_kms_key"}
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/audit-dev-state.yml"
BASH = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else "bash"


class AuditTests(unittest.TestCase):
    def execute_audit(self, listing=b"", workspace=b"dev\n", rds=b'"available"', rds_error=b"", fail=None,
                      init_error=None, init_stdout=b""):
        schema = {"provider_schemas": {"registry.terraform.io/hashicorp/aws": {
            "resource_schemas": {name: {"description": SECRET} for name in TYPES}}}}
        responses = {
            ("terraform", "init", "-input=false", "-no-color", "-reconfigure", "-lockfile=readonly",
             "-backend-config=bucket=" + SECRET, "-backend-config=region=test"): b"",
            ("terraform", "workspace", "show"): workspace,
            ("terraform", "state", "list"): listing,
            ("terraform", "providers", "schema", "-json"): json.dumps(schema).encode(),
            ("aws", "rds", "describe-db-instances", "--db-instance-identifier", "servitech-dev-postgres",
             "--query", "DBInstances[0].DBInstanceStatus", "--output", "json", "--no-cli-pager",
             "--color", "off"): rds,
        }

        def fake_run(args, **kwargs):
            raw = init_stdout if args[0] == "terraform" and args[1] == "init" else responses[tuple(args)]
            if args[0] == "terraform":
                self.assertEqual(kwargs["stderr"], subprocess.PIPE)
                self.assertEqual(kwargs["env"].get("TF_WORKSPACE"), "dev")
                error = (init_error or SECRET.encode()) if args[1] == "init" and init_error is not None else (
                    SECRET.encode() if args[1] == fail else b"")
                if args[1] == "init":
                    self.assertEqual(kwargs["stdout"], subprocess.PIPE)
                else:
                    self.assertEqual(kwargs["stdout"], subprocess.PIPE)
            else:
                self.assertTrue(kwargs["capture_output"])
                error = rds_error
            return subprocess.CompletedProcess(args, 254 if error else 0, raw, error)

        out, err = io.StringIO(), io.StringIO()
        env = {"TF_WORKSPACE": "dev", "AWS_REGION": "test", "TF_STATE_BUCKET": SECRET, "TF_CONFIG_JSON": SECRET}
        with (patch.dict(os.environ, env), patch.object(audit.subprocess, "run", side_effect=fake_run) as cli,
              redirect_stdout(out), redirect_stderr(err)):
            code = audit.main()
        public = out.getvalue() + err.getvalue()
        for forbidden in (SECRET, "module.", "arn:", "123456789012", "AKIA", "[", "::error::"):
            self.assertNotIn(forbidden, public)
        return code, public, [call.args[0][1:] for call in cli.call_args_list if call.args[0][0] == "terraform"]

    def test_only_aggregates_and_reviewed_status_are_public(self):
        listing = "\n".join((
            "aws_db_instance." + SECRET,
            r'module.parent["arn:aws:iam::123456789012:role/test"].module.child[0].aws_subnet.foo["x.y\"]z"]',
            'aws_subnet.bar["::error::aws_vpc.fake"]', "aws_vpc.x",
            "module.m.data.aws_s3_bucket." + SECRET, "data.aws_security_group.reader",
            "terraform_data." + SECRET, "aws_kms_key.only_in_state", "aws_canario_privado.fake",
        ))
        code, public, calls = self.execute_audit(listing.encode())
        self.assertEqual(code, 0)
        self.assertEqual([call[0] for call in calls], ["init", "workspace", "state", "providers"])
        self.assertEqual(public.splitlines(), [
            "Total de instancias de recursos administrados: 7", "Cantidad por tipo AWS:",
            "  AWS (tipo fuera del esquema instalado): 1", "  aws_db_instance: 1", "  aws_kms_key: 1",
            "  aws_subnet: 2", "  aws_vpc: 1", "Presencia en el estado:", "  aws_db_instance: si",
            "  aws_vpc: si", "  aws_subnet: si", "  aws_security_group: no", "  aws_s3_bucket: no",
            "  aws_lambda_function: no", "  aws_api_gateway_rest_api: no", "RDS: existe=si; estado=available",
        ])

    def test_rds_can_exist_without_managed_state_entries(self):
        for listing in (b"", b"data.aws_db_instance.canario_privado\n"):
            with self.subTest(listing=bool(listing)):
                code, public, _ = self.execute_audit(listing)
                self.assertEqual(code, 0)
                self.assertIn("recursos administrados: 0", public)
                self.assertIn("aws_db_instance: no", public)
                self.assertIn("RDS: existe=si; estado=available", public)

    def test_missing_rds_and_inconclusive_queries_are_distinct(self):
        header = b"An error occurred (DBInstanceNotFound) when calling the DescribeDBInstances operation:"
        for prefix in (b"\n", b"aws: [ERROR]: "):
            code, public, _ = self.execute_audit(rds_error=prefix + header + SECRET.encode())
            self.assertEqual(code, 0)
            self.assertIn("RDS: existe=no; estado=no aplica", public)
        for reply in (b"AccessDenied\n" + header, b"expired credentials: AKIA" + SECRET.encode()):
            code, public, _ = self.execute_audit(rds_error=reply)
            self.assertEqual(code, 1)
            self.assertIn("no comprobados", public)
            self.assertNotIn("existe=no", public)

    def test_unexpected_rds_output_is_never_echoed(self):
        code, public, _ = self.execute_audit(rds=json.dumps(SECRET).encode())
        self.assertEqual(code, 0)
        self.assertIn("estado=no catalogado", public)
        for invalid in (b"null", b"{", b'{"value":"canario_privado"}'):
            code, public, _ = self.execute_audit(rds=invalid)
            self.assertEqual(code, 1)
            self.assertNotIn("existe=", public)

    def test_failed_reads_do_not_publish_partial_counts(self):
        cases = ({"workspace": b"canario_privado"}, {"fail": "init"}, {"fail": "state", "listing": b"aws_vpc.x"},
                 {"fail": "providers"}, {"listing": b'aws_vpc.x\nvalue="canario_privado"\n'})
        for case in cases:
            with self.subTest(case=list(case)):
                code, public, calls = self.execute_audit(**case)
                self.assertEqual(code, 1)
                self.assertNotIn("recursos administrados:", public)
                self.assertNotIn("rds", [call[0] for call in calls])
                if "workspace" in case:
                    self.assertNotIn("state", [call[0] for call in calls])

    def test_backend_errors_are_classified_without_leaking_private_output(self):
        cases = (
            (b"AccessDenied: " + SECRET.encode(), "Acceso denegado al backend S3"),
            (b"StatusCode: 403, api error Forbidden: Forbidden " + SECRET.encode(),
             "Acceso denegado al backend S3"),
            (b"AccessDenied kms:Decrypt " + SECRET.encode(), "permisos de descifrado KMS"),
            (b"NoSuchBucket " + SECRET.encode(), "bucket configurado"),
            (b"NoSuchKey " + SECRET.encode(), "objeto de estado esperado"),
            (b"PermanentRedirect " + SECRET.encode(), "región del backend S3"),
            (b"connection timed out " + SECRET.encode(), "establecer conexión"),
            (b"conditional request conflict .tflock " + SECRET.encode(), "archivo de bloqueo S3"),
        )
        for diagnostic, expected in cases:
            with self.subTest(expected=expected):
                # Terraform puede escribir el diagnóstico en stderr o stdout.
                if b"PermanentRedirect" in diagnostic or b"conditional request" in diagnostic:
                    code, public, _ = self.execute_audit(fail="init", init_stdout=diagnostic)
                else:
                    code, public, _ = self.execute_audit(fail="init", init_error=diagnostic)
                self.assertEqual(code, 1)
                self.assertIn(expected, public)
                self.assertNotIn(SECRET, public)

    def test_workflow_pins_dev_workspace_for_audit(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("TF_WORKSPACE: dev", workflow)
    def test_real_workflow_shell_cleans_private_directory_on_success_and_failure(self):
        body = textwrap.dedent(WORKFLOW.read_text(encoding="utf-8").split("        run: |\n")[1])
        stub = """
python() {
  [[ "$(umask)" == 0077 && "$TF_DATA_DIR" == "$TMPDIR/terraform" ]] || return 90
  mkdir -p "$TF_DATA_DIR"
  touch "$TF_DATA_DIR/private"
  return "$RESULT"
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "step.sh"
            script.write_text(stub + body, encoding="utf-8", newline="\n")
            for result in (0, 1):
                proc = subprocess.run([BASH, "-eo", "pipefail", "step.sh"], cwd=root, capture_output=True,
                                      env=dict(os.environ, RUNNER_TEMP=root.as_posix(), RESULT=str(result)))
                self.assertEqual(proc.returncode, result)
                self.assertEqual(proc.stdout + proc.stderr, b"")
                self.assertEqual(list(root.iterdir()), [script])

    def test_ref_guard_before_oidc_is_case_sensitive(self):
        before_oidc = WORKFLOW.read_text(encoding="utf-8").split("uses: aws-actions/configure-aws-credentials")[0]
        guard = before_oidc.split("        run: ", 1)[1].splitlines()[0]
        for ref in ("refs/heads/development", "refs/heads/Development", "refs/tags/development", "refs/heads/main"):
            proc = subprocess.run([BASH, "-c", guard], env=dict(os.environ, GITHUB_REF=ref))
            self.assertEqual(proc.returncode == 0, ref == "refs/heads/development")


if __name__ == "__main__":
    unittest.main()
