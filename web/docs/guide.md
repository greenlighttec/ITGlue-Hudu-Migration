# Hudu Tools guide

Moves IT Glue into Hudu. You give it the address and API key of Hudu and an API key of IT Glue. It does the rest: it checks both systems, requests the IT Glue export, moves everything with many threads at once, and reports what needs a person.

## Install

Needs Docker with Compose 2.24 or later, and a proxy with a TLS certificate in front. Per migration, plan 2 GB of memory and free disk of twice the size of the IT Glue export.

```bash
./setup.sh
```

This makes `secrets/` and `.env`. Edit `.env`, put the Turnstile secret key in `secrets/turnstile_secret`, then:

```bash
docker compose up -d --build
```

```bash
docker compose run --rm migrate hudutools create-owner --tenant "Example MSP" --email owner@example.com
```

Back up `secrets/data_key` and the database. Without that file the stored API keys cannot be read.

### Settings of the installation (`.env`)

These are for the operator and have no page or API endpoint.

| Setting | Default | Purpose |
|---|---|---|
| `PUBLIC_URL` | - | Address people open. Used in invitation links. |
| `LISTEN` | `127.0.0.1:8080` | Address and port for your TLS proxy |
| `TRUSTED_PROXY` | `172.16.0.0/12` | Range of the proxy whose `X-Forwarded-For` is believed |
| `TURNSTILE_SITE_KEY` | - | Cloudflare Turnstile site key |
| `ALLOW_NO_CAPTCHA` | - | `yes` starts the API without Turnstile. Only for networks you trust. |
| `CORS_ORIGINS` | - | Other web pages that may call the API, comma separated |
| `MAX_WORKERS` | 8 | Migrations at the same time, all tenants together |
| `WORKER_MEMORY_MB`, `WORKER_CPUS` | 2048, 2 | Limits of one migration container |
| `KEY_RETENTION_DAYS` | 14 | Days until stored API keys and saved progress are deleted |
| `PRIVATE_HUDU_HOSTS` | - | Hudu servers on your own network, comma separated |

### Commands for the operator

Run them with `docker compose run --rm migrate hudutools ...`

| Command | Purpose |
|---|---|
| `create-owner --tenant NAME --email EMAIL` | Adds a tenant or another owner. Asks for the password. |
| `set-tenant --tenant NAME --rate 1.20 --currency USD --threads 16 --parallel 2` | Price of a thread hour, threads per migration, migrations at the same time |
| `reset-mfa --email EMAIL` | For a lost authenticator |

## Use

### Sign in

![Sign in](images/sign-in.png)

The first sign-in sets up two-step sign-in. API: `POST /auth/login`, `/auth/mfa/enroll`, `/auth/mfa/verify`.

### Home

![Home](images/home.png)

The tools, and the latest migrations. Every row opens. API: `GET /tools`, `GET /runs`.

### New migration

**1. Connect.** Both keys are tested before anything is stored. Keys used before are offered again until they expire. API: `POST /connections/test`, `POST /connections`.

![Connect](images/wizard-connect.png)

- Hudu: Admin, API Keys. Give the key access to passwords and to all companies.
- IT Glue: Account, Settings, API Keys. Turn on password access. The key must also be allowed to create an export.

**2. Choose.** All organizations or some, and the options below. The defaults suit a normal migration. API: `GET /options-schema`.

![Choose](images/wizard-choose.png)

**3. Check and start.** Confirm that you have a backup of Hudu. API: `POST /runs`.

![Check and start](images/wizard-start.png)

### Start checks

![Start checks](images/checks.png)

They change nothing. They look at the backup confirmation, both keys, archived companies that block names, layouts that look alike, the amount of data and the disk. When all pass and *Self-driving* is on, the migration starts by itself. Otherwise it waits and asks:

![Layout choice](images/layout-choice.png)

A choice sticks for repeats. API: `POST /runs/{id}/start` with `options.layout_decisions`.

### Progress

![Progress](images/progress.png)

API: `GET /runs/{id}`, `/runs/{id}/stages`.

- **Stop** finishes the items in progress. **Resume** continues there. API: `POST /runs/{id}/cancel`, `/start`.
- **Repeat what failed** touches only items that did not succeed. Start it as often as you like: nothing is created twice.
- When a container dies, a new one continues, up to three times.

### Issues

![Issues](images/issues.png)

Everything that needs a person, with links to both systems. API: `GET /runs/{id}/issues`, `PATCH /runs/{id}/issues/{issue}`, `GET /runs/{id}/issues.csv`.

### Threads and cost

![Threads and cost](images/threads.png)

`itglue-NN` threads read, `hudu-NN` threads write, both at the same time. Cost is the busy time of a thread times the rate of the tenant when the run started. Waiting for a rate limit is free. API: `GET /runs/{id}/threads`.

### Settings

| Page | Purpose | API |
|---|---|---|
| Connections | See, replace or delete stored keys | `GET /connections`, `PUT` and `DELETE /connections/{id}/keys` |
| People (owners) | Invite and remove. Links work once, for 30 minutes. | `/auth/invites`, `/auth/tenants/{id}/members` |
| API keys (owners) | Keys for other systems, with scopes and an end date | `/api-keys` |
| Audit log (owners) | Who did what | `GET /audit` |
| Password | Change it. Signs you out everywhere. | `POST /auth/password` |

![API keys](images/settings-api-keys.png)

### Keyboard

`h` home, `n` new migration, `m` migrations, `s` settings, `/` search, `?` list of keys.

## Migration options

On step 2 and 3 of the wizard; later on the *Options* tab. API: `options` in `POST /runs`.

<!-- options -->

**Start**

| Setting | API field | Default | Values | Purpose |
|---|---|---|---|---|
| Hudu backup taken | `backup_confirmed` | off | on, off | You have a current backup or snapshot of Hudu |
| Self-driving | `autopilot` | on | on, off | Start the migration as soon as the start checks pass, without waiting for a click |

**What to move**

| Setting | API field | Default | Values | Purpose |
|---|---|---|---|---|
| Locations | `locations` | on | on, off | Addresses of organizations, as assets |
| Domains as websites | `websites` | on | on, off | IT Glue domains become Hudu websites |
| Website monitoring | `website_monitoring` | on | on, off | Turn on SSL, DNS and Whois checks for websites this migration creates |
| Configurations | `configurations` | on | on, off | Devices and other configuration items, as assets |
| One layout per configuration type | `split_configurations` | off | on, off | For example Server and Workstation in place of one Configurations layout |
| Contacts | `contacts` | on | on, off | People at organizations, as assets |
| Flexible assets | `flexible_assets` | on | on, off | Each type becomes an asset layout |
| Skip integration layouts | `skip_integrator_layouts` | on | on, off | Skip flexible asset types whose name contains (auto) or (liongard) |
| Documents | `documents` | on | on, off | Become articles, with folders, images and working links |
| Passwords | `passwords` | on | on, off | With one-time code secrets, attached to the item they belong to |
| Passwords without a value | `empty_passwords` | skip | skip, placeholder | skip = report them; placeholder = create them with a marker value |
| SSL certificates | `ssl_certificates` | on | on, off | Into the layout used by HuduCertificateBot, when that layout exists |
| Attachments | `attachments` | on | on, off | Files on any item |
| Related items | `relations` | on | on, off | Relations between items |
| Archive what was archived in IT Glue | `archive` | on | on, off | Only items this migration created |

**Your own company**

| Setting | API field | Default | Values | Purpose |
|---|---|---|---|---|
| Internal documents to Global KB | `internal_docs_to_global_kb` | off | on, off | Put the internal company's documents in Hudu's Global KB |
| Internal company | `internal_organization` | - | text | IT Glue organization that is your own company. Only needed to move its documents to the Global KB |

**Names and layouts**

| Setting | API field | Default | Values | Purpose |
|---|---|---|---|---|
| Layout already exists | `on_layout_collision` | ask | ask, merge, separate | ask = stop after the start checks and let you choose per layout |
| Layout prefix | `layout_prefix` | - | text | Put in front of flexible asset and configuration layout names |
| Contacts layout | `contacts_layout` | Contacts | text | Name of the Hudu layout for contacts |
| Locations layout | `locations_layout` | Locations | text | Name of the Hudu layout for locations |
| Configurations layout | `configurations_layout` | Configurations | text | Name of the Hudu layout for configurations |
| SSL certificates layout | `ssl_layout` | SSL Certificates | text | Name of the layout HuduCertificateBot made |
| Custom IT Glue domains | `itglue_domains` | - | list | Extra host names whose links are rewritten |

**Threads**

| Setting | API field | Default | Values | Purpose |
|---|---|---|---|---|
| IT Glue threads | `itglue_threads` | 8 | 1 to 32 | Threads reading from IT Glue |
| Hudu threads | `hudu_threads` | 8 | 1 to 32 | Threads writing to Hudu |
| Delete the export afterwards | `delete_itglue_export` | on | on, off | Remove the export this run created in IT Glue once it is downloaded |

**Chosen on their own pages**

| Setting | API field | Default | Values | Purpose |
|---|---|---|---|---|
| Organizations | `organization_ids` | - | list | IT Glue organizations to migrate. Empty = all |
| Per-layout choices | `layout_decisions` | - | per layout | Combine with an existing layout or keep apart, for each layout that looks alike |
<!-- /options -->

## How items are matched

1. The id saved by an earlier run
2. The field *ITGlue ID*, or the id at the end of *ITGlue URL*, from any earlier migration
3. The same name in the same company, if there is exactly one that no other item uses
4. More than one: an issue, never a guess
5. None: a new item

Articles with text and passwords that already exist in Hudu are never overwritten. Items are only archived if they are archived in IT Glue and this tool created them.

## Not moved

- Checklists and flags
- Password folders, and passwords in a vault: they are listed as issues
- Configuration interfaces as separate items, and IP address management
- SSL certificates need the layout from HuduCertificateBot. Without it they are an issue.

## API

Everything on the pages uses the API under `/api/v1`; there is no other one. Send `Authorization: Bearer hdt_...` with a key from Settings. When signed in, `/api/v1/openapi.json` describes it.

```bash
curl -H "Authorization: Bearer $KEY" "https://tools.example.com/api/v1/runs?limit=20"
```

Lists return `items`, `total`, `limit` and `offset`; `limit` is 200 at most. Too many calls return `429`.

## Demo and tests

The demo has its own project and database and uses invented data. It stands in for IT Glue and Hudu.

```bash
./demo.sh
```

| Tests | Command |
|---|---|
| Engine, API | `cd backend && TEST_DB_PORT=55432 uv run pytest -n 8` |
| Database rules | `db/tests/run.sh` (build `db/tests` as `hudutools-pgtap` first) |
| Crash and repeat, in containers | `./demo.sh`, then `cd backend && uv run python tests/e2e_resume.py` |
| Browser, makes the pictures above | `./demo.sh`, then `cd frontend && npm run e2e` |
