# Canonical container specification

- Image tag: `cmbench:1.0`
- Base image: `python:3.12-slim`
- Entry point: `python /app/worker.py`
- `idle`: sleeps indefinitely.
- `active [MiB]`: allocates the requested buffer (96 MiB by default) and hashes it continuously.
- Dockerfile and worker source are byte-identical on every host; each architecture builds a native image.
- Docker and Podman on the same host use the exact same saved archive, verified by SHA-256.

