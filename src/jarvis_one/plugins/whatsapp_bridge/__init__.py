"""WhatsApp bridge plugin (Baileys bridge inbound/outbound, approval-gated)."""

from .plugin import (
    ALLOWED_CATEGORIES_TEXT,
    Plugin,
    WhatsAppBridgePlugin,
    args_hash,
    generate_code,
    is_approval_required_result,
    is_never_via_whatsapp,
    normalize_code,
    normalize_number,
)

__all__ = [
    "ALLOWED_CATEGORIES_TEXT",
    "Plugin",
    "WhatsAppBridgePlugin",
    "args_hash",
    "generate_code",
    "is_approval_required_result",
    "is_never_via_whatsapp",
    "normalize_code",
    "normalize_number",
]
