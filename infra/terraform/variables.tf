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
  description = "Where budget alerts go. Set in terraform.tfvars (git-ignored): personal, not secret."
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

variable "github_repo" {
  description = "owner/name of the only repository allowed to assume the deploy role"
  type        = string
  default     = "Skydish05/igeo-cards"
}

variable "monthly_budget_usd" {
  description = "Monthly budget. Emails at 50/80/100% of actual spend and 100% of forecast."
  type        = number
  default     = 40
}
