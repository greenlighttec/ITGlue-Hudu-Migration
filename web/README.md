# Hudu Tools

A web service that moves IT Glue into Hudu. Many tenants, one container per migration, parallel threads, cost per thread.

- [Guide](docs/guide.md): install, use, every setting
- [Security controls](docs/security.md)

| Part | What | Why |
|---|---|---|
| `backend/` | Python, FastAPI. API, launcher and migration worker share one image. | The work is waiting for two APIs and rewriting HTML and images. Threads suit that, and the libraries for it are mature. |
| `frontend/` | React page. Uses only the public API. | |
| `db/` | PostgreSQL schema with row-level security, and its tests | The database itself keeps tenants apart. |

```
browser -> web (nginx) -> api -> db
                          ^      ^
   migration container ---+      launcher -> docker-proxy -> Docker
   (one per run) -> IT Glue, Hudu
```
