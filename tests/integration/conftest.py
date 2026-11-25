import pytest


@pytest.fixture(autouse=True)
def no_real_load_tests_through_the_api(monkeypatch):
    """An API test that forgets to inject a fake runner would start a real Locust run (minutes long, hangs the suite).
    Make that a loud failure of that test instead."""
    from app.api.routes import test_runs

    def refuse(*a, **kw):
        raise RuntimeError("an API test tried to start a real load test: override get_runner with a fake runner")

    monkeypatch.setattr(test_runs, "run_locust", refuse)
