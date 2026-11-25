import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
DOC = (ROOT / "docs" / "configuration.md").read_text()


def env_names():
    names = set()
    for f in (ROOT / "app").rglob("*.py"):
        names |= set(re.findall(r'(?:os\.getenv|os\.environ\.get|os\.environ\[)\(?"([A-Z][A-Z0-9_]+)"', f.read_text()))
    return names


def test_every_environment_variable_the_app_reads_is_in_the_configuration_reference():
    missing = [n for n in sorted(env_names()) if n not in DOC]
    assert not missing, f"document these in docs/configuration.md: {missing}"


def test_every_target_setting_is_documented():
    from app.execution.policy import TargetConfig

    missing = [f for f in TargetConfig.model_fields if f"`{f}`" not in DOC]
    assert not missing, f"document these target settings in docs/configuration.md: {missing}"
