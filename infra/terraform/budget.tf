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

# The automatic circuit breaker. The alerts above only send email; if spend
# keeps climbing past twice the budget (something is wrong, not just a busy
# month), AWS Budgets stops the server by itself. Stopping keeps the disk and
# its Postgres data; start it again by hand once the cause is fixed. Billing
# data lags by hours, so this caps a runaway, it isn't an exact limit.
resource "aws_budgets_budget_action" "stop_server" {
  budget_name        = aws_budgets_budget.monthly.name
  action_type        = "RUN_SSM_DOCUMENTS"
  approval_model     = "AUTOMATIC"
  notification_type  = "ACTUAL"
  execution_role_arn = aws_iam_role.budget_action.arn

  action_threshold {
    action_threshold_type  = "ABSOLUTE_VALUE"
    action_threshold_value = var.stop_server_at_usd
  }

  definition {
    ssm_action_definition {
      action_sub_type = "STOP_EC2_INSTANCES"
      region          = var.region
      instance_ids    = [aws_instance.app.id]
    }
  }

  subscriber {
    address           = var.alert_email
    subscription_type = "EMAIL"
  }
}

data "aws_iam_policy_document" "budget_action_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }
    # Only budgets in this account can use the role (confused-deputy guard).
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "budget_action" {
  name               = "igeo-cards-budget-action"
  assume_role_policy = data.aws_iam_policy_document.budget_action_assume.json
}

# AWS's managed policy for this (AWSBudgetsActions_RolePolicyForResourceAdministrationWithSSM)
# may stop or start any EC2 or RDS instance. This one may only stop the app
# server, and only through SSM's stop automation.
data "aws_iam_policy_document" "budget_action" {
  statement {
    sid       = "StopTheServerViaSsm"
    actions   = ["ec2:StopInstances"]
    resources = [aws_instance.app.arn]
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "aws:CalledVia"
      values   = ["ssm.amazonaws.com"]
    }
  }
  statement {
    sid       = "ReadInstanceStatus"
    actions   = ["ec2:DescribeInstanceStatus"]
    resources = ["*"]
  }
  statement {
    sid     = "RunTheStopAutomation"
    actions = ["ssm:StartAutomationExecution"]
    resources = [
      "arn:aws:ssm:${var.region}::document/AWS-StopEC2Instance",
      "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:automation-execution/*",
      "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:automation-definition/AWS-StopEC2Instance:*",
    ]
  }
}

resource "aws_iam_role_policy" "budget_action" {
  name   = "igeo-cards-budget-action"
  role   = aws_iam_role.budget_action.id
  policy = data.aws_iam_policy_document.budget_action.json
}
