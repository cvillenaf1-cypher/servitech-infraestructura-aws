
resource "aws_db_subnet_group" "servitech" {
  name = "${local.name_prefix}-db-subnet-group"

  subnet_ids = [
    aws_subnet.private_data_a.id,
    aws_subnet.private_data_b.id
  ]

  tags = {
    Name = "${local.name_prefix}-db-subnet-group"
  }
}

resource "aws_db_instance" "postgres" {
  identifier = "${local.name_prefix}-postgres"

  # Versión fijada para garantizar reproducibilidad.
  engine         = "postgres"
  engine_version = "18.3"
  instance_class = "db.t4g.micro"
  db_name        = "servitech"
  port           = 5432

  allocated_storage = 20
  storage_type      = "gp3"
  storage_encrypted = true
  kms_key_id        = var.create_database_storage_kms_key ? aws_kms_key.database_storage[0].arn : var.database_storage_kms_key_arn

  username                    = "servitech_admin"
  manage_master_user_password = true

  db_subnet_group_name   = aws_db_subnet_group.servitech.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  publicly_accessible    = false
  multi_az               = true
  deletion_protection    = !var.allow_destroy_dev

  backup_retention_period   = 7
  skip_final_snapshot       = var.allow_destroy_dev
  delete_automated_backups = var.allow_destroy_dev
  final_snapshot_identifier = var.allow_destroy_dev ? null : "${local.name_prefix}-postgres-final"

  tags = {
    Name = "${local.name_prefix}-postgres"
  }

  # El cambio de CMK exige migrar/restaurar por separado, jamás reemplazar datos.
  lifecycle {
    prevent_destroy = !var.allow_destroy_dev

    precondition {
      condition = var.database_storage_kms_key_arn == null ? true : (
        data.aws_kms_key.database_storage[0].key_manager == "CUSTOMER" &&
        data.aws_kms_key.database_storage[0].enabled &&
        data.aws_kms_key.database_storage[0].key_usage == "ENCRYPT_DECRYPT" &&
        data.aws_kms_key.database_storage[0].key_spec == "SYMMETRIC_DEFAULT" &&
        startswith(var.database_storage_kms_key_arn, "arn:${data.aws_partition.current.partition}:kms:${var.aws_region}:${data.aws_caller_identity.current.account_id}:key/")
      )
      error_message = "La CMK debe ser CUSTOMER, simétrica de cifrado, habilitada y de la cuenta/región de RDS. No se reemplaza una instancia existente."
    }
  }
}

data "aws_kms_key" "database_storage" {
  count  = var.database_storage_kms_key_arn == null ? 0 : 1
  key_id = var.database_storage_kms_key_arn
}

# Solo para nuevas instalaciones; las políticas de claves externas no se sobrescriben.
resource "aws_kms_key" "database_storage" {
  count                   = var.create_database_storage_kms_key ? 1 : 0
  description             = "CMK de almacenamiento RDS ServiTech"
  enable_key_rotation     = true
  deletion_window_in_days = var.allow_destroy_dev ? 7 : 30

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Sid       = "SourceAdministration"
      Effect    = "Allow"
      Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root" }
      Action    = "kms:*"
      Resource  = "*"
      }], var.backup_copy == null ? [] : [
      {
        Sid       = "DestinationCopyUse"
        Effect    = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.backup_copy.destination_account_id}:root" }
        Action    = ["kms:Decrypt", "kms:DescribeKey", "kms:ReEncryptFrom"]
        Resource  = "*"
        Condition = { StringEquals = { "aws:PrincipalOrgID" = var.backup_copy.organization_id } }
      },
      {
        Sid       = "DestinationCopyGrants"
        Effect    = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${var.backup_copy.destination_account_id}:root" }
        Action    = ["kms:CreateGrant"]
        Resource  = "*"
        Condition = {
          Bool         = { "kms:GrantIsForAWSResource" = "true" }
          StringEquals = { "aws:PrincipalOrgID" = var.backup_copy.organization_id }
        }
      }
    ])
  })

  lifecycle {
    prevent_destroy = !var.allow_destroy_dev
  }
}
