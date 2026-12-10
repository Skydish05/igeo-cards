terraform {
  # 1.10 is the first version with S3-native state locking (use_lockfile).
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source = "hashicorp/aws"
      # The exact version is pinned by .terraform.lock.hcl; this only keeps
      # an upgrade to the next major version a deliberate change.
      version = "~> 6.0"
    }
  }

  # The bucket was made by hand (docs/AWS_SETUP.md, step 6): Terraform can't
  # keep its state in a bucket it creates itself. Credentials come from
  # AWS_PROFILE=igeo, never from this file.
  backend "s3" {
    bucket       = "igeo-cards-tfstate-d042f22d"
    key          = "igeo-cards/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  # A guard against the wrong profile: the org has several accounts, and
  # applying this to First Principles or the management account would be a
  # silent mess. Terraform refuses to run against any other account.
  allowed_account_ids = var.allowed_account_ids

  default_tags {
    tags = {
      Project   = "igeo-cards"
      ManagedBy = "terraform"
    }
  }
}

# Route 53 publishes health check metrics only in us-east-1, so the uptime
# alarm and its email topic live there (monitoring.tf). Same account guard.
provider "aws" {
  alias               = "us_east_1"
  region              = "us-east-1"
  allowed_account_ids = var.allowed_account_ids

  default_tags {
    tags = {
      Project   = "igeo-cards"
      ManagedBy = "terraform"
    }
  }
}
