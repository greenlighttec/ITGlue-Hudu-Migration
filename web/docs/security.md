# Security controls

Generated from `controls.yaml` by `render.py`. This shows alignment with the frameworks. It is not a certification.

## Tenants are separated in the database

- **Protects:** Every tenant's connections, migrations, issues, costs, people and logs
- **How:** Row-level security enabled and forced on every table, one policy per command, identity only from the token's `sub`. The API connects without rights and switches to a restricted role per request.
- **Enforced in:** Database
- **Test:** rls.sql (cross-tenant), test_api::test_tenants_are_separate

## No default access, no elevated functions

- **Protects:** Data against mistakes in new tables and functions
- **How:** Nothing granted to PUBLIC, default privileges revoked, no SECURITY DEFINER, pinned search_path, helpers in an unexposed schema, encrypted key columns and password hashes not selectable by users.
- **Enforced in:** Database
- **Test:** rls.sql (structure)

## Two-step sign-in for every change

- **Protects:** Stored API keys, migrations, people, API keys, exports of issues
- **How:** Restrictive policies require `aal2` for writes; the issues download needs it too. Creating or revoking API keys and inviting or removing people need a code entered in the last 15 minutes. A code works once.
- **Enforced in:** Database and API
- **Test:** rls.sql (aal1 vs aal2), test_api::test_aal1_can_look_but_not_touch, test_api::test_codes_work_once

## Short tokens and rotating sessions

- **Protects:** Accounts after a token leaks
- **How:** ES256 access tokens of 10 minutes kept in memory only. Refresh token in an HttpOnly, SameSite=Strict cookie, valid 7 days, replaced on each use; use of an old one ends the session. Password change, two-step reset and removal from a tenant end sessions.
- **Enforced in:** API
- **Test:** test_api::test_refresh_rotates_and_reuse_ends_the_session, test_api::test_password_change_ends_sessions, test_api::test_reset_mfa

## Sign-in abuse

- **Protects:** Accounts against guessing
- **How:** Argon2id hashes, no open registration, Turnstile checked by the server, limits per address and per account, 15 minutes of lock after 10 failures.
- **Enforced in:** API
- **Test:** test_api::test_login_is_limited

## API keys never exceed their owner

- **Protects:** The API used by other systems
- **How:** Opaque, prefixed, stored as a hash, scoped, 365 days at most, revocable, last use shown. Per request the server exchanges the key for the owner's restricted identity.
- **Enforced in:** Database and API
- **Test:** rls.sql (API key scopes), test_api::test_api_keys

## Hudu and IT Glue keys

- **Protects:** The keys that open all customer documentation
- **How:** AES-256-GCM, bound to their connection, never returned by the API, deleted after KEY_RETENTION_DAYS or on request. Only the container of a running migration receives them, over the internal network.
- **Enforced in:** API, database, launcher
- **Test:** test_api::test_keys_are_sealed, test_api::test_worker_protocol, rls.sql (worker, launcher)

## Copy of the IT Glue data during a migration

- **Protects:** Customer documentation on the server's disk
- **How:** One volume per connection. The password list is encrypted as it is unpacked, with a key that is not on the volume. The copy is deleted when nothing is left to repeat, and in any case when the keys expire. The export in IT Glue is deleted too.
- **Enforced in:** Worker, launcher
- **Test:** test_migration::test_failed_items_are_repeated_alone

## One locked-down container per migration

- **Protects:** Other tenants and the host
- **How:** Not root, read-only file system, no capabilities, limits on memory, CPU and processes, own network without the database. Its token is valid for one run and one attempt.
- **Enforced in:** Containers, API, database
- **Test:** test_api::test_worker_protocol, rls.sql (worker), e2e_resume

## Addresses the server may call

- **Protects:** The internal network
- **How:** Hudu addresses need https and must resolve to public addresses only; checked when saved and again by the worker. Exceptions by host name in PRIVATE_HUDU_HOSTS. Redirects never carry keys to another host.
- **Enforced in:** API and worker
- **Test:** test_api::test_private_addresses_are_refused

## Input checks

- **Protects:** API and worker
- **How:** Strict schemas that refuse unknown fields, page size limits, parameterized SQL. Export archives cannot write outside their folder; CSV downloads cannot start formulas.
- **Enforced in:** API and worker
- **Test:** test_api::test_run_rules, test_units::test_export_cannot_write_outside, test_api::test_worker_protocol

## Rate limits

- **Protects:** Availability and accounts
- **How:** Per address in the web server (429) and per user, address and account in the API. Threads and parallel migrations are capped per tenant.
- **Enforced in:** Web server, API, database
- **Test:** test_api::test_login_is_limited, test_api::test_run_rules

## Browser protection

- **Protects:** Signed-in people
- **How:** Strict content security policy, no framing, HSTS, no referrer. CORS only for listed origins, never reflected. The API description needs a sign-in. The page holds no secrets.
- **Enforced in:** Web server and API
- **Test:** test_api::test_cors, test_api::test_everything_needs_a_token

## Security log

- **Protects:** Traceability
- **How:** Sign-ins, failures, two-step events, reuse of old tokens, people, API keys, stored keys, migrations and exports are recorded with person and address. Values of keys and tokens are never logged. Owners can read their tenant's log; nobody can change it.
- **Enforced in:** API and database
- **Test:** rls.sql (audit log)

## Secrets of the installation

- **Protects:** Database, signing key, encryption key
- **How:** Files mounted per service, only where needed; made by setup.sh, ignored by git. The web page and the workers get none.
- **Enforced in:** Containers
- **Test:** Reviewed in compose.yaml

## Dependencies and images

- **Protects:** Everything against known flaws
- **How:** Lock files, weekly updates by Dependabot, scans of Python, JavaScript and images on every change and every week. Medium and higher fail unless listed under accepted risks.
- **Enforced in:** CI
- **Test:** Workflow web.yml, job scan

## Alignment matrix

| Control | OWASP ASVS 5.0 (chapter) | OWASP API Security Top 10 2023 | NIST CSF 2.0 | CIS Controls v8 | SOC 2 TSC | ISO 27001:2022 Annex A |
|---|---|---|---|---|---|---|
| Tenants are separated in the database | V8 | API1, API3 | PR.AA-05 | 3.3, 6.8 | CC6.1, CC6.3 | 5.15, 8.3 |
| No default access, no elevated functions | V8, V13 | API3, API5 | PR.AA-05, PR.PS-01 | 3.3, 4.1 | CC6.1, CC6.3 | 8.2, 8.3, 8.9 |
| Two-step sign-in for every change | V6 | API2 | PR.AA-03 | 6.3, 6.5 | CC6.1 | 8.5, 5.17 |
| Short tokens and rotating sessions | V7, V9 | API2 | PR.AA-03 | 6.2 | CC6.1 | 8.5 |
| Sign-in abuse | V6 | API2, API6 | PR.AA-03 | 5.2 | CC6.1 | 5.17, 8.5 |
| API keys never exceed their owner | V6, V8 | API2, API5 | PR.AA-01 | 5.1, 6.8 | CC6.1 | 5.17, 8.3 |
| Hudu and IT Glue keys | V11, V14 | API3 | PR.DS-01 | 3.11, 3.4 | CC6.1, C1.2 | 8.24, 8.10 |
| Copy of the IT Glue data during a migration | V11, V14 | - | PR.DS-01 | 3.5, 3.11 | C1.2 | 8.10, 8.24 |
| One locked-down container per migration | V13 | API5 | PR.IR-01, PR.PS-01 | 4.1, 12.2 | CC6.1, CC6.6 | 8.22, 8.9 |
| Addresses the server may call | V4, V13 | API7, API10 | PR.IR-01 | 13.4 | CC6.6 | 8.20, 8.26 |
| Input checks | V1, V2, V5 | API4, API8 | PR.PS-06 | 16.10 | CC7.1, PI1.2 | 8.26, 8.28 |
| Rate limits | V2, V4 | API4 | PR.IR-04 | 13.10 | A1.1 | 8.6 |
| Browser protection | V3 | API8, API9 | PR.PS-01 | 16.7 | CC6.6 | 8.26 |
| Security log | V16 | - | PR.PS-04, DE.CM-09 | 8.2, 8.5 | CC7.2 | 8.15 |
| Secrets of the installation | V13 | API8 | PR.AA-01 | 16.1 | CC6.1 | 5.17, 8.24 |
| Dependencies and images | V15 | API8 | ID.RA-01, PR.PS-02 | 7.1, 16.4 | CC7.1, CC8.1 | 8.8, 8.29 |

HIPAA and PCI DSS are not mapped. Add them before a tenant whose documentation holds health or card data uses the tool.

## Known gaps

- The launcher can create any container through the Docker proxy, because Docker cannot limit that by image. It has no open port and takes no input from people, but whoever controls it controls the host. Use a dedicated Docker host.
- Between the check of a Hudu address and the call, its DNS record could change. Block private ranges for the `workers` network in the host firewall if tenants are not trusted.
- Except for the password list, the copy of the IT Glue data on the volume is not encrypted by the application, and the downloaded archive exists for the time it takes to download and unpack. Use an encrypted disk.
- Traffic between the containers on the Docker networks is not encrypted. Run all services on one host.
- The content security policy allows inline styles, which the progress bars need.
- There is no self-service password reset. An owner removes and invites again, or the operator resets two-step sign-in with `hudutools reset-mfa`.

## Accepted vulnerabilities

- **CVE-2026-137940**, accepted until 2027-03-31: Pillow: a division in ImageMath can crash the process. No fixed version exists. The code only opens and converts images and never imports ImageMath. Upgrade path: the first Pillow release that fixes it.
