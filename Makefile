.PHONY: lint typecheck test check format image check-container

IMAGE ?= longpole-dev

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run pyright

test:
	uv run pytest

check: lint typecheck test

format:
	uv run ruff format .
	uv run ruff check --fix .

image:
	docker build -f .devcontainer/Dockerfile -t $(IMAGE) .

# Needs `make image` first. The checkout is mounted at /work; the image keeps
# its Python environment in /opt/venv, so the host .venv is never used.
check-container:
	docker run --rm --init -e TINI_KILL_PROCESS_GROUP=1 -v "$(CURDIR):/work" -w /work $(IMAGE) bash -c 'uv sync --locked && make check'
