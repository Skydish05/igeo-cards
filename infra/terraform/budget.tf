# Created first, before anything that costs money. Activating advanced
# features removed the project spend limit (docs/AWS_SETUP.md, step 4), so
# this alert is the only cost guard. It only emails; it stops nothing.
resource "aws_budgets_budget" "monthly" {
  name         = "igeo-cards-monthly"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = format("%.1f", var.monthly_budget_usd)
  limit_unit   = "USD"

  # Credits and refunds left out, so the budget shows what the app really
  # costs even while the Free plan credits pay for it.
  cost_types {
    include_credit = false
    include_refund = false
  }

  dynamic "notification" {
    for_each = [50, 80, 100]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = [var.alert_email]
    }
  }

  # Warns before the month is over, while there's still time to act.
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}
