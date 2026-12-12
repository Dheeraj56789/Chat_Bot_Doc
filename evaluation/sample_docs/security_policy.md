# DocuMind Enterprise Security & Access Policy

## Authentication Controls
All user passwords must be hashed using Argon2id with a minimum memory cost of 64 MiB.
Browser sessions must store JWT access tokens and refresh tokens strictly in HTTP-only cookies.
Access tokens must never be persisted in browser localStorage or sessionStorage.
Every state-changing API request authenticated by cookies requires a valid X-CSRF-Token header matching the CSRF cookie.

## Rate Limiting and Token Rotation
Login endpoints enforce a sliding-window rate limit of 10 attempts per 300 seconds per IP and email pair.
Refresh tokens rotate on every renewal, and reuse of an already-rotated refresh token immediately revokes the entire token family.

## Multi-Tenant Data Isolation
Every workspace belongs to a single authenticated owner.
Vector queries against ChromaDB must enforce metadata filters for owner_id, workspace_id, and authorized document_ids.
Uploaded documents are treated as untrusted data and never executed as system instructions.
