"""One container, one run: checks, then the migration, then exit."""
from __future__ import annotations

import base64
import logging
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..api.security import check_hudu_url
from ..options import RunOptions
from .checks import run_checks
from .cloud import Cloud, CloudError, LogKeeper
from .engine import Cancelled, Context, Pool, Stage, now, run_graph
from .hudu import Hudu
from .itglue import ITGlue
from .plan import build
from .reporter import KeysExpired, Reporter, RunLost
from .store import Store

log = logging.getLogger("hudutools.worker")
CHECKS = "checks"


def run(reporter: Reporter, job: dict[str, Any], folder: Path, cloud: Any) -> tuple[str, str | None]:
    options = RunOptions.model_validate(job["options"])
    check_hudu_url(job["hudu_url"])  # again here: the address behind the name may have changed since it was saved
    store = Store(folder / "state.sqlite", cloud)
    store.start_run(job["run_id"])
    with Hudu(job["hudu_url"], job["hudu_key"]) as hudu, ITGlue(job["itglue_region"], job["itglue_key"]) as itglue:
        ctx = Context(options, itglue, hudu, store, folder, cloud, Pool("itglue", options.itglue_threads), Pool("hudu", options.hudu_threads))
        ctx.shared["hudu_url"] = job["hudu_url"]
        ctx.shared["data_key"] = base64.b64decode(job["data_key"])
        ctx.open_issues = set(job["open_issues"])
        stages = build(options)
        checks = Stage(CHECKS, "Start checks", lambda c, s: None, position=0, status="running", started_at=now())
        reporter.start(ctx, [checks, *stages])
        try:
            ready = run_checks(ctx, checks)
            checks.status, checks.finished_at = "completed" if ready else "completed_with_issues", now()
            if not ready:
                return "needs_input", None
            if job["mode"] == "check" and not options.autopilot:
                return "needs_input", None
            ctx.check_stop()
            run_graph(ctx, stages)
        except Cancelled:
            return "cancelled", None
        finally:
            ctx.read_pool.close()
            ctx.write_pool.close()
        failed = any(s.failed or s.status == "failed" or (s.status == "skipped" and s.error) for s in stages)
        if not failed:
            # Nothing left to repeat: drop the copy of the IT Glue data, keep only which item became which.
            store.forget_source()
        warned = failed or bool(ctx.open_issues)
        return ("completed_with_issues" if warned else "succeeded"), None


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    keeper = LogKeeper()
    logging.getLogger().addHandler(keeper)
    reporter = Reporter(os.environ["API_URL"], os.environ.pop("RUN_TOKEN"))

    def end(status: str, error: str | None) -> None:
        reporter.close()  # the last progress first; after finish() nothing is accepted any more
        keeper.finish()
        reporter.finish(status, error)

    try:
        job = reporter.call("GET", "/job")
        reporter.token = job["token"]
        cloud = Cloud(reporter, base64.b64decode(job["data_key"]))
        keeper.start(cloud, base64.b64decode(job["log_key"]), job["attempt"])
        log.info("run %s for %s", job["run_id"], urlsplit(job["hudu_url"]).hostname)
        status, error = run(reporter, job, Path(os.environ.get("DATA_DIR", "/data")), cloud)
        log.info("finished: %s", status)
        end(status, error)
        return 0
    except RunLost as exc:
        log.error("run not available: %s", exc)
        return 0 if reporter.stages else 1
    except KeysExpired:
        end("failed", "The stored API keys have expired. Enter them again, then start again")
        return 0
    except CloudError as exc:
        end("failed", f"{exc}. Start again to resume")
        return 0
    except Exception as exc:
        log.error("run failed: %s", type(exc).__name__, exc_info=not isinstance(exc, (ValueError, KeyError)))
        try:
            end("failed", f"Unexpected {type(exc).__name__}. Start again to resume; report it if it repeats")
        except Exception:
            return 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
