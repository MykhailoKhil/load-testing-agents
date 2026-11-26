.PHONY: test lint demo
PY ?= .venv/bin/python

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check app tests scripts  # pip install ruff==0.17.6

demo:
	./scripts/demo.sh
