# ADR-013: A local register of AI services

Status: Accepted.

Date: 2026-12-09

## Context

OnCue holds one AI service (`LLM_PROVIDER`, `LLM_MODEL`, one key per kind in `.env`). Using several services means editing `.env` between conversations.

## Decision

1. The register (`ai_services.json`, beside `.env`) is the authority. `.env` keeps only the keys plus a mirror of the default service (P2a2). The register never holds a key or secret.
2. Keys stay in `.env`, per service; the keychain is a later change.
3. A custom OpenAI-compatible service is allowed. Its privacy tier follows its address: only a literal loopback host is local, a DNS name is public. Redirects are refused (P2b).
4. The tier is derived, never stored; azure and vertex follow `TRUST_OWN_TENANT` via `outbound_policy`. URLs carry no userinfo, no query or fragment, and are `https`, except literal loopback.
5. `default` is an id or null. Removing the default gives null; no other service becomes the default by itself.
6. A recording stores only an explicit choice; a deleted service never falls back to another recipient (P2d1).
7. Live tasks are unchanged.

## Alternatives considered

- More `.env` variables per service: no stable ids, no per-recording choice.
- Storing the tier: it could drift from the address.

## Consequences

From P2a2 (first part) keys live per service in `.env`, and every change runs under one lock in the order key, register, mirror (a new key is written before the register, a removed key is deleted after it), restoring `.env` from the register when a step fails. The migration and the repair at start run at every start. The wizard's provider key save (`save_provider_key`) is the register's writer for key, provider and model: it never writes `.env` itself and never creates a register; the client still reads `.env` for tasks without a service. From P2b a route carries the default service when its provider comes from the conversation level: the client is built from the service's fields and key, and the ceiling, the check before every call and the PII redaction use `tier_of_service`. A call through a service raises one `ServiceCallError` (label, HTTP status, original type name; no body, no cause) and a filter drops the SDK's error-body log lines while it runs; every service client gets its destination from the service's own fields or a fixed address, never from the environment. A corrupt or unknown-version file raises and is never overwritten.
