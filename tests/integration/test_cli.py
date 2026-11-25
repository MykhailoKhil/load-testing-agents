import httpx
import pytest
from fastapi.testclient import TestClient

from app.cli import main
from app.main import app
from tests.integration.test_api import SPEC, c, make  # noqa: F401  (c is the shared fixture)


@pytest.fixture
def cli(c, capsys):
    http = TestClient(app, headers={"X-API-Key": "k"})

    def run(*argv):
        code = main(list(argv), http=http)
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


def test_list_and_show_a_run(cli, c):
    make(c)
    code, out, _ = cli("runs")
    assert code == 0 and "r1" in out and "pending_plan_approval" in out
    code, out, _ = cli("show", "r1")
    assert "plan: POST /api/orders | 1000tps x 600s" in out and "sla: p95 <= 300 ms" in out
    assert cli("runs", "--status", "cancelled")[1].strip() == "no runs"


def test_the_whole_approval_flow_from_the_command_line(cli, c):
    make(c)
    assert "plan_approved" in cli("approve-plan", "r1", "--by", "mike")[1]
    assert "execution_approved" in cli("approve-execution", "r1", "--by", "mike")[1]
    code, out, _ = cli("audit", "r1")
    assert code == 0 and '"actor": "mike"' in out and "approve-execution" in out


def test_errors_are_readable_and_exit_with_code_2(cli, c):
    make(c)
    code, out, err = cli("start", "r1", "--by", "mike")  # plan was never approved
    assert code == 2 and "409" in err and "cannot start" in err and out == ""
    code, _, err = cli("show", "nope")
    assert code == 2 and "404" in err
    code, _, err = cli("report", "r1")
    assert code == 2 and "no report" in err


def test_a_wrong_api_key_and_an_unreachable_server_say_so(c, capsys):
    bad = TestClient(app, headers={"X-API-Key": "wrong"})
    assert main(["runs"], http=bad) == 2 and "401" in capsys.readouterr().err
    down = httpx.Client(base_url="http://127.0.0.1:1", transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused"))))
    assert main(["jobs"], http=down) == 2 and "cannot reach" in capsys.readouterr().err


def test_stop_all_and_overviews(cli, c):
    assert "nothing was running" in cli("stop-all", "--by", "mike")[1]
    assert "orders-api" in cli("targets")[1] and '"counts"' in cli("jobs")[1]
