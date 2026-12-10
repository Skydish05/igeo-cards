# The instance role: the server gets short-lived credentials from AWS, so no
# access key is ever stored on it. The API container's boto3 finds them
# through the instance metadata service (see the hop limit in ec2.tf).

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

# Not under the IAM path /managed/: the org's ManagedAccountSecurityControlPolicy
# protects that path, and Terraform couldn't change these roles there.
resource "aws_iam_role" "instance" {
  name               = "igeo-cards-instance"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

# SSM Session Manager instead of SSH: no port 22, no key pair to lose, and
# every session is logged by AWS.
resource "aws_iam_role_policy_attachment" "instance_ssm" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "instance" {
  # This one bucket only, and only what the app does: read, write and delete
  # objects, and list (for account deletion and backups).
  statement {
    sid       = "PhotosBucketList"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.photos.arn]
  }
  statement {
    sid       = "PhotosBucketObjects"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.photos.arn}/*"]
  }

  # Pull the app images. GetAuthorizationToken can't be limited to a
  # repository; the pull actions are.
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPull"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [for repo in aws_ecr_repository.app : repo.arn]
  }

  # deploy.sh reads its env file from Parameter Store, only under /igeo-cards/.
  # SecureStrings use the AWS-managed aws/ssm key, whose key policy lets SSM
  # decrypt for any role allowed to read the parameter: no KMS grant here.
  statement {
    sid     = "ReadAppParameters"
    actions = ["ssm:GetParametersByPath", "ssm:GetParameters", "ssm:GetParameter"]
    resources = [
      "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${local.ssm_prefix}",
      "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${local.ssm_prefix}/*",
    ]
  }

  # put_metrics.py sends disk, memory and certificate numbers. PutMetricData
  # can't be limited to a resource, only to a namespace.
  statement {
    sid       = "PutServerMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [local.metrics_namespace]
    }
  }
}

resource "aws_iam_role_policy" "instance" {
  name   = "igeo-cards-instance"
  role   = aws_iam_role.instance.id
  policy = data.aws_iam_policy_document.instance.json
}

resource "aws_iam_instance_profile" "instance" {
  name = "igeo-cards-instance"
  role = aws_iam_role.instance.name
}
