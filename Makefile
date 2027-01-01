.PHONY: check ci fix lint typecheck test test-newest test-cmake-releases update-expected image up down shell

IMAGE ?= longpole-dev

# The dev image is the only environment that runs checks. On the host every
# target but image, up, down and shell runs in a long-lived container of this
# checkout, which mounts the checkout at the same path, so paths in errors and
# diffs are the host's paths.
ifeq ($(wildcard /.dockerenv),)

# One container per checkout: worktrees of the same repository get their own.
CONTAINER ?= longpole-dev-$(shell printf '%s' "$(CURDIR)" | cksum | cut -d' ' -f1)
EXEC = docker exec $(if $(shell test -t 0 && echo tty),-it) -w "$(CURDIR)" $(CONTAINER)

# ARGS goes to pytest in make test, for example ARGS="-m 'not e2e'". It is
# passed on in double quotes, so quotes inside it must be single.
check ci fix lint typecheck test test-newest test-cmake-releases update-expected: up
	$(EXEC) make $@ ARGS="$(ARGS)"

shell: up
	$(EXEC) bash

image:
	docker build -f .devcontainer/Dockerfile -t $(IMAGE) .

# Starts the container, or starts it again when the image was rebuilt since.
up:
	@image=$$(docker image inspect -f '{{.Id}}' $(IMAGE)) || { echo "no image $(IMAGE): run make image" >&2; exit 1; }; \
	running=$$(docker inspect -f '{{if .State.Running}}{{.Image}}{{end}}' $(CONTAINER) 2>/dev/null); \
	if [ "$$running" != "$$image" ]; then \
		docker rm -f $(CONTAINER) >/dev/null 2>&1; \
		docker run -d --init --name $(CONTAINER) -v "$(CURDIR):$(CURDIR)" -w "$(CURDIR)" \
			$(IMAGE) sleep infinity >/dev/null && \
		docker exec $(CONTAINER) uv sync --locked --quiet; \
	fi

down:
	docker rm -f $(CONTAINER)

else

# Every test runs isolated in its own temp directory, so pytest takes all
# cores and hands the next test to whichever worker is free. An e2e build is
# single-threaded and sleeps most of its time. The launcher sleeps of the
# compiles and links a report sorts by time differ by at least 300 ms, and
# the projects' own sleeps by at least 100 ms. One worker per core does not
# disturb either (measured on 16 cores next to 16 busy loops). A second
# check or ci in the same checkout would double that load, so it waits for
# the first on a lock.
PYTEST = uv run pytest -n auto --dist worksteal
LOCK = flock /tmp/longpole-check.lock
# uv run fails on a stale uv.lock instead of rewriting it.
export UV_LOCKED := 1

# Local check: fix what ruff can fix, then fail on what is left.
check:
	$(LOCK) $(MAKE) fix typecheck test

# CI changes nothing: it fails on anything a fix would have changed. Unit
# tests also run on the newest supported Python, and the CMake tests on the
# older CMake releases. check leaves both out to stay fast.
ci:
	$(LOCK) $(MAKE) lint typecheck test test-newest test-cmake-releases

fix:
	uv run ruff check --fix --quiet .
	uv run ruff format --quiet .

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run pyright

test:
	$(PYTEST) $(ARGS)

test-newest:
	UV_PROJECT_ENVIRONMENT=/opt/venv-3.14 uv run --python 3.14 pytest -n auto -m "not e2e"

# test runs the CMake tests outside the e2e matrix on the plain cmake, the
# newest release. This runs them on the others; the e2e matrix names its own.
test-cmake-releases:
	LONGPOLE_CMAKE=cmake-4.3.6 $(PYTEST) -m "cmake and not e2e"
	LONGPOLE_CMAKE=cmake-4.4.5 $(PYTEST) -m "cmake and not e2e"

# Rewrites the e2e expected files. Serial on purpose: combinations that share
# an expected file must agree, which parallel workers could not see.
update-expected:
	$(LOCK) uv run pytest -m e2e --update-expected

endif
