terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.70.0, < 7.0.0"
    }
  }
}

provider "aws" {
  region              = var.aws_region
  profile             = var.aws_profile
  allowed_account_ids = [var.primary_account_id]

  default_tags {
    tags = {
      Project     = "ServiTech"
      Environment = local.environment
      ManagedBy   = "Terraform"
    }
  }
}

# CloudFront exige que su certificado ACM esté en us-east-1.
provider "aws" {
  alias               = "us_east_1"
  region              = "us-east-1"
  profile             = var.aws_profile
  allowed_account_ids = [var.primary_account_id]

  default_tags {
    tags = {
      Project     = "ServiTech"
      Environment = local.environment
      ManagedBy   = "Terraform"
    }
  }
}
