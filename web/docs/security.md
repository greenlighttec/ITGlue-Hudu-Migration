# Security controls

Generated from `controls.yaml` by `render.py`. This shows alignment with the frameworks. It is not a certification.

## Tenants are separated in the database

- **Protects:** Every tenant's connections, migrations, items, issues, costs, people and logs
- **How:** Row-level security enabled and forced on every table, one policy per command, identity only from the token's `sub`. The API connects without rights and switches to a restricted role per request. In Storage every path begins with the tenant, and a policy ties it to the caller.
- **Enforced in:** Database
- **Test:** rls.sql (cross-tenant), test_api::test_tenants_are_separate

## No default access, no elevated functions

- **Protects:** Data against mistakes in new tables and functions
- **How:** Nothing granted to PUBLIC or anon, default privileges revoked, no SECURITY DEFINER, pinned search_path, helpers in an unexposed schema, encrypted key columns not selectable by users. The tables are in a schema the Data API does not expose, and the Data API is off.
- **Enforced in:** Database
- **Test:** rls.sql (structure)

## Two-step sign-in for every change

- **Protects:** Stored API keys, migrations, people, API keys, exports of issues
- **How:** Restrictive policies require `aal2` for writes; logs and the issues download need it too. Creating or revoking API keys and inviting or removing people need a code entered in the last 15 minutes. A code works once: the API refuses a repeat, which Supabase Auth would accept.
- **Enforced in:** Database and API
- **Test:** rls.sql (aal1 vs aal2), test_api::test_aal1_can_look_but_not_touch, test_api::test_codes_work_once

## Short tokens and rotating sessions

- **Protects:** Accounts after a token leaks
- **How:** Supabase Auth signs ES256 access tokens of 10 minutes, kept in memory only; HS256 is refused. Refresh token in an HttpOnly, SameSite=Strict cookie, replaced on each use; an old one ends the session. Password change, two-step reset and removal from a tenant refuse all earlier tokens at once, access tokens included.
- **Enforced in:** API
- **Test:** test_api::test_only_tokens_of_this_supabase, test_api::test_refresh_rotates_and_reuse_ends_the_session, test_api::test_password_change_ends_sessions, test_api::test_reset_mfa

## Sign-in abuse

- **Protects:** Accounts against guessing
- **How:** Passwords are kept by Supabase Auth. Registration is off there, and an account without an invitation has no access here. Supabase checks Turnstile at sign-in; in production the API tests that and does not start without it. Limits per address and per account. An invitation to an existing account opens only with its own password.
- **Enforced in:** API
- **Test:** test_api::test_login_is_limited, test_api::test_captcha_must_be_on_in_production, test_api::test_uninvited_accounts_have_no_access, test_api::test_invites

## API keys never exceed their owner

- **Protects:** The API used by other systems
- **How:** Opaque, prefixed, stored as a hash, scoped, 365 days at most, revocable, last use shown. Per request the server exchanges the key for the owner's restricted identity, limited to the tenant the key was made for.
- **Enforced in:** Database and API
- **Test:** rls.sql (API key scopes and tenant), test_api::test_api_keys, test_api::test_api_keys_stay_in_their_tenant

## Hudu and IT Glue keys

- **Protects:** The keys that open all customer documentation
- **How:** AES-256-GCM, bound to their connection, never returned by the API, deleted after KEY_RETENTION_DAYS or on request. Only the container of a running migration receives them, over the internal network.
- **Enforced in:** API, database, launcher
- **Test:** test_api::test_keys_are_sealed, test_api::test_worker_protocol, rls.sql (worker, launcher)

## Copy of the IT Glue data during a migration

- **Protects:** Customer documentation in Storage and on the disk of a container
- **How:** Encrypted by the worker before upload with AES-256-GCM and a key per connection that Storage never has; moved or changed parts are noticed. Private bucket without any policy for people. Links to single files come from the worker API, for an hour, only for the connection of the running migration, and are logged without the link. Data on the container's disk is encrypted with a key that exists in memory only, except a large attachment while it is uploaded. Deleted when nothing is left to repeat, and in any case with the keys. The export in IT Glue is deleted too.
- **Enforced in:** Worker, launcher
- **Test:** test_migration::test_failed_items_are_repeated_alone, test_api::test_what_a_container_keeps, test_units::test_changed_or_moved_parts_are_noticed

## One locked-down container per migration

- **Protects:** Other tenants and the host
- **How:** Not root, read-only file system, no capabilities, limits on memory, CPU and processes, no database access and no Supabase key. Its token is valid for one run and one attempt, at an API of its own that the web cannot reach. On Kubernetes a namespace without secrets, and network rules that block private addresses.
- **Enforced in:** Containers, API, database
- **Test:** test_api::test_worker_protocol, test_api::test_what_a_container_keeps, test_launcher, rls.sql (worker), e2e_resume, deploy/kubernetes/test/run.sh

## Addresses the server may call

- **Protects:** The internal network
- **How:** Hudu addresses need https and must resolve to public addresses only; checked when saved and again by the worker. Exceptions by host name in PRIVATE_HUDU_HOSTS. Redirects never carry keys to another host.
- **Enforced in:** API and worker
- **Test:** test_api::test_private_addresses_are_refused

## Input checks

- **Protects:** API and worker
- **How:** Strict schemas that refuse unknown fields, page size limits, parameterized SQL. Export archives are never unpacked, and paths outside their folder are refused; CSV downloads cannot start formulas.
- **Enforced in:** API and worker
- **Test:** test_api::test_run_rules, test_units::test_export_paths_outside_are_refused, test_api::test_worker_protocol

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
- **How:** Sign-ins, failures, two-step events, people, API keys, stored keys, migrations, exports and reading of logs are recorded with person and address. Values of keys and tokens are never logged. Owners can read their tenant's log; nobody can change it. Logs of migrations are encrypted in Storage and deleted after LOG_RETENTION_DAYS.
- **Enforced in:** API and database
- **Test:** rls.sql (audit log, storage), test_api::test_what_a_container_keeps

## Secrets of the installation

- **Protects:** Supabase secret key, database, signing key, encryption key
- **How:** Files mounted per service, only where needed; made by setup.sh, ignored by git. The Supabase secret key is only in the worker API, the launcher and operator commands, never in the public API. The web page and the migrations get none.
- **Enforced in:** Containers
- **Test:** Reviewed in compose.yaml and deploy/kubernetes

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

- On Docker, the launcher can create any container through the Docker proxy, because Docker cannot limit that by image. It has no open port and takes no input from people, but whoever controls it controls the host. Use a dedicated Docker host. Kubernetes does not have this gap.
- On Docker, the DNS record of a Hudu address could change between the check and the call. Block private ranges for the `workers` network in the host firewall if tenants are not trusted. On Kubernetes the network rules do that.
- On Kubernetes, some network plugins apply the rules a moment after a pod starts; on k3s it took up to one second. The address check of the worker itself applies from the start.
- Supabase Auth limits attempts by address, and sees the address of this server for everyone. The limits per person's address are those of the API.
- Supabase accepts the refresh token before the current one, in case an answer was lost, and any used one within its reuse interval. Only older ones end the session.
- Names of items, issues and links between items are readable in the database. Contents, passwords and logs are not stored there.
- Traffic between the containers is not encrypted. On Docker, run all services on one host. On Kubernetes, use a network plugin that encrypts between nodes.
- The content security policy allows inline styles, which the progress bars need.
- There is no self-service password reset. The operator resets the password in Supabase, and two-step sign-in with `hudutools reset-mfa`.

## Accepted vulnerabilities

- **CVE-2026-137940**, accepted until 2027-03-31: Pillow: a division in ImageMath can crash the process. No fixed version exists. The code only opens and converts images and never imports ImageMath. Upgrade path: the first Pillow release that fixes it.
