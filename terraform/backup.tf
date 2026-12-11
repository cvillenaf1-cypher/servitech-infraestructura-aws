# Activar solo cuando se hayan acordado periodicidad y retención.
locals {
  # La copia usa la clave REAL de RDS. El parámetro opcional solo la comprueba.
  rds_backup_key_arn = aws_db_instance.postgres.kms_key_id
}
resource "aws_kms_key" "backup" {
  count                   = var.backup_configuration == null ? 0 : 1
  description             = "Cifrado del vault local de ServiTech"
  enable_key_rotation     = true
  deletion_window_in_days = var.allow_destroy_dev ? 7 : 30
  lifecycle { prevent_destroy = !var.allow_destroy_dev }
}

resource "aws_backup_vault" "local" {
  count         = var.backup_configuration == null ? 0 : 1
  name          = "${local.name_prefix}-backup"
  kms_key_arn   = aws_kms_key.backup[0].arn
  force_destroy = var.allow_destroy_dev
  lifecycle { prevent_destroy = !var.allow_destroy_dev }
}

resource "aws_iam_role" "backup" {
  count = var.backup_configuration == null ? 0 : 1
  name  = "${local.name_prefix}-backup"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "backup.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id } }
    }]
  })
}

data "aws_caller_identity" "current" {}

# Políticas oficiales: incluyen los permisos de snapshots RDS y seguimiento de S3.
resource "aws_iam_role_policy_attachment" "backup" {
  for_each = var.backup_configuration == null ? toset([]) : toset([
    "AWSBackupServiceRolePolicyForBackup", "AWSBackupServiceRolePolicyForS3Backup"
  ])
  role       = aws_iam_role.backup[0].name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/${each.value == "AWSBackupServiceRolePolicyForBackup" ? "service-role/" : ""}${each.value}"
}

resource "aws_iam_role_policy" "backup_copy" {
  count = var.backup_copy == null || var.backup_configuration == null ? 0 : 1
  role  = aws_iam_role.backup[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow", Action = "backup:CopyFromBackupVault"
        Resource = [
          "arn:${data.aws_partition.current.partition}:backup:${var.aws_region}:${data.aws_caller_identity.current.account_id}:recovery-point:*",
          "arn:${data.aws_partition.current.partition}:rds:${var.aws_region}:${data.aws_caller_identity.current.account_id}:snapshot:awsbackup:*"
        ]
        Condition = { "ForAllValues:ArnEquals" = { "backup:CopyTargets" = [var.backup_copy.destination_vault_arn] } }
      },
      { Effect = "Allow", Action = "backup:CopyIntoBackupVault", Resource = var.backup_copy.destination_vault_arn },
      # Limitar también los Allow amplios de la política administrada de Backup.
      { Effect = "Deny", Action = "backup:CopyIntoBackupVault", NotResource = var.backup_copy.destination_vault_arn },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:Encrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
        Resource = [aws_kms_key.backup[0].arn, local.rds_backup_key_arn, var.backup_copy.destination_kms_key_arn]
      },
      {
        Effect    = "Allow", Action = "kms:CreateGrant"
        Resource  = [aws_kms_key.backup[0].arn, local.rds_backup_key_arn, var.backup_copy.destination_kms_key_arn]
        Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" } }
      }
    ]
  })
}

resource "aws_iam_role_policy" "backup_local_kms" {
  count = var.backup_configuration == null ? 0 : 1
  role  = aws_iam_role.backup[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow", Action = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"]
        Resource = [aws_kms_key.backup[0].arn, local.rds_backup_key_arn]
      },
      {
        Effect    = "Allow", Action = "kms:CreateGrant", Resource = [aws_kms_key.backup[0].arn, local.rds_backup_key_arn]
        Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" } }
      }
    ]
  })
}

data "aws_kms_key" "rds_backup_source" {
  count  = var.backup_copy == null || var.backup_configuration == null ? 0 : 1
  key_id = local.rds_backup_key_arn
}

resource "aws_kms_key_policy" "backup" {
  count  = var.backup_configuration == null ? 0 : 1
  key_id = aws_kms_key.backup[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Sid       = "AccountAdministration", Effect = "Allow"
      Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root" }
      Action    = "kms:*", Resource = "*"
      }], var.backup_copy == null ? [] : [{
      Sid       = "DestinationCopy", Effect = "Allow"
      Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.backup_copy.destination_account_id}:root" }
      Action    = ["kms:Decrypt", "kms:DescribeKey", "kms:ReEncryptFrom"], Resource = "*"
      Condition = { StringEquals = { "aws:PrincipalOrgID" = var.backup_copy.organization_id } }
      }, {
      Sid       = "DestinationGrants", Effect = "Allow"
      Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.backup_copy.destination_account_id}:root" }
      Action    = ["kms:CreateGrant"], Resource = "*"
      Condition = {
        Bool         = { "kms:GrantIsForAWSResource" = "true" }
        StringEquals = { "aws:PrincipalOrgID" = var.backup_copy.organization_id }
      }
    }])
  })
}

resource "aws_backup_plan" "servitech" {
  count = var.backup_configuration == null ? 0 : 1
  name  = "${local.name_prefix}-rds-evidencias"
  rule {
    rule_name         = "rds-evidencias"
    target_vault_name = aws_backup_vault.local[0].name
    schedule          = var.backup_configuration.schedule
    start_window      = var.backup_configuration.start_window_minutes
    completion_window = var.backup_configuration.completion_window_minutes
    lifecycle { delete_after = var.backup_configuration.retention_days }
    dynamic "copy_action" {
      for_each = var.backup_copy == null ? [] : [var.backup_copy]
      content {
        destination_vault_arn = copy_action.value.destination_vault_arn
        lifecycle { delete_after = copy_action.value.retention_days }
      }
    }
  }
  lifecycle {
    precondition {
      condition = var.backup_copy == null ? true : (
        var.backup_copy.organizations_ready && var.backup_copy.regions_verified &&
        var.backup_copy.destination_account_id != data.aws_caller_identity.current.account_id &&
        startswith(var.backup_copy.destination_vault_arn, "arn:${data.aws_partition.current.partition}:") &&
        startswith(var.backup_copy.destination_kms_key_arn, "arn:${data.aws_partition.current.partition}:") &&
        (var.backup_copy.rds_source_kms_key_arn == null || local.rds_backup_key_arn == var.backup_copy.rds_source_kms_key_arn) &&
        data.aws_kms_key.rds_backup_source[0].key_manager == "CUSTOMER" && data.aws_kms_key.rds_backup_source[0].enabled
      )
      error_message = "La copia requiere Organizations habilitado, regiones compatibles y la CMK ACTUAL de RDS compartida; aws/rds no sirve. Migrar cifrado requiere un procedimiento separado, nunca reemplazar RDS aquí."
    }
  }
  depends_on = [aws_iam_role_policy_attachment.backup, aws_iam_role_policy.backup_copy, aws_iam_role_policy.backup_local_kms, aws_kms_key_policy.backup, aws_backup_vault_policy.local]
}

resource "aws_backup_vault_policy" "local" {
  count             = var.backup_configuration == null ? 0 : 1
  backup_vault_name = aws_backup_vault.local[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SourceRoleCopy", Effect = "Allow", Principal = { AWS = aws_iam_role.backup[0].arn }
        Action = "backup:CopyFromBackupVault", Resource = "*"
      },
      {
        Sid       = "NoForeignCopiesIntoSource", Effect = "Deny", Principal = "*"
        Action    = "backup:CopyIntoBackupVault", Resource = aws_backup_vault.local[0].arn
        Condition = { StringNotEquals = { "aws:PrincipalAccount" = data.aws_caller_identity.current.account_id } }
      }
    ]
  })
}

resource "aws_backup_selection" "servitech" {
  count        = var.backup_configuration == null ? 0 : 1
  name         = "rds-evidencias"
  plan_id      = aws_backup_plan.servitech[0].id
  iam_role_arn = aws_iam_role.backup[0].arn
  resources    = [aws_db_instance.postgres.arn, aws_s3_bucket.evidencias.arn]
  depends_on   = [aws_s3_bucket_versioning.evidencias, aws_s3_bucket_notification.evidencias]
}
