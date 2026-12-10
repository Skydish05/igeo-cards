# The hosted zone came with the domain registration (docs/AWS_SETUP.md,
# step 7), so it is looked up, not managed: destroying it would break the
# domain's name servers.
data "aws_route53_zone" "main" {
  name = var.domain
}

resource "aws_route53_record" "apex" {
  zone_id = data.aws_route53_zone.main.zone_id
  name    = var.domain
  type    = "A"
  # Short while the setup is new, so a mistake is fixed in minutes.
  ttl     = 300
  records = [aws_eip.app.public_ip]
}

# Only redirects to the apex (Nginx), but it needs to resolve for that.
resource "aws_route53_record" "www" {
  zone_id = data.aws_route53_zone.main.zone_id
  name    = "www.${var.domain}"
  type    = "A"
  ttl     = 300
  records = [aws_eip.app.public_ip]
}
