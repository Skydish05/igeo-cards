# Ubuntu 24.04: its own repositories have both Docker and the compose plugin
# (no binary downloaded from GitHub on boot), Canonical's images ship the SSM
# agent, and it matches the dev laptop.
data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

# The account's default VPC already has a public subnet in every zone. One
# instance doesn't need its own network yet (scaling stage 2 would).
data "aws_vpc" "default" {
  default = true
}

data "aws_subnet" "app" {
  vpc_id            = data.aws_vpc.default.id
  availability_zone = "${var.region}a"
  default_for_az    = true
}

resource "aws_security_group" "app" {
  name        = "igeo-cards-app"
  description = "HTTP and HTTPS in; no SSH (access is through SSM)."
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "http" {
  security_group_id = aws_security_group.app.id
  description       = "HTTP, redirected to HTTPS by Nginx and used by Certbot"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "https" {
  security_group_id = aws_security_group.app.id
  description       = "HTTPS"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

# Outbound is open: the box pulls from ECR, calls Gemini and Google sign-in,
# and talks to SSM and S3.
resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.app.id
  description       = "All outbound"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_instance" "app" {
  ami                    = data.aws_ssm_parameter.ubuntu.value
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnet.app.id
  vpc_security_group_ids = [aws_security_group.app.id]
  iam_instance_profile   = aws_iam_instance_profile.instance.name

  # t3 is burstable. "unlimited" (the default) bills extra when the CPU
  # credits run out; "standard" slows the box down instead. The CPU credit
  # alarm (hardening item) says when to resize.
  credit_specification {
    cpu_credits = "standard"
  }

  metadata_options {
    # IMDSv2 only: a stolen-request (SSRF) bug can't read the role's
    # credentials with a plain GET.
    http_tokens = "required"
    # 2, not 1: the API runs in a container, one network hop away from the
    # host, and its boto3 needs the instance role's credentials.
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 30
    encrypted   = true
  }

  # Docker and the compose plugin, from Ubuntu's repositories. The rest of the
  # setup (swap, log rotation, the stack itself) comes with the deploy and
  # hardening items.
  user_data = <<-EOF
    #cloud-config
    package_update: true
    packages:
      - docker.io
      - docker-compose-v2
    runcmd:
      - systemctl enable --now docker
  EOF

  tags = {
    Name = "igeo-cards"
  }

  lifecycle {
    # The SSM parameter points at a newer image every few weeks. Without
    # this, each one would make Terraform replace the server, and with it
    # the Postgres data on its disk.
    ignore_changes = [ami]

    # Postgres lives on this disk until the nightly backup (phase 4) exists.
    # Removing this line is the deliberate step before a destroy.
    prevent_destroy = true
  }
}

# A fixed public address, so the DNS record survives a stop and start.
resource "aws_eip" "app" {
  domain   = "vpc"
  instance = aws_instance.app.id

  tags = {
    Name = "igeo-cards"
  }
}
