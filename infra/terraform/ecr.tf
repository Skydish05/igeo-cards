locals {
  # One repository per image that CI builds (.github/workflows/ci.yml).
  images = toset(["api", "model"])
}

resource "aws_ecr_repository" "app" {
  for_each = local.images
  name     = "igeo-cards/${each.key}"

  # Images are tagged with the commit SHA. Immutable tags mean a tag always
  # points at the same image, which a rollback to an older SHA relies on.
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "app" {
  for_each   = local.images
  repository = aws_ecr_repository.app[each.key].name

  # Each model-service image is several GB, and storage is billed per GB.
  # Five is enough to roll back a few deploys.
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last 5 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 5
      }
      action = { type = "expire" }
    }]
  })
}
