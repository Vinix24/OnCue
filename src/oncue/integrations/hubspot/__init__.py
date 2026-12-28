"""HubSpot CRM integration -- skeleton for a future sprint.

Push a contact, deal and timeline activity to HubSpot after a sales call.
Plan: OAuth + Keychain token storage; idempotent contact/deal upsert; timeline
activity with transcript summary; setup for custom properties; dashboard/CLI.

Public API (sprint+1):
    push_session(session_id: str, *, dry_run: bool = False) -> PushResult
    setup_custom_properties() -> None
    revoke_token() -> None
"""
