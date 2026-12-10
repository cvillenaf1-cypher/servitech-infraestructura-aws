import gzip
import io
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import terraform_plan_diagnostics as diagnostics


ROOT = Path(__file__).resolve().parents[1]
SECRET = "PrivateCanary"
ADDRESS = "aws_db_instance.postgres"


def diagnostic(summary, detail="", **attrs):
    return {"type": "diagnostic", "@level": "error", "diagnostic": {
        "severity": "error", "summary": summary, "detail": detail, **attrs,
    }}


class PlanDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "terraform"
        self.config.mkdir()
        (self.config / "database.tf").write_text('resource "aws_db_instance" "postgres" {\n}\n')
        self.addCleanup(diagnostics.aws_vocabulary.cache_clear)

    def render(self, out="", err=""):
        public = io.StringIO()
        with redirect_stdout(public):
            diagnostics.diagnose([("stdout", io.StringIO(out)), ("stderr", io.StringIO(err))], self.config)
        output = public.getvalue()
        for forbidden in (SECRET, "arn:", "123456789012", "AKIA", "::error::"):
            self.assertNotIn(forbidden, output)
        return output

    def test_multiline_json_and_iam_action_separate_from_api_operation(self):
        denied = diagnostic("reading S3", f"operation error \x1b[31mS3\x1b[0m:\nHeadBucket,\n"
                            f"https response error StatusCode: 403,\napi error AccessDenied:\n"
                            f"arn:aws:iam::123456789012:role/{SECRET} is not authorized to perform: s3:ListBucket",
                            address=f'{ADDRESS}["{SECRET}"]', snippet={"values": [SECRET]})
        for indent in (None, 2):
            with self.subTest(indent=indent):
                events = [denied, diagnostic("Unsupported attribute"), {"type": "change_summary", "@level": "info"}]
                output = self.render("\n".join(json.dumps(e, indent=indent) for e in events))
                for label in ("Evento JSON: diagnostic (error)", "Servicio: S3", "Operacion: HeadBucket",
                              "Accion IAM: ListBucket", "Codigo AWS: AccessDenied", "HTTP 403",
                              "IAM: permiso denegado", f"Recurso: {ADDRESS}", "Unsupported attribute",
                              "Ultima fase observada: resumen de cambios"):
                    self.assertIn(label, output)

    def test_invalid_variable_identifies_declared_name_without_exposing_value(self):
        (self.config / "variables.tf").write_text(
            'variable "api_stage_name" {\n  type = string\n}\n'
            'variable "database_app_secret_arn" {\n  type = string\n}\n',
            encoding="utf-8",
        )
        event = diagnostic(
            "Invalid value for variable",
            f"The given value is not suitable for var.api_stage_name declared at variables.tf:1,1-25: {SECRET}",
            range={"filename": "environments/dev.tfvars", "start": {"line": 1}},
        )
        output = self.render(json.dumps(event))
        self.assertIn("Invalid value for variable", output)
        self.assertIn("Variable: api_stage_name", output)
        self.assertIn("Declaracion de variable: variables.tf:1", output)
        self.assertNotIn("database_app_secret_arn", output)
        self.assertNotIn(SECRET, output)
        self.assertNotIn("suitable for", output)

    def test_unknown_variable_name_is_not_published(self):
        output = self.render(json.dumps(diagnostic(
            "Invalid value for variable",
            f"The given value is not suitable for var.{SECRET}: {SECRET}",
        )))
        self.assertIn("Invalid value for variable", output)
        self.assertNotIn("Variable:", output)
        self.assertNotIn(SECRET, output)

    def test_services_and_sdk_error_codes(self):
        for service, operation, code in (
            ("EC2", "DescribeSubnets", "InvalidSubnetID.NotFound"),
            ("RDS", "DescribeDBInstances", "DBInstanceNotFound"),
            ("KMS", "DescribeKey", "KMSInvalidStateException"),
            ("CloudFront", "GetDistribution", "NoSuchDistribution"),
            ("API Gateway", "GetRestApi", "NotFoundException"),
            ("Secrets Manager", "GetSecretValue", "AccessDeniedException"),
            ("EventBridge", "DescribeEventBus", "ResourceNotFoundException"),
            ("Cognito Identity Provider", "DescribeUserPool", "TooManyRequestsException"),
        ):
            with self.subTest(service=service):
                message = f"operation error {service}:\n{operation}, Status Code: 400, api error {code}: {SECRET}"
                output = self.render(err=message)
                for label in ("Texto no estructurado: stderr", "Servicio: " + service,
                              "Operacion: " + operation, "Codigo AWS: " + code, "HTTP 400"):
                    self.assertIn(label, output)

    def test_local_cli_model_extends_vocabulary_without_invoking_aws(self):
        data = self.root / "awscli/botocore/data/ec2/2016-11-15"
        data.mkdir(parents=True)
        with gzip.open(data / "service-2.json.gz", "wt", encoding="utf-8") as model:
            json.dump({"operations": {"DescribeVolumes": {}}, "shapes": {
                "ExampleFault": {"exception": True, "error": {"code": "ExamplePublicError"}},
            }}, model)
        diagnostics.aws_vocabulary.cache_clear()
        with patch.object(shutil, "which", return_value=str(self.root / "aws")):
            output = self.render(err="operation error EC2: DescribeVolumes, api error ExamplePublicError")
        self.assertIn("Operacion: DescribeVolumes", output)
        self.assertIn("Codigo AWS: ExamplePublicError", output)

    def test_legacy_provider_and_separate_text_errors(self):
        err = (f"│ Error: reading RDS DB Instance {SECRET}: DBInstanceNotFound\n"
               "│ when calling the DescribeDBInstances operation. status code: 404\n"
               "│ Error: operation error\n│ EC2: DescribeVpcs, api error UnauthorizedOperation")
        first, second, _phase = self.render(err=err).splitlines()
        self.assertIn("Servicio: RDS; Operacion: DescribeDBInstances", first)
        self.assertIn("HTTP 404", first)
        self.assertIn("Servicio: EC2; Operacion: DescribeVpcs", second)
        self.assertNotIn("RDS", second)

    def test_unknown_event_or_fields_never_become_public_identifiers(self):
        unknown = diagnostic(SECRET, "operation error EC2: " + SECRET + ", api error " + SECRET,
                             address="aws_db_instance." + SECRET,
                             range={"filename": f"{SECRET}.tf", "start": {"line": 5}})
        for kind, label in (("diagnostic", "diagnostic"), ("log", "log"), (SECRET, "tipo no catalogado")):
            unknown["type"] = kind
            output = self.render(json.dumps(unknown))
            self.assertIn("Evento JSON: " + label, output)
            self.assertIn("Operacion: no catalogada", output)
            self.assertNotIn("Recurso:", output)
        output = self.render(json.dumps(diagnostic(SECRET)))
        self.assertIn("Evento JSON: diagnostic (error); causa sin clasificar", output)

    def test_error_envelopes_lifecycle_location_and_no_error_from_progress(self):
        loc = {"filename": "database.tf", "start": {"line": 1}}
        events = [
            {"type": "planned_change", "@message": "AccessDenied " + SECRET, "change": {"resource": SECRET}},
            {"type": "diagnostic", "@level": "warn", "diagnostic": {"severity": "warning", "detail": "NoSuchBucket"}},
            {"type": "diagnostic", "@level": "error", "@message": "Instance cannot be destroyed " + SECRET,
             "diagnostic": {"range": loc}},
            {"type": "apply_errored", "hook": {"resource": {"addr": ADDRESS}}, "@message": SECRET},
            {"@level": "error", "@message": "panic: " + SECRET},
        ]
        output = self.render("\n".join(map(json.dumps, events)))
        for expected in ("prevent_destroy", "database.tf:1", "Recurso: " + ADDRESS,
                         "apply_errored (error); causa sin clasificar", "fallo interno"):
            self.assertIn(expected, output)
        self.assertNotIn("AccessDenied", output)
        self.assertNotIn("NoSuchBucket", output)

    def test_malformed_json_unknown_stderr_and_empty_process(self):
        output = self.render('{"truncated":\n' + json.dumps(diagnostic("Error acquiring the state lock")),
                             err="AKIA0123456789ABCDEF ::error::" + SECRET)
        self.assertIn("Backend: bloqueo del estado", output)
        self.assertIn("Texto no estructurado: stderr; causa sin clasificar", output)
        self.assertIn("sin evento de error", self.render())

    def test_workflow_preserves_exit_status_and_removes_private_stderr(self):
        # Ejecutar el cuerpo real de Bash con un sustituto local; sin Terraform ni AWS.
        workflow = (ROOT / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
        step = workflow.split("      - name: Preparar plan privado\n", 1)[1].split("\n      - ", 1)[0]
        script = textwrap.dedent(step.split("        run: |\n", 1)[1])
        (self.root / "scripts").mkdir()
        shutil.copy(diagnostics.__file__, self.root / "scripts")
        stub = '''
terraform() {
  [[ "$(umask)" == 0077 ]] || return 90
  [[ " $* " == *" -no-color "* && " $* " == *" -json "* ]] || return 91
  case "$1" in
    plan)
      printf '%s\\n' "$TF_CONFIG_JSON" >&2
      printf '{"type":"diagnostic","diagnostic":{"severity":"error","summary":"Unsupported attribute"}}\\n'
      printf 'private plan' > "$TF_PLAN_FILE"
      return "$RESULT" ;;
    show) cat "$TF_PLAN_FILE" ;;
    *) return 92 ;;
  esac
}
'''
        (self.config / "test.sh").write_text(stub + script, encoding="utf-8", newline="\n")
        bash = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else "bash"
        for status in (17, 0):
            env = dict(os.environ, RUNNER_TEMP=".", TF_WORKSPACE="dev", TF_PLAN_FILE="plan", TF_PLAN_JSON="plan.json",
                       TF_CONFIG_FILE="config", TF_CONFIG_JSON=SECRET, TF_PRIVATE_LOG="log", RESULT=str(status))
            proc = subprocess.run([bash, "-eo", "pipefail", "test.sh"], cwd=self.config, env=env,
                                  capture_output=True, text=True)
            output = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, status, output)
            self.assertEqual(list(self.config.glob("terraform-plan-stderr.*")), [])
            self.assertNotIn(SECRET, output)
            if status:
                self.assertIn("Unsupported attribute", output)
                self.assertFalse((self.config / "plan.json").exists())
            else:
                self.assertEqual(output, "")
                self.assertEqual((self.config / "plan.json").read_text(), "private plan")


    def test_apply_failure_emits_only_safe_diagnostics_and_preserves_exit_status(self):
        workflow = (ROOT / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
        marker = "      - name: Aplicar exclusivamente el plan comprobado\\n"
        self.assertIn(marker, workflow)
        step = workflow.split(marker, 1)[1].split("\\n      - ", 1)[0]
        script = textwrap.dedent(step.split("        run: |\\n", 1)[1])
        (self.root / "scripts").mkdir()
        shutil.copy(diagnostics.__file__, self.root / "scripts")
        terraform = self.root / "bin" / "terraform"
        terraform.write_text(
            "#!/usr/bin/env bash\\n"
            "printf '%s\\\\n' 'Error: creating VPC: operation error EC2: CreateVpc, Status Code: 400, api error InvalidParameterValue: "
            + SECRET
            + "'\\n"
            "printf '%s\\\\n' 'private stderr "
            + SECRET
            + "' >&2\\n"
            "exit 23\\n",
            encoding="utf-8",
            newline="\\n",
        )
        terraform.chmod(0o700)
        env = dict(
            os.environ,
            PATH=str(self.root / "bin") + os.pathsep + os.environ["PATH"],
            TF_PLAN_FILE=str(self.root / "servitech.tfplan"),
            TF_PLAN_JSON=str(self.root / "servitech-plan.json"),
            TF_CONFIG_FILE=str(self.root / "servitech.tfvars.json"),
            TF_PRIVATE_LOG=str(self.root / "servitech-terraform.log"),
            TF_APPLY_STDOUT=str(self.root / "terraform-apply.stdout"),
            TF_APPLY_STDERR=str(self.root / "terraform-apply.stderr"),
        )
        for key in ("TF_PLAN_FILE", "TF_PLAN_JSON", "TF_CONFIG_FILE", "TF_PRIVATE_LOG"):
            Path(env[key]).write_text("private", encoding="utf-8")
        proc = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", script],
            cwd=self.config,
            env=env,
            capture_output=True,
            text=True,
        )
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 23, output)
        self.assertIn("Apply fallo (codigo de salida 23)", output)
        self.assertIn("Proveedor AWS: fallo de API", output)
        self.assertIn("Servicio: EC2", output)
        self.assertIn("Codigo AWS: InvalidParameterValue", output)
        self.assertNotIn(SECRET, output)
        for key in ("TF_PLAN_FILE", "TF_PLAN_JSON", "TF_CONFIG_FILE", "TF_PRIVATE_LOG",
                    "TF_APPLY_STDOUT", "TF_APPLY_STDERR"):
            self.assertFalse(Path(env[key]).exists(), key)
