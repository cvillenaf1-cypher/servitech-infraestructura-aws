terraform {
  backend "s3" {
    # Conservar la clave histórica: cambiarla movería el estado implícitamente.
    key                  = "lab09/dev/terraform.tfstate"
    workspace_key_prefix = "env:"
    encrypt              = true
    use_lockfile         = true
  }
}
