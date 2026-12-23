# Hudu Tools

A web service that moves IT Glue into Hudu. Many tenants, one container per migration, parallel threads, cost per thread.

- [Guide](docs/guide.md): install, use, every setting
- [Security controls](docs/security.md)

| Part | What | Why |
|---|---|---|
| `backend/` | Python, FastAPI. API, launcher and migration worker share one image. | The work is waiting for two APIs and rewriting HTML and images. Threads suit that, and the libraries for it are mature. |
| `frontend/` | React page. Uses only the public API. | |
| `db/` | Tables and row-level security for the Supabase database, and their tests | The database itself keeps tenants apart. |
| `supabase/` | A small local Supabase for the demo and the tests | |
| `deploy/kubernetes/` | The same services for a cluster, and their test | |

```
browser -> web (nginx) -> api --------> Supabase: Auth, database, Storage
                                            ^
migration container ---> worker-api --------+
  (one per run)                             |
  -> IT Glue, Hudu        launcher ---------+
                            -> Docker, or Kubernetes Jobs
```

A migration container keeps nothing. Its progress is in the database, and the IT Glue export stays encrypted in Storage: a thread fetches only the part with the file it needs.
