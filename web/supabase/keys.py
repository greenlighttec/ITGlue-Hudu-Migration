"""Makes the keys of a local Supabase for the demo and the tests: keys.py FOLDER. A real installation gets its keys from Supabase."""
from __future__ import annotations

import base64
import json
import secrets
import sys
import time
import uuid
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import ec


def b64(number: int) -> str:
    return base64.urlsafe_b64encode(number.to_bytes(32, "big")).rstrip(b"=").decode()


def main(folder: Path) -> None:
    if (folder / "publishable.env").exists():
        return
    (folder / "secrets").mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    point = key.public_key().public_numbers()
    kid = str(uuid.uuid4())
    public = {"kty": "EC", "crv": "P-256", "alg": "ES256", "use": "sig", "kid": kid, "x": b64(point.x), "y": b64(point.y), "key_ops": ["verify"]}
    private = {**public, "d": b64(key.private_numbers().private_value), "key_ops": ["sign", "verify"]}
    now = int(time.time())
    service, anon = (jwt.encode({"role": role, "iss": "supabase", "iat": now, "exp": now + 10 * 365 * 86400}, key, algorithm="ES256", headers={"kid": kid}) for role in ("service_role", "anon"))
    secret, publishable, password = f"sb_secret_{secrets.token_urlsafe(24)}", f"sb_publishable_{secrets.token_urlsafe(24)}", secrets.token_hex(24)
    # GoTrue wants a shared secret even when it signs with ES256. It is random, used for nothing, and the API refuses HS256.
    files = {
        "db.env": f"POSTGRES_PASSWORD={password}\nPGPASSWORD={password}\n",
        "auth.env": f"GOTRUE_JWT_KEYS={json.dumps([private])}\nGOTRUE_JWT_SECRET={secrets.token_hex(32)}\nGOTRUE_DB_DATABASE_URL=postgres://supabase_auth_admin:{password}@supabase-db:5432/postgres\n",
        "storage.env": f"JWT_JWKS={json.dumps({'keys': [public]})}\nANON_KEY={anon}\nSERVICE_KEY={service}\nAUTH_JWT_SECRET={secrets.token_hex(32)}\nDATABASE_URL=postgres://supabase_storage_admin:{password}@supabase-db:5432/postgres\n",
        # The gateway swaps the opaque keys for tokens, as the hosted one does.
        "gateway-keys.conf": f'map $http_apikey $key_token {{ default ""; "{secret}" "Bearer {service}"; "{publishable}" "Bearer {anon}"; }}\n'
                             f'map $http_authorization $caller_token {{ default $http_authorization; "" $key_token; "Bearer {secret}" $key_token; "Bearer {publishable}" $key_token; }}\n',
        "secrets/supabase_secret_key": secret, "secrets/db_owner_password": password, "secrets/db_api_password": secrets.token_hex(24), "secrets/db_launcher_password": secrets.token_hex(24), "publishable.env": f"SUPABASE_PUBLISHABLE_KEY={publishable}\n",
    }
    for name, text in files.items():
        path = folder / name
        path.write_text(text)
        path.chmod(0o644)  # the containers run as other users; the folder itself stays private


main(Path(sys.argv[1]))
