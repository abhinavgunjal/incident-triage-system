# Runbook: Object Storage S3 403 Access Denied
Services: media-processor, s3

## Symptoms
- Uploads and downloads fail with `botocore.exceptions.ClientError: An error occurred (403) when calling the GetObject operation: Forbidden` (`AccessDenied`).
- Preceded by an IAM policy deployment or KMS key rotation.

## Root Cause
Bucket policy, IAM task role permissions, or KMS `Decrypt`/`GenerateDataKey` grants are missing for the service's workload identity.

## Read-Only Diagnostic Steps
1. Check recent config diffs and deploys for IAM role ARN or bucket prefix changes.
2. Inspect error attributes for `AccessDenied` vs KMS key permission denial.

## Mitigation and Recovery
- Restore the required `s3:GetObject`, `s3:PutObject`, and `kms:Decrypt` statements on the workload IAM role.
- Validate read/write smoke probe returns HTTP `200`.
