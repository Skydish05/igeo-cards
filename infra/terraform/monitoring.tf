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

# A second topic for the uptime alarm, which must live in us-east-1
# (versions.tf): an alarm can only notify a topic in its own region.
resource "aws_sns_topic" "alerts_us_east_1" {
  provider = aws.us_east_1
  name     = "igeo-cards-alerts"
}

resource "aws_sns_topic_subscription" "alerts_us_east_1_email" {
  provider  = aws.us_east_1
  topic_arn = aws_sns_topic.alerts_us_east_1.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# --- Is the site up? ---

# Checkers in several AWS regions request /health over HTTPS every 30 seconds,
# which covers DNS, Nginx, the API and its database connection in one check.
# It doesn't validate the certificate (put_metrics.py checks that).
resource "aws_route53_health_check" "site" {
  fqdn              = var.domain
  type              = "HTTPS"
  port              = 443
  resource_path     = "/health"
  enable_sni        = true
  request_interval  = 30
  failure_threshold = 3

  tags = {
    Name = "igeo-cards-health"
  }
}

resource "aws_cloudwatch_metric_alarm" "site_down" {
  provider          = aws.us_east_1
  alarm_name        = "igeo-cards-site-down"
  alarm_description = "https://${var.domain}/health is failing. Check the server over SSM: docker compose ps, docker compose logs api."
  namespace         = "AWS/Route53"
  metric_name       = "HealthCheckStatus"
  dimensions        = { HealthCheckId = aws_route53_health_check.site.id }
  statistic         = "Minimum"
  period            = 60
  # 3 minutes, so a deploy restarting the API doesn't page anyone.
  evaluation_periods  = 3
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  # No data from the health check means something is wrong with it.
  treat_missing_data = "breaching"
  alarm_actions      = [aws_sns_topic.alerts_us_east_1.arn]
  ok_actions         = [aws_sns_topic.alerts_us_east_1.arn]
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
