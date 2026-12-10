# Values the next items need. None is secret.

output "photos_bucket" {
  description = "S3_BUCKET for the API"
  value       = aws_s3_bucket.photos.id
}

output "ecr_repository_urls" {
  description = "Where deploy.yml pushes the images"
  value       = { for name, repo in aws_ecr_repository.app : name => repo.repository_url }
}

output "instance_id" {
  description = "For SSM: aws ssm start-session --target <id> --profile igeo"
  value       = aws_instance.app.id
}

output "public_ip" {
  description = "The Elastic IP that igeocards.com will point at"
  value       = aws_eip.app.public_ip
}

output "deploy_role_arn" {
  description = "role-to-assume for deploy.yml"
  value       = aws_iam_role.deploy.arn
}
