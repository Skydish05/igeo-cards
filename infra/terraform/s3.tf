# Photos, thumbnails and nightly DB backups (docs/ARCHITECTURE.md, data table).
resource "aws_s3_bucket" "photos" {
  # A generated suffix: bucket names are global, and the name shows up in
  # presigned URLs, so it shouldn't contain the account ID.
  bucket_prefix = "igeo-cards-photos-"
}

resource "aws_s3_bucket_public_access_block" "photos" {
  bucket = aws_s3_bucket.photos.id

  # Nothing is ever public: photos are served only through short-lived
  # presigned URLs.
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "photos" {
  bucket = aws_s3_bucket.photos.id

  # ACLs off: access is decided by IAM and the bucket policy only.
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "photos" {
  bucket = aws_s3_bucket.photos.id

  # SSE-S3 is the default for new buckets; stated here so it can't drift.
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "photos" {
  bucket = aws_s3_bucket.photos.id

  # Originals are kept 30 days for "this is wrong" reports and the eval, then
  # deleted: the privacy notice promises it. thumbs/ has no rule, because a
  # thumbnail lives as long as its card.
  rule {
    id     = "expire-originals"
    status = "Enabled"
    filter {
      prefix = "photos/"
    }
    expiration {
      days = 30
    }
  }

  rule {
    id     = "expire-backups"
    status = "Enabled"
    filter {
      prefix = "backups/"
    }
    expiration {
      days = 14
    }
  }

  # A phone that drops off mid-upload leaves invisible parts that still cost
  # storage.
  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

data "aws_iam_policy_document" "photos_bucket" {
  # Refuse plain HTTP, so photos never cross the network unencrypted.
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.photos.arn,
      "${aws_s3_bucket.photos.arn}/*",
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "photos" {
  bucket = aws_s3_bucket.photos.id
  policy = data.aws_iam_policy_document.photos_bucket.json

  # The public access block must exist first, or AWS may judge the policy
  # against a bucket that isn't locked down yet.
  depends_on = [aws_s3_bucket_public_access_block.photos]
}
