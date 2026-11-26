"""Which backend runs a load test, and how to stop it. One place, so the API and the job worker cannot disagree."""
from app.config import settings
from app.execution import k8s
from app.execution.locust import run_locust
from app.execution.locust import stop as stop_local


def select_runner():
    return k8s.run_on_kubernetes if settings.EXECUTION_BACKEND == "kubernetes" else run_locust


def stop(run_id: str) -> bool:
    """Stop a running test wherever it runs."""
    return k8s.stop_job(run_id) if settings.EXECUTION_BACKEND == "kubernetes" else stop_local(run_id)
