import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def names(requirement_lines):
    out = set()
    for r in requirement_lines:
        m = re.match(r"^([A-Za-z0-9_.\-]+)", r)
        if m:
            out.add(m.group(1).lower().replace("_", "-"))
    return out


def locked(path):
    return {m.group(1).lower().replace("_", "-") for m in re.finditer(r"^([A-Za-z0-9_.\-]+)==", (ROOT / path).read_text(), re.M)}


def test_every_dependency_in_pyproject_is_locked_with_hashes():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    runtime, dev = names(cfg["dependencies"]), names(cfg["optional-dependencies"]["dev"])
    assert runtime <= locked("requirements.lock"), f"run scripts/lock.sh: not locked {runtime - locked('requirements.lock')}"
    assert (runtime | dev) <= locked("requirements-dev.lock"), "run scripts/lock.sh"
    for f in ("requirements.lock", "requirements-dev.lock"):
        text = (ROOT / f).read_text()
        pins = len(re.findall(r"^[A-Za-z0-9_.\-]+==", text, re.M))
        assert pins > 20 and len(re.findall(r"--hash=sha256:", text)) >= pins, f"{f}: every pin needs a hash"


def test_the_image_and_ci_install_from_the_locks_only():
    assert "--require-hashes -r requirements.lock" in (ROOT / "Dockerfile").read_text()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "--require-hashes -r requirements-dev.lock" in ci and 'pip install -e' not in ci
