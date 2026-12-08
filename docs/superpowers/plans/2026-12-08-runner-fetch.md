# Let the runner fetch the release
The runner fetches main over HTTPS, verifies the event SHA and streams a Git bundle with the existing encrypted settings over SSH to a forced command on loopback. Use the existing SSH daemon and restrict the key to one command without forwarding. The command authenticates the run, checks GitHub's main ref and imports the verified bundle into the root-owned checkout, then uses the existing Compose and health checks. Preserve the runner sandbox and remove the deployment path and service after a successful rollout.

Verify the command restriction, happy path and rejection of incorrect revisions. Push to main and confirm GitHub success and both readiness endpoints.
