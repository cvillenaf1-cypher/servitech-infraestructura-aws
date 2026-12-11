variable "primary_account_id" {
  description = "ID real de la misma cuenta principal para DEV y PROD; nunca la cuenta de Backup."
  type        = string
  nullable    = false
  validation {
    condition     = can(regex("^[0-9]{12}$", var.primary_account_id))
    error_message = "Indica los doce dígitos de la cuenta principal."
  }
}

variable "aws_region" {
  description = "Region principal donde se desplegara ServiTech"
  type        = string
  default     = "us-east-2"
}

variable "api_stage_name" {
  type    = string
  default = "dev"
  validation {
    condition     = contains(["dev", "prod"], var.api_stage_name) && var.api_stage_name == terraform.workspace
    error_message = "El stage debe coincidir con el workspace dev o prod. default está bloqueado."
  }
}

variable "lambda4_reserved_concurrency" {
  description = "-1 usa la concurrencia compartida; una reserva explícita debe permitir HTTP y Scheduler simultáneos."
  type        = number
  default     = -1
  validation {
    condition     = var.lambda4_reserved_concurrency == -1 || (var.lambda4_reserved_concurrency >= 2 && floor(var.lambda4_reserved_concurrency) == var.lambda4_reserved_concurrency)
    error_message = "Usa -1 o una reserva entera de al menos 2, sujeta a la cuota regional."
  }
}

variable "api_gateway_logging" {
  description = "Un único estado por cuenta/región puede gestionar el ajuste regional; los demás reutilizan el ARN ya configurado."
  type = object({
    manage_regional_account      = optional(bool, false)
    existing_cloudwatch_role_arn = optional(string)
  })
  default  = {}
  nullable = false
  validation {
    condition     = var.api_gateway_logging.manage_regional_account == (terraform.workspace == "dev")
    error_message = "DEV es el único estado propietario de los logs regionales de API Gateway; PROD debe reutilizar su rol."
  }
  validation {
    condition     = var.api_gateway_logging.existing_cloudwatch_role_arn == null || can(regex("^arn:[^:]+:iam::[0-9]{12}:role/.+$", var.api_gateway_logging.existing_cloudwatch_role_arn))
    error_message = "Indica el ARN real del rol regional existente, o null para que el propietario único lo cree."
  }
}

variable "database_storage_kms_key_arn" {
  description = "CMK existente para crear una instalación NUEVA. Cambiarla en una RDS existente exige migración separada y prevent_destroy bloquea su reemplazo."
  type        = string
  default     = null
  validation {
    condition     = var.database_storage_kms_key_arn == null || can(regex("^arn:[^:]+:kms:[^:]+:[0-9]{12}:key/[^:/]+$", var.database_storage_kms_key_arn))
    error_message = "Usa un ARN de clave KMS, no alias."
  }
}

variable "create_database_storage_kms_key" {
  description = "Crear una CMK para una instalación nueva; nunca activa una migración de RDS existente."
  type        = bool
  default     = false
  validation {
    condition     = !var.create_database_storage_kms_key || var.database_storage_kms_key_arn == null
    error_message = "Elige crear la CMK o reutilizar una existente, no ambas opciones."
  }
}

variable "operational_alarm_actions" {
  description = "ARN de acciones de alarma aprobadas. Vacío crea alarmas sin notificación externa."
  type        = list(string)
  default     = []
}

variable "log_retention_days" {
  description = "Retención común de logs; acuerdo actual: 14 días."
  type        = number
  default     = 14
  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.log_retention_days)
    error_message = "Usa una retención admitida por CloudWatch Logs."
  }
}

variable "sms_relevant_states" {
  description = "Estados de negocio aprobados que generan SMS. Vacío no envía SMS; requiere decisión del negocio."
  type        = set(string)
  default     = []
  validation {
    condition     = alltrue([for state in var.sms_relevant_states : length(trimspace(state)) > 0 && length(state) <= 60])
    error_message = "Los estados deben tener entre 1 y 60 caracteres."
  }
}

variable "backup_configuration" {
  description = "null deja Backup pendiente de acordar periodicidad y retención."
  type = object({
    schedule                  = string
    retention_days            = number
    start_window_minutes      = number
    completion_window_minutes = number
  })
  default = null
  validation {
    condition = var.backup_configuration == null ? true : (
      can(regex("^cron\\([^()[:space:]]+( [^()[:space:]]+){5}\\)$", var.backup_configuration.schedule)) &&
      var.backup_configuration.retention_days >= 1 && floor(var.backup_configuration.retention_days) == var.backup_configuration.retention_days &&
      var.backup_configuration.start_window_minutes >= 60 && floor(var.backup_configuration.start_window_minutes) == var.backup_configuration.start_window_minutes &&
      var.backup_configuration.completion_window_minutes >= 60 && floor(var.backup_configuration.completion_window_minutes) == var.backup_configuration.completion_window_minutes
    )
    error_message = "Define cron de Backup, retención positiva y ventanas de al menos 60 minutos."
  }
}

variable "backup_copy" {
  description = "Destino existente creado con backup-destination; confirmar requisitos fuera de esta configuración. No modifica el cifrado RDS."
  type = object({
    destination_account_id  = string
    destination_region      = string
    destination_vault_arn   = string
    destination_kms_key_arn = string
    rds_source_kms_key_arn  = optional(string)
    retention_days          = number
    organizations_ready     = bool
    regions_verified        = bool
    organization_id         = string
  })
  default = null
  validation {
    condition = var.backup_copy == null ? true : (
      can(regex("^[0-9]{12}$", var.backup_copy.destination_account_id)) &&
      can(regex("^arn:[^:]+:backup:${var.backup_copy.destination_region}:${var.backup_copy.destination_account_id}:backup-vault:.+$", var.backup_copy.destination_vault_arn)) &&
      can(regex("^arn:[^:]+:kms:${var.backup_copy.destination_region}:${var.backup_copy.destination_account_id}:key/.+$", var.backup_copy.destination_kms_key_arn)) &&
      (var.backup_copy.rds_source_kms_key_arn == null || can(regex("^arn:[^:]+:kms:[^:]+:[0-9]{12}:key/.+$", var.backup_copy.rds_source_kms_key_arn))) &&
      var.backup_copy.retention_days >= 1 && floor(var.backup_copy.retention_days) == var.backup_copy.retention_days &&
      can(regex("^o-[a-z0-9]+$", var.backup_copy.organization_id)) &&
      var.backup_copy.organizations_ready && var.backup_copy.regions_verified
    )
    error_message = "Los ARN deben coincidir con la cuenta y región de destino y la CMK real de RDS."
  }
  validation {
    condition     = var.backup_copy == null || var.backup_configuration != null
    error_message = "backup_copy requiere backup_configuration y confirmación externa de Organizations/regiones compatibles."
  }
}

variable "allow_destroy_dev" {
  description = "Habilita exclusivamente el procedimiento destructivo manual del workspace DEV."
  type        = bool
  default     = false
  validation {
    condition     = !var.allow_destroy_dev || terraform.workspace == "dev"
    error_message = "La destrucción explícita solo se permite en el workspace dev."
  }
}

variable "aws_profile" {
  description = "Perfil AWS opcional; null permite usar AWS_PROFILE o credenciales temporales de OIDC"
  type        = string
  default     = null
}

variable "project_name" {
  description = "Nombre del proyecto"
  type        = string
  default     = "servitech"
  validation {
    condition     = var.project_name == "servitech"
    error_message = "Los prefijos acordados son servitech-dev y servitech-prod."
  }
}

variable "database_app_secret_arn" {
  description = "ARN completo del secreto existente de servitech_app en Secrets Manager."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^arn:[^:]+:secretsmanager:[^:]+:[0-9]{12}:secret:[^:]+-[A-Za-z0-9]{6}$", var.database_app_secret_arn))
    error_message = "Indica el ARN completo del secreto, incluido el sufijo de Secrets Manager."
  }
  validation {
    condition     = can(regex("^arn:[^:]+:secretsmanager:${var.aws_region}:${var.primary_account_id}:secret:servitech-${terraform.workspace}[-/].+-[A-Za-z0-9]{6}$", var.database_app_secret_arn))
    error_message = "El secreto debe ser independiente por ambiente: misma cuenta/región y nombre servitech-dev-… o servitech-prod-… (también se admite /)."
  }
}

variable "database_app_secret_kms_key_arn" {
  description = "ARN de la clave KMS administrada por el cliente que cifra el secreto, si corresponde."
  type        = string
  default     = null

  validation {
    condition     = var.database_app_secret_kms_key_arn == null || can(regex("^arn:[^:]+:kms:[^:]+:[0-9]{12}:key/[^:/]+$", var.database_app_secret_kms_key_arn))
    error_message = "Indica el ARN de una clave KMS o usa null para aws/secretsmanager."
  }
}

variable "lambda4_event_bus_arn" {
  description = "ARN del bus EventBridge que integrara Jhonatan."
  type        = string
  default     = null
}

variable "frontend_domain" {
  description = "Dominio del portal y ID de una zona pública Route 53 existente. null conserva el dominio HTTPS de CloudFront."
  type = object({
    name    = string
    zone_id = string
  })
  default = null

  validation {
    condition = var.frontend_domain == null ? true : (
      can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.frontend_domain.name)) &&
      can(regex("^Z[A-Z0-9]+$", var.frontend_domain.zone_id))
    )
    error_message = "Indica un FQDN en minúsculas sin protocolo ni punto final y el ID de la zona Route 53, o null."
  }
}
