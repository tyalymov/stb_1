# Development and test image for longpole: every toolchain the tests drive.
#
# The tests configure and build small CMake projects with several CMake
# releases, compilers and generators, so the image carries all of them side by
# side. It builds for linux/amd64 and linux/arm64. The build context is the
# repository root (see .dockerignore); only the files `uv sync` needs go in.
#
# Layers go from the slowest to change to the fastest: compilers, CMake,
# Python interpreters, then the locked Python packages. A new uv.lock rebuilds
# only the last layer.
FROM mcr.microsoft.com/devcontainers/base:ubuntu-24.04

# Build tools and the compilers Ubuntu 24.04 ships itself (noble and
# noble-updates): GCC 12 to 14, Clang 17 to 20. clang-tools-N carries
# clang-scan-deps-N, which CMake needs for C++20 modules with Clang. Ninja
# comes with the Python environment below, the same version as on a host.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential ccache \
        gcc-12 g++-12 gcc-13 g++-13 gcc-14 g++-14 \
        clang-17 clang-tools-17 clang-18 clang-tools-18 \
        clang-19 clang-tools-19 clang-20 clang-tools-20 \
    && rm -rf /var/lib/apt/lists/*

# GCC 15 is not in Ubuntu 24.04; it comes from the Ubuntu toolchain PPA.
# Clang 21 comes from apt.llvm.org. Each signing key file must hold exactly
# one primary key with the known fingerprint before apt trusts it. GCC 15
# needs the PPA's newer runtime libraries (libstdc++6, libgcc-s1), so every
# compiler in the image runs on those; the noble compilers above were
# installed first and keep Ubuntu's own versions.
RUN set -eu; \
    add_key() { \
        curl -fsSL --retry 5 "$2" -o /tmp/key.asc; \
        test "$(gpg --show-keys --with-colons /tmp/key.asc \
            | awk -F: '/^pub:/ { p = 1; next } p && /^fpr:/ { print $10; p = 0 }')" = "$3"; \
        gpg --dearmor -o "/etc/apt/keyrings/$1.gpg" /tmp/key.asc; \
        rm -f /tmp/key.asc; \
    }; \
    mkdir -p /etc/apt/keyrings; \
    add_key ubuntu-toolchain-r \
        "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x60C317803A41BA51845E371A1E9377A2BA9EF27F" \
        60C317803A41BA51845E371A1E9377A2BA9EF27F; \
    add_key llvm https://apt.llvm.org/llvm-snapshot.gpg.key \
        6084F3CF814B57C1CF12EFD515CF4D18AF4F7421; \
    echo "deb [signed-by=/etc/apt/keyrings/ubuntu-toolchain-r.gpg] https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu noble main" \
        > /etc/apt/sources.list.d/ubuntu-toolchain-r.list; \
    echo "deb [signed-by=/etc/apt/keyrings/llvm.gpg] https://apt.llvm.org/noble/ llvm-toolchain-noble-21 main" \
        > /etc/apt/sources.list.d/llvm-21.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends gcc-15 g++-15 clang-21 clang-tools-21; \
    rm -rf /var/lib/apt/lists/*

# Tests that need any Clang look up plain clang and clang++: make them the newest.
RUN ln -s /usr/bin/clang-21 /usr/local/bin/clang \
    && ln -s /usr/bin/clang++-21 /usr/local/bin/clang++

# Official Kitware releases, each checked against the SHA-256 list published
# with it. Every release keeps its own directory, and versioned names on PATH
# are symlinks into it, so a test that resolves cmake-<v> finds the ctest of
# the same release next to the real binary. Plain cmake and ctest are the
# newest release.
ARG CMAKE_VERSIONS="4.3.6 4.4.5 4.5.1"
ARG CMAKE_DEFAULT=4.5.1
RUN set -eu; \
    case "$(uname -m)" in \
        x86_64) arch=x86_64 ;; \
        aarch64) arch=aarch64 ;; \
        *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    cd /tmp; \
    for v in ${CMAKE_VERSIONS}; do \
        archive="cmake-${v}-linux-${arch}.tar.gz"; \
        release="https://github.com/Kitware/CMake/releases/download/v${v}"; \
        curl -fsSL --retry 5 -o "${archive}" "${release}/${archive}"; \
        curl -fsSL --retry 5 -o SHA-256.txt "${release}/cmake-${v}-SHA-256.txt"; \
        grep " ${archive}\$" SHA-256.txt | sha256sum -c -; \
        mkdir -p "/opt/cmake-${v}"; \
        tar -xzf "${archive}" -C "/opt/cmake-${v}" --strip-components=1; \
        rm -f "${archive}" SHA-256.txt; \
        for tool in cmake ctest; do \
            ln -s "/opt/cmake-${v}/bin/${tool}" "/usr/local/bin/${tool}-${v}"; \
        done; \
    done; \
    for tool in cmake ctest; do \
        ln -s "/opt/cmake-${CMAKE_DEFAULT}/bin/${tool}" "/usr/local/bin/${tool}"; \
    done

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /usr/local/bin/

# The Python environments live outside the workspace: a mounted checkout may
# carry a .venv built on another OS, and the image must not depend on it.
# /opt/venv is the default environment (oldest supported Python); unit tests
# also run on the newest one from /opt/venv-3.14.
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}"

# Interpreters before the lock, so a new uv.lock does not download them again.
RUN uv python install --no-bin 3.11 3.14 \
    && chown -R vscode:vscode /opt/python

# The workspace is mounted later; the project itself is installed by
# `uv sync --locked` in the container. The vscode user (the devcontainer's
# remoteUser) owns the environments so it can sync them.
COPY pyproject.toml uv.lock /tmp/longpole/
RUN set -eu; \
    cd /tmp/longpole; \
    uv sync --locked --no-install-project --python 3.11; \
    UV_PROJECT_ENVIRONMENT=/opt/venv-3.14 uv sync --locked --no-install-project --python 3.14; \
    chown -R vscode:vscode /opt/venv /opt/venv-3.14; \
    cd /; \
    rm -rf /tmp/longpole; \
    uv cache clean

# Every tool the tests look for is in this image, so a missing one is a broken
# image: fail the test instead of skipping it.
ENV LONGPOLE_REQUIRE_TOOLS=1
