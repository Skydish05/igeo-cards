variable "region" {
  description = "Where everything is built. Seoul, where the testers are (docs/ARCHITECTURE.md, open question 2)."
  type        = string
  default     = "ap-northeast-2"
}

variable "allowed_account_ids" {
  description = "The Igeo Cards account ID. Set in terraform.tfvars (git-ignored)."
  type        = list(string)
}

variable "alert_email" {
  description = "Where budget and monitoring alerts go. Set in terraform.tfvars (git-ignored): personal, not secret."
  type        = string

  # A forgotten placeholder would create a budget that alerts nobody.
  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be a real email address."
  }
}

variable "instance_type" {
  description = "t3.medium (4 GiB) for the first deploy; drop to t3.small if docker stats shows headroom (ARCHITECTURE.md, open question 3)."
  type        = string
  default     = "t3.medium"
}

variable "domain" {
  description = "Registered in Route 53 by hand; Nginx's config (infra/nginx/) uses the same name."
  type        = string
  default     = "igeocards.com"
}

variable "github_oidc_subject_prefix" {
  description = "The repository part of GitHub's OIDC sub claim; only this repository may assume the deploy role."
  type        = string
  # GitHub's immutable subject format (owner@owner_id/repo@repo_id), which this
  # repository uses: the numeric IDs are never reused, so a deleted or renamed
  # repository recreated under the same name can't take over the role.
  # Read it with: gh api repos/Skydish05/igeo-cards/actions/oidc/customization/sub
  default = "repo:Skydish05@166735627/igeo-cards@1436424573"
}

variable "stop_server_at_usd" {
  description = "Actual monthly spend at which AWS Budgets stops the EC2 instance by itself (budget.tf)."
  type        = number
  default     = 80
}

variable "monthly_budget_usd" {
  description = "Monthly budget. Emails at 50/80/100% of actual spend and 100% of forecast."
  type        = number
  default     = 40
}
