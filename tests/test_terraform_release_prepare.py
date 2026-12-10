import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import terraform_release


ACCOUNT = "694188424284"
REGION = "us-east-2"
VALID_SECRET_ARN = (
    "arn:aws:secretsmanager:us-east-2:694188424284:"
    "secret:servitech-dev-db-app-AbC123"
)


class TerraformReleasePrepareTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config_file = Path(temporary.name) / "servitech.tfvars.json"

    def environment(self, secret_arn=VALID_SECRET_ARN, config_json="{}"):
        commit = "a" * 40
        return {
            "TF_WORKSPACE": "dev",
            "GITHUB_REF": "refs/heads/development",
            "TF_OPERATION": "apply",
            "OIDC_ENVIRONMENT": "dev",
            "DEPLOYMENT_READY": "true",
            "AWS_ACCOUNT_ID": ACCOUNT,
            "AWS_ROLE_ARN": "arn:aws:iam::694188424284:role/servitech-dev-deploy",
            "AWS_REGION": REGION,
            "TF_STATE_BUCKET": "servitech-lab09-tfstate-694188424284-us-east-2",
            "DATABASE_APP_SECRET_ARN": secret_arn,
            "REVIEWED_COMMIT": commit,
            "GITHUB_SHA": commit,
            "REVIEWED_DIGEST": "b" * 64,
            "TF_CONFIG_JSON": config_json,
            "TF_CONFIG_FILE": str(self.config_file),
        }

    def run_prepare(self, secret_arn=VALID_SECRET_ARN, config_json="{}"):
        with patch.dict(os.environ, self.environment(secret_arn, config_json), clear=True):
            terraform_release.prepare()

    def test_both_operations_require_the_environment_branch(self):
        for workspace, branch, wrong_branch in (("dev", "development", "main"), ("prod", "main", "development")):
            for operation in ("plan", "apply"):
                with self.subTest(workspace=workspace, operation=operation):
                    env = self.environment(VALID_SECRET_ARN.replace("-dev-", f"-{workspace}-"),
                                           '{"api_gateway_logging":{"existing_cloudwatch_role_arn":"test-role"}}')
                    env.update(TF_WORKSPACE=workspace, TF_OPERATION=operation, GITHUB_REF=f"refs/heads/{branch}",
                               OIDC_ENVIRONMENT=f"{workspace}-plan" if operation == "plan" else workspace)
                    with patch.dict(os.environ, env, clear=True):
                        terraform_release.prepare()
                        os.environ["GITHUB_REF"] = f"refs/heads/{wrong_branch}"
                        with self.assertRaisesRegex(terraform_release.ReleaseError, "DEV exige development"):
                            terraform_release.prepare()

    def test_valid_secret_arn_is_accepted_and_written_to_private_config(self):
        self.run_prepare()
        saved = json.loads(self.config_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["database_app_secret_arn"], VALID_SECRET_ARN)
        self.assertEqual(self.config_file.stat().st_mode & 0o777, 0o600)

    def test_leading_or_trailing_whitespace_identifies_secret_without_echoing_it(self):
        for candidate in ("\t" + VALID_SECRET_ARN, VALID_SECRET_ARN + "\n"):
            with self.subTest(candidate="whitespace"):
                with self.assertRaises(terraform_release.ReleaseError) as caught:
                    self.run_prepare(candidate)
                self.assertIn("DATABASE_APP_SECRET_ARN", str(caught.exception))
                self.assertIn("espacios en blanco", str(caught.exception))
                self.assertNotIn(VALID_SECRET_ARN, str(caught.exception))

    def test_secret_must_match_account_region_and_workspace(self):
        invalid_arns = (
            VALID_SECRET_ARN.replace("us-east-2", "us-east-1"),
            VALID_SECRET_ARN.replace(ACCOUNT, "000000000000"),
            VALID_SECRET_ARN.replace("servitech-dev-", "servitech-prod-"),
            VALID_SECRET_ARN[:-6] + "abc12",
        )
        for candidate in invalid_arns:
            with self.subTest(candidate="mismatched or malformed ARN"):
                with self.assertRaises(terraform_release.ReleaseError) as caught:
                    self.run_prepare(candidate)
                self.assertIn("DATABASE_APP_SECRET_ARN", str(caught.exception))
                self.assertNotIn(candidate, str(caught.exception))

    def test_malformed_tf_config_json_names_the_secret_without_echoing_content(self):
        with self.assertRaises(terraform_release.ReleaseError) as caught:
            self.run_prepare(config_json='{"api_gateway_logging":')
        self.assertIn("TF_CONFIG_JSON", str(caught.exception))
        self.assertNotIn("api_gateway_logging", str(caught.exception))

    def test_tf_config_json_must_be_an_object(self):
        with self.assertRaises(terraform_release.ReleaseError) as caught:
            self.run_prepare(config_json='["not", "an", "object"]')
        self.assertIn("TF_CONFIG_JSON", str(caught.exception))

    def test_api_gateway_logging_must_be_an_object_with_only_supported_key(self):
        for config_json in (
            '{"api_gateway_logging": "invalid"}',
            '{"api_gateway_logging": {"unexpected": "sensitive-value"}}',
        ):
            with self.subTest(config_json="invalid api_gateway_logging"):
                with self.assertRaises(terraform_release.ReleaseError) as caught:
                    self.run_prepare(config_json=config_json)
                self.assertIn("TF_CONFIG_JSON.api_gateway_logging", str(caught.exception))
                self.assertNotIn("sensitive-value", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
