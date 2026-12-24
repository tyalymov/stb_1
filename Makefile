.PHONY: lint typecheck test test-e2e check format image check-container update-expected-container

IMAGE ?= longpole-dev
# One e2e combination builds on one job and spends most of its time asleep,
# so one worker per core leaves every build a core of its own. Eight is the
# cap: the 14 chain combinations take 33 s serially and 6 s on eight workers,
# and three such runs at once on 16 cores still passed.
E2E_WORKERS ?= -n auto --maxprocesses=8

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run pyright

test:
	uv run pytest -m "not e2e"

# Skips on a host without the matrix's tools; the dev image has all of them.
test-e2e:
	uv run pytest -m e2e $(E2E_WORKERS)

check: lint typecheck test test-e2e

format:
	uv run ruff format .
	uv run ruff check --fix .

image:
	docker build -f .devcontainer/Dockerfile -t $(IMAGE) .

# Needs `make image` first. The checkout is mounted at /work; the image keeps
# its Python environment in /opt/venv, so the host .venv is never used.
CONTAINER = docker run --rm --init -e TINI_KILL_PROCESS_GROUP=1 -v "$(CURDIR):/work" -w /work $(IMAGE)

check-container:
	$(CONTAINER) bash -c 'uv sync --locked && make check'

# Rewrites the e2e expected files from a serial run in the image.
update-expected-container:
	$(CONTAINER) bash -c 'uv sync --locked && uv run pytest -m e2e --update-expected'
