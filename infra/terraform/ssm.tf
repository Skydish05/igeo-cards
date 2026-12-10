# Parameter Store holds the server's config; deploy.sh turns everything under
# this prefix into the env file. Two owners, on purpose:
# - Terraform writes the plain values it already knows (below).
# - Secrets (JWT_SECRET, POSTGRES_PASSWORD, GEMINI_API_KEY) are SecureStrings
#   created by hand (docs/DEPLOY.md), so they never enter Terraform state.
locals {
  ssm_prefix = "/igeo-cards"
}

data "aws_caller_identity" "current" {}

resource "aws_ssm_parameter" "s3_bucket" {
  name  = "${local.ssm_prefix}/S3_BUCKET"
  type  = "String"
  value = aws_s3_bucket.photos.id
}

resource "aws_ssm_parameter" "ecr_registry" {
  name = "${local.ssm_prefix}/ECR_REGISTRY"
  type = "String"
  # The registry host, without the repository path.
  value = split("/", aws_ecr_repository.app["api"].repository_url)[0]
}
