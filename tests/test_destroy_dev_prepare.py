import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# destroy_dev lee TF_PRIVATE_DIR al importarse; el test solo necesita un path temporal valido.
os.environ.setdefault("TF_PRIVATE_DIR", tempfile.gettempdir())

from scripts import destroy_dev


class DestroyPrepareTests(unittest.TestCase):
    def test_prepare_changes_only_five_root_module_guards(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tf = root / "terraform"
            nested = tf / "backup-destination"
            nested.mkdir(parents=True)

            (tf / "network.tf").write_text(
                'resource "aws_vpc" "main" {\n  lifecycle { prevent_destroy = true }\n}\n',
                encoding="utf-8",
            )
            (tf / "database.tf").write_text(
                'resource "aws_db_instance" "postgres" {\n'
                '  deletion_protection    = true\n'
                '  skip_final_snapshot       = false\n'
                '  final_snapshot_identifier = "${local.name_prefix}-postgres-final"\n'
                '  deletion_window_in_days = 30\n'
                '  lifecycle { prevent_destroy = true }\n'
                '}\n',
                encoding="utf-8",
            )
            (tf / "cognito.tf").write_text(
                'resource "aws_cognito_user_pool" "servitech" {\n'
                '  deletion_protection = "ACTIVE"\n'
                '  lifecycle { prevent_destroy = true }\n'
                '}\n',
                encoding="utf-8",
            )
            (tf / "frontend.tf").write_text(
                'resource "aws_s3_bucket" "frontend" {\n}\n',
                encoding="utf-8",
            )
            (tf / "storage.tf").write_text(
                'resource "aws_s3_bucket" "evidencias" {\n}\n',
                encoding="utf-8",
            )
            (tf / "backup.tf").write_text(
                'resource "aws_kms_key" "backup" {\n'
                '  deletion_window_in_days = 30\n'
                '  lifecycle { prevent_destroy = true }\n'
                '}\n'
                'resource "aws_backup_vault" "local" {\n'
                '  force_destroy = false\n'
                '  lifecycle { prevent_destroy = true }\n'
                '}\n',
                encoding="utf-8",
            )
            (tf / "api.tf").write_text(
                'resource "aws_api_gateway_account" "regional_logs" {\n'
                '  depends_on = [aws_api_gateway_account.regional_logs]\n'
                '}\n',
                encoding="utf-8",
            )
            destination = nested / "main.tf"
            destination.write_text(
                'resource "aws_kms_key" "destination" {\n'
                '  lifecycle { prevent_destroy = true }\n'
                '}\n'
                'resource "aws_backup_vault" "destination" {\n'
                '  lifecycle { prevent_destroy = true }\n'
                '}\n',
                encoding="utf-8",
            )

            with (
                patch.object(destroy_dev, "TF", tf),
                patch.object(destroy_dev, "ROOT", root),
                patch.object(destroy_dev, "run") as mocked_run,
            ):
                destroy_dev.prepare()

            root_tf = "\n".join(
                path.read_text(encoding="utf-8")
                for path in tf.glob("*.tf")
            )
            self.assertEqual(root_tf.count("prevent_destroy = false"), 5)
            self.assertNotIn("prevent_destroy = true", root_tf)
            self.assertEqual(destination.read_text(encoding="utf-8").count(
                "prevent_destroy = true"
            ), 2)
            self.assertIn('deletion_protection    = false',
                          (tf / "database.tf").read_text(encoding="utf-8"))
            self.assertIn('deletion_protection = "INACTIVE"',
                          (tf / "cognito.tf").read_text(encoding="utf-8"))
            mocked_run.assert_called_once_with(["terraform", "fmt", "-recursive"])


if __name__ == "__main__":
    unittest.main()
