# Security controls

Generated from `docs/security-controls.yaml` by `tools/New-SecurityDoc.ps1`. States alignment, not certification.

| ID | Control | Protects | Implementation | Layer | Test |
|---|---|---|---|---|---|
| SC-01 | Secrets encrypted at rest | Hudu API key, IT Glue API key, webhook signing secret | Stored with ConvertFrom-SecureString (DPAPI on Windows, bound to the user and machine); prompts use Read-Host -AsSecureString. | Migration/Migration.Settings.ps1 (Read-SettingFromUser, ConvertTo-StoredSecret) | tests/Migration.Settings.Tests.ps1 "publishes the legacy session variables and decrypts keys" (stored value differs from plaintext) |
| SC-02 | No secrets in output | API keys, webhook secret, OTP secrets | Setup summary masks secrets; webhook body carries counts only; invalid-OTP warning no longer prints the value. | Migration.Settings.ps1, Migration.Webhook.ps1, Migration/Stages/Passwords.ps1 | tests/Migration.Webhook.Tests.ps1 "posts a signed phase_completed payload with counts and no secrets" |
| SC-03 | Signed outbound status webhooks | Integrity and authenticity of status messages; replay | HMAC-SHA256 over "<unix timestamp>.<body>" in X-Migration-Signature with X-Migration-Timestamp; unsigned delivery refused. | Migration/Migration.Webhook.ps1 (Get-MigrationWebhookSignature, Send-MigrationStatus) | tests/Migration.Webhook.Tests.ps1 (reference HMAC computed with openssl; refuses missing secret) |
| SC-04 | HTTPS-only webhook destination, no redirects | Status data in transit | URL must be absolute https://; Invoke-WebRequest -MaximumRedirection 0. | Migration/Migration.Webhook.ps1 (Test-MigrationWebhookUrl) | tests/Migration.Webhook.Tests.ps1 "refuses http:// URLs and unsigned delivery" |
| SC-05 | Least-surprise writes to existing Hudu data | Integrity of pre-existing Hudu layouts and assets | Existing layouts only get fields appended (never removed or retyped); collisions stop the run unless LayoutCollisionPolicy=Merge; updates re-send existing field values; ambiguous name matches are not written. | Public/Sync-HuduLayoutFields.ps1, Migration/Migration.Engine.ps1 | tests/Migration.Engine.Tests.ps1 (ambiguous match, collision stop, backfill) |
| SC-06 | API key scope check before changes | Partial migrations from under-scoped keys | Test-HuduAPIKeyScope / Test-ITGlueAPIKeyPasswordScope must pass before any stage runs. | ITGlue-Hudu-Migration.ps1, Public/PreFlightTests.ps1 | manual (requires live API) |
| SC-07 | Dependencies from a verified source, current versions | Supply chain of the HuduAPI module | HuduAPI installed/updated from PSGallery (latest stable, minimum 4.1.2) by default; fork only when selected. | Public/Init-OptionsAndLogs.ps1 (Set-ExternalModulesInitialized) | manual |
| SC-08 | Automated tests and static analysis in CI | Regressions in matching, state and signing logic | Pester suite and PSScriptAnalyzer (errors fail) on every push and pull request. | .github/workflows/tests.yml | the workflow itself |

## Alignment matrix

| ID | OWASP ASVS | OWASP API Top 10 | NIST CSF 2.0 | CIS v8 | SOC 2 TSC | ISO 27001:2022 Annex A |
|---|---|---|---|---|---|---|
| SC-01 | V6.4.1 |  | PR.DS-01 | 3.11 | CC6.1 | A.8.24 |
| SC-02 | V7.1.1 | API3:2023 | PR.DS-01 | 3.3 | CC6.1 | A.8.15 |
| SC-03 | V13.1.5 | API10:2023 | PR.DS-02 | 3.10 | CC6.7 | A.8.20 |
| SC-04 | V9.1.1 | API7:2023 | PR.DS-02 | 3.10 | CC6.7 | A.8.20 |
| SC-05 | V4.1.3 | API6:2023 | PR.DS-02 | 3.3 | CC8.1 | A.8.32 |
| SC-06 | V1.4.1 | API5:2023 | PR.AA-05 | 6.8 | CC6.3 | A.5.15 |
| SC-07 | V14.2.1 |  | ID.RA-01 | 16.4 | CC7.1 | A.8.8 |
| SC-08 | V1.1.1 |  | PR.PS-06 | 16.12 | CC8.1 | A.8.29 |
