#!/bin/sh
set -eu

image="wallapop-bot:test"
docker build --target test --tag "$image" .
# Fixed at 4: `-n auto` is slower when two checkouts run the suite at once.
# `-n 0` turns it off (needed for --pdb).
docker run --rm --network=none "$image" python -m pytest -n 4 "$@"
