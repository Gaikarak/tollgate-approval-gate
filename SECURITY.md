# Security policy

Please report vulnerabilities privately through GitHub: **Security -> Report a vulnerability** on this repository. Do not open a public issue for them.

Running this project:

- The gate pauses risky steps for approval and keeps its state and tamper-evident audit trail in SQLite. Protect that database and any Slack credentials like any credential-bearing service.
- Secrets (API keys, DSNs, tokens) belong in environment variables, never in the repository. CodeQL and Dependabot are enabled on this repository.
