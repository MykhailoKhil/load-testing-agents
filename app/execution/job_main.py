"""Entry point of the Kubernetes Job pod: run the approved plan, then print the result and the artifacts on stdout.

The pod has no database, targets file or secrets store: everything arrives in its environment and one mounted file.
  SPEC_JSON, TARGET_BASE_URL, [AUTH_HEADER_NAME, AUTH_HEADER_VALUE], [USERS_FILE, USERS_ROWS], AIPTS_MAX_PROCESSES
Output markers (read from the pod log by app/execution/k8s.py):
  AIPTS_RESULT <json>      the result dict, as run_locust returns it
  AIPTS_ARTIFACTS <b64>    a tar.gz of the Locust CSV/HTML/log files
  AIPTS_ERROR <message>    instead of the two above when the run itself failed
"""
import base64
import io
import json
import os
import sys
import tarfile
from pathlib import Path

from app.execution.locust import run_locust
from app.schemas.execution_spec import TestRunSpec

MAX_ARTIFACT_BYTES = 8_000_000


def pack(out: Path) -> str:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for f in sorted(out.iterdir()):
            if f.is_file() and f.stat().st_size < MAX_ARTIFACT_BYTES:
                tar.add(f, arcname=f.name)
    return base64.b64encode(buf.getvalue()).decode()


def main() -> int:
    out = Path(os.getenv("OUT_DIR_POD", "/tmp/out"))
    try:
        spec = TestRunSpec.model_validate_json(os.environ["SPEC_JSON"])
        auth = (os.environ["AUTH_HEADER_NAME"], os.environ["AUTH_HEADER_VALUE"]) if os.getenv("AUTH_HEADER_NAME") else None
        users = (os.environ["USERS_FILE"], int(os.environ.get("USERS_ROWS", "0"))) if os.getenv("USERS_FILE") else None
        result = run_locust(spec, os.environ["TARGET_BASE_URL"], out, auth=auth, users=users)
    except Exception as e:  # the API reads this line from the pod log
        print(f"AIPTS_ERROR {type(e).__name__}: {e}"[:2000], flush=True)
        return 1
    print("AIPTS_RESULT " + json.dumps(result), flush=True)
    print("AIPTS_ARTIFACTS " + pack(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
