# Start here

The package supports both cases with the same command:

- **new machine / no previous data:** creates the canonical image and archive,
  creates every output directory, then runs E0 through E4;
- **interrupted or previous campaign:** validates and imports compatible data,
  skips complete configurations, and runs only missing valid repetitions.

On Debian 13 or Ubuntu, extract the ZIP, enter its directory, and run:

```bash
chmod +x *.sh
GROUP_ID=G1 MACHINE_ID=M01 ./start-from-zero.sh
```

The first-run launcher checks the host. If packages are missing, it installs the
Debian/Ubuntu packages required for Python, Docker, Podman, and rootless Podman,
starts Docker, activates Docker group membership for the current run, and then
launches the campaign.

Internet access is required on a genuinely new installation to download system
packages and the `python:3.12-slim` base image. Subsequent runs use the local
archive and checkpoints whenever they are available.

Do not delete `data/`, `data/fix/`, or `artifacts/`. To continue after an
interruption, run the exact same command again.
