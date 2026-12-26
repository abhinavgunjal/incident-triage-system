# Runbook: TLS Certificate Expiry and Handshake Failure
Services: ingress-gateway, auth-service

## Symptoms
- Clients and internal callers fail with `ssl.SSLCertVerificationError: certificate verify failed: certificate has expired` or `x509: certificate has expired or is not yet valid`.
- TLS handshake errors spike uniformly across all HTTPS endpoints regardless of payload or database state.

## Root Cause
Automated ACME / cert-manager renewal failed or rotated a leaf certificate without reloading the ingress TLS secret.

## Read-Only Diagnostic Steps
1. Check ingress certificate expiration timestamps and cert-manager renewal events.
2. Verify recent config diffs for TLS secret name changes.

## Mitigation and Recovery
- Force certificate renewal via cert-manager and verify ingress secret reload.
- Confirm TLS handshake error rate drops to zero.
