api_stage_name = "prod"
# Instalaciones nuevas: cifrado compatible con futura copia entre cuentas.
# Una RDS existente exige conservar su configuración real; no reemplazarla.
create_database_storage_kms_key = true
api_gateway_logging = {
  manage_regional_account = false
}
