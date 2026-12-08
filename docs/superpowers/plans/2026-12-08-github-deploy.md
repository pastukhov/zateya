# GitHub deployment to the gateway
Pushes to main and manual runs on main request deployment of the event SHA on the repository runner. Serialize deployments, check the exact SHA against GitHub main on the host, reject dirty tracked files, apply only a fast-forward, rebuild/reconcile the active Compose project and wait for health. Keep the existing service, profiles, environment and persistent data. Firmware publication is independent.

Use a dedicated sandboxed runner account. Keep Docker and production files outside its permissions. A root-owned systemd path service takes a SHA from a bounded request file and publishes a root-owned success/failure receipt. Fork workflows require approval from all external contributors. Retain the divergent server checkout as a local branch before switching the clean checkout to GitHub main.

Validate workflow/script syntax, systemd configuration, rejection of invalid input, runner registration, one GitHub Actions delivery, server HEAD, gateway health and proxy state.
