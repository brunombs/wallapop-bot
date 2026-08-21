#!/bin/sh
set -eu

image="wallapop-bot:test"
docker build --target test --tag "$image" .
docker run --rm --network=none "$image" python -m pytest "$@"
