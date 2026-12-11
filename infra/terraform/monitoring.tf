# Alarms that email when the single server needs a person: the site is down,
# the disk or memory is nearly full, the CPU credits are running out, or the
# TLS certificate is about to expire. Each alarm also emails when it clears.
# What each one means and what to do: docs/ARCHITECTURE.md, section 7.

locals {
  # Must match NAMESPACE in infra/server/put_metrics.py.
  metrics_namespace = "IgeoCards"
}

# Email through SNS. Left unencrypted on purpose: CloudWatch can't publish to
# a topic encrypted with the AWS-managed SNS key, and an alarm name and state
# aren't sensitive. AWS emails a confirmation link once per subscription;
# nothing arrives until it is clicked (docs/DEPLOY.md).
resource "aws_sns_topic" "alerts" {
  name = "igeo-cards-alerts"
}

resource "aws_sns_topic_subscription" "alerts_email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# --- Is the site up? ---

# put_metrics.py requests https://<domain>/health through the public internet
# every 5 minutes, retrying for about a minute, and sends SiteUp = 1 or 0.
# Not a Route 53 health check: its metrics exist only in us-east-1, where the
# organization's region policy (UsEast1Partitional) blocks CloudWatch alarms
# and SNS. A 10-minute period holds two checks, so the site has been down
# for at least about 5 minutes before anyone is emailed. Missing data (a dead
# box, or a stopped timer) also alarms.
resource "aws_cloudwatch_metric_alarm" "site_down" {
  alarm_name          = "igeo-cards-site-down"
  alarm_description   = "https://${var.domain}/health is failing (or the server stopped reporting). Check over SSM: docker compose ps, docker compose logs api."
  namespace           = local.metrics_namespace
  metric_name         = "SiteUp"
  statistic           = "Maximum"
  period              = 600
  evaluation_periods  = 1
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# --- The machine (EC2's own metrics) ---

# AWS's checks on the host hardware and on the instance itself. Hardware
# failures need no alarm action: t3 instances have EC2's simplified automatic
# recovery on by default, which moves the instance to healthy hardware. This
# says it happened, or that the instance is stuck (kernel, full memory).
resource "aws_cloudwatch_metric_alarm" "status_check" {
  alarm_name          = "igeo-cards-status-check"
  alarm_description   = "EC2 status checks are failing. If it doesn't clear by itself, reboot the instance from the EC2 console."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.app.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  # A stopped instance reports nothing; the uptime alarm covers that.
  treat_missing_data = "notBreaching"
  alarm_actions      = [aws_sns_topic.alerts.arn]
  ok_actions         = [aws_sns_topic.alerts.arn]
}

# cpu_credits = "standard" (ec2.tf): with no credits left the box slows to
# its 20% baseline instead of billing extra. A low balance that stays low
# means the instance type is too small. A t3.medium holds at most 576.
resource "aws_cloudwatch_metric_alarm" "cpu_credits" {
  alarm_name          = "igeo-cards-cpu-credits-low"
  alarm_description   = "CPU credit balance is low; the server will slow to its baseline. Look at what is using CPU, or move to a bigger instance type."
  namespace           = "AWS/EC2"
  metric_name         = "CPUCreditBalance"
  dimensions          = { InstanceId = aws_instance.app.id }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = 100
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# --- Inside the machine (put_metrics.py, every 5 minutes) ---

# These treat missing data as breaching: a reporter that stopped must not look
# like a healthy server. 10-minute periods hold two reports, so one late run
# doesn't alarm.
resource "aws_cloudwatch_metric_alarm" "disk" {
  alarm_name          = "igeo-cards-disk-80"
  alarm_description   = "Root disk is over 80% (or the metrics timer stopped). docker system df; docker image prune -a; check Postgres size."
  namespace           = local.metrics_namespace
  metric_name         = "DiskUsedPercent"
  statistic           = "Maximum"
  period              = 600
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 80
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# Average over 20 minutes: model loading and embed_words spike memory for a
# short while on every deploy; staying high is what predicts the OOM killer.
resource "aws_cloudwatch_metric_alarm" "memory" {
  alarm_name          = "igeo-cards-memory-90"
  alarm_description   = "Memory has been over 90% for 20 minutes (or the metrics timer stopped). docker stats; consider a bigger instance."
  namespace           = local.metrics_namespace
  metric_name         = "MemoryUsedPercent"
  statistic           = "Average"
  period              = 600
  evaluation_periods  = 2
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 90
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# Certbot renews 30 days before expiry, so under 14 days left means renewal
# has been failing for two weeks. Let's Encrypt no longer emails expiry
# warnings, so this is the only one. An invalid certificate sends no value,
# which also alarms.
resource "aws_cloudwatch_metric_alarm" "certificate" {
  alarm_name          = "igeo-cards-cert-expiring"
  alarm_description   = "The TLS certificate expires in under 14 days, is invalid, or the metrics timer stopped. sudo certbot renew; see docs/DEPLOY.md."
  namespace           = local.metrics_namespace
  metric_name         = "CertDaysLeft"
  statistic           = "Minimum"
  period              = 3600
  evaluation_periods  = 1
  comparison_operator = "LessThanThreshold"
  threshold           = 14
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
