# https://github.com/casey/just
set dotenv-load

[windows]
set shell := ["powershell.exe", "-NoLogo", "-Command"]

[unix]
set shell := ["sh", "-c"]

# Install the project and all dependency groups into .venv
install:
    uv sync --all-groups

# Update the dependencies in uv.lock to the newest versions and install them
upgrade:
    uv sync --all-groups --upgrade

# Format the code and fix the lint findings that ruff can fix
lint:
    uv run ruff format .
    uv run ruff check --fix

# Run all pre-commit hooks on all files
pre:
    uv run pre-commit run --all-files

# Update the hook versions in .pre-commit-config.yaml
pre-update:
    uv run pre-commit autoupdate

# Run all tests
test *args:
    uv run pytest {{args}}

# Run updatechecker, for example: just run --entries my_tool --no-async
run *args:
    uv run updatechecker {{args}}

# Show the direct dependencies that have a newer version
uv-outdated *args:
    uv tree -d 1 --universal --outdated {{args}}

# Show available commands
help:
    @just --list
