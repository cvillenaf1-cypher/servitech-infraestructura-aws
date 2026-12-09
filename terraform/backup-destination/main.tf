# Root independiente: ejecutar posteriormente con credenciales de la cuenta de respaldo.
terraform {
  required_version = ">= 1.10.0"
  backend "s3" {
    key                  = "servitech/backup/terraform.tfstate"
    workspace_key_prefix = "env:"
    encrypt              = true
    use_lockfile         = true
  }
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 6.70.0, < 7.0.0" }
  }
}

variable "region" { type = string }
variable "destination_account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.destination_account_id))
    error_message = "La cuenta de destino requiere doce dígitos."
  }
}
variable "source_account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.source_account_id))
    error_message = "La cuenta de origen requiere doce dígitos."
  }
}
variable "organization_id" { type = string }
variable "source_backup_role_arn" { type = string }
variable "vault_name" { type = string }

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.destination_account_id]
}

data "aws_partition" "current" {}

resource "aws_kms_key" "destination" {
  description             = "Vault aislado ServiTech"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  lifecycle { prevent_destroy = true }
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DestinationAdministration", Effect = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.destination_account_id}:root" }
        Action    = "kms:*", Resource = "*"
      },
      {
        Sid       = "SourceBackupEncryption", Effect = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.source_account_id}:root" }
        Action    = ["kms:Decrypt", "kms:Encrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
        Resource  = "*"
        Condition = { StringEquals = { "aws:PrincipalOrgID" = var.organization_id, "aws:PrincipalArn" = var.source_backup_role_arn } }
      },
      {
        Sid       = "SourceBackupGrants", Effect = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.source_account_id}:root" }
        Action    = "kms:CreateGrant", Resource = "*"
        Condition = {
          Bool         = { "kms:GrantIsForAWSResource" = "true" }
          StringEquals = { "aws:PrincipalOrgID" = var.organization_id, "aws:PrincipalArn" = var.source_backup_role_arn }
        }
      }
    ]
  })
}

resource "aws_backup_vault" "destination" {
  name          = var.vault_name
  kms_key_arn   = aws_kms_key.destination.arn
  force_destroy = false
  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = terraform.workspace == "prod"
      error_message = "El destino de Backup usa exclusivamente el workspace prod y credenciales/estado de la segunda cuenta."
    }
    precondition {
      condition     = var.source_account_id != var.destination_account_id && can(regex("^o-[a-z0-9]+$", var.organization_id)) && can(regex("^arn:${data.aws_partition.current.partition}:iam::${var.source_account_id}:role/[A-Za-z0-9_+=,.@/-]+$", var.source_backup_role_arn))
      error_message = "Indica cuentas distintas, Organization ID y rol de Backup de la cuenta de origen."
    }
  }
}

resource "aws_backup_vault_policy" "destination" {
  backup_vault_name = aws_backup_vault.destination.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlySourceCopy", Effect = "Allow"
      Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.source_account_id}:root" }
      Action    = "backup:CopyIntoBackupVault", Resource = aws_backup_vault.destination.arn
      Condition = { StringEquals = { "aws:PrincipalOrgID" = var.organization_id, "aws:PrincipalArn" = var.source_backup_role_arn } }
    }]
  })
}

output "vault_arn" { value = aws_backup_vault.destination.arn }
output "kms_key_arn" { value = aws_kms_key.destination.arn }
