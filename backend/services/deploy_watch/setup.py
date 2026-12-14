"""Which deploy platforms this user has connected. Never raises."""
from typing import List, Optional


def user_token(user_id: str, provider: str) -> Optional[str]:
    """Decrypted vercel or railway token, or None when unset or unreadable."""
    if provider not in ("vercel", "railway"):
        return None
    try:
        from crypto_utils import decrypt_api_key
        from database import get_user_api_key
        encrypted = get_user_api_key(user_id or "", provider)
        if not encrypted:
            return None
        return decrypt_api_key(encrypted) or None
    except Exception:
        return None


def connected_providers(user_id: str) -> List[str]:
    return [name for name in ("vercel", "railway") if user_token(user_id, name)]
