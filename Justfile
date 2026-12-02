# Show the recipes
default:
    @just --list --unsorted

# Check the charger once from the repo
run *options:
    uv run chargecheck {{options}}

# Keep sampling and list every change until Ctrl-C
watch:
    uv run chargecheck --watch

# Run the tests
test *args:
    uv run pytest {{args}}

# Lint with ruff
lint:
    uv run ruff check src tests

# Build sdist and wheel into dist/
build:
    rm -rf dist && uv build
