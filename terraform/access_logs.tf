# CloudFront standard logging v2 admite CloudWatch sin ACL heredadas en S3.
resource "aws_cloudwatch_log_group" "cloudfront" {
  provider          = aws.us_east_1
  name              = "/aws/cloudfront/${local.name_prefix}"
  retention_in_days = var.log_retention_days
}
resource "aws_cloudwatch_log_delivery_source" "cloudfront" {
  provider     = aws.us_east_1
  name         = "${local.name_prefix}-cloudfront"
  log_type     = "ACCESS_LOGS"
  resource_arn = aws_cloudfront_distribution.frontend.arn
}
resource "aws_cloudwatch_log_delivery_destination" "cloudfront" {
  provider      = aws.us_east_1
  name          = "${local.name_prefix}-cloudfront"
  output_format = "json"
  delivery_destination_configuration {
    destination_resource_arn = aws_cloudwatch_log_group.cloudfront.arn
  }
}
resource "aws_cloudwatch_log_resource_policy" "cloudfront" {
  provider    = aws.us_east_1
  policy_name = "${local.name_prefix}-cloudfront-delivery"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow", Principal = { Service = "delivery.logs.amazonaws.com" }
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.cloudfront.arn}:*"
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:${data.aws_partition.current.partition}:logs:us-east-1:${data.aws_caller_identity.current.account_id}:*" }
      }
    }]
  })
}
resource "aws_cloudwatch_log_delivery" "cloudfront" {
  provider                 = aws.us_east_1
  delivery_source_name     = aws_cloudwatch_log_delivery_source.cloudfront.name
  delivery_destination_arn = aws_cloudwatch_log_delivery_destination.cloudfront.arn
  # Excluir IP, URI, cookies, query strings, cabeceras y cualquier token.
  record_fields = ["date", "time", "x-edge-location", "cs-method", "sc-status", "time-taken", "x-edge-result-type", "x-edge-request-id"]
  depends_on    = [aws_cloudwatch_log_resource_policy.cloudfront]
}

resource "aws_cloudwatch_log_group" "waf_api" {
  name              = "aws-waf-logs-${local.name_prefix}-api"
  retention_in_days = var.log_retention_days
}
resource "aws_cloudwatch_log_group" "waf_frontend" {
  provider          = aws.us_east_1
  name              = "aws-waf-logs-${local.name_prefix}-frontend"
  retention_in_days = var.log_retention_days
}
resource "aws_wafv2_web_acl_logging_configuration" "api" {
  resource_arn            = aws_wafv2_web_acl.api.arn
  log_destination_configs = [aws_cloudwatch_log_group.waf_api.arn]
  redacted_fields {
    single_header { name = "authorization" }
  }
  redacted_fields {
    single_header { name = "cookie" }
  }
  redacted_fields {
    single_header { name = "x-amz-security-token" }
  }
  redacted_fields {
    query_string {}
  }
  redacted_fields {
    uri_path {}
  }
}
resource "aws_wafv2_web_acl_logging_configuration" "frontend" {
  provider                = aws.us_east_1
  resource_arn            = aws_wafv2_web_acl.frontend.arn
  log_destination_configs = [aws_cloudwatch_log_group.waf_frontend.arn]
  redacted_fields {
    single_header { name = "authorization" }
  }
  redacted_fields {
    single_header { name = "cookie" }
  }
  redacted_fields {
    single_header { name = "x-amz-security-token" }
  }
  redacted_fields {
    query_string {}
  }
  redacted_fields {
    uri_path {}
  }
}
