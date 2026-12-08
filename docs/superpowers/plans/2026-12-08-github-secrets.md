# Production secrets from GitHub Actions
Use the effective values of LLM_API_KEY, VOICE_DEVICE_TOKENS, VOICE_API_KEY, ALICE_SKILL_ID and ALICE_ALLOWED_YANDEX_ID from the running deployment in /opt/zateya. Keep other settings in place. GitHub environment zateya-production is restricted to main. Store the nonempty values separately and support the existing empty optional VOICE_API_KEY.

A GitHub-hosted job uses a dedicated shared AES-256-GCM key to seal the named values with SHA and run/attempt binding. Only ciphertext travels to the public repository's isolated self-hosted runner. The root service authenticates before changing the environment, accepts only the expected keys, and atomically installs a validated root-only .env. Keep previous contents available for recovery if Compose fails. Reject plaintext, malformed requests, wrong key and stale commits. Do not log configuration or secrets.

Test with synthetic values and verify one real push, including file permissions, effective container environment equality without disclosing values, ready endpoints and the GitHub receipt. Document secret rotation and Compose recreation semantics.
