"""Request-local vision parts for Ask/Plan file reads, never for tool text."""
import base64
import io
import re


def image_payload(content, file=None):
    """Recognize stored images, not ordinary source containing inline icons."""
    if (file or {}).get('file_type') == 'image':
        return True
    if not isinstance(content, str):
        return False
    header = content[:128].lower()
    if header.startswith('data:image/') and ';base64,' in header:
        return '\n' not in content.rstrip('\r\n')
    # Legacy bare base64 in text-only lookups with no session metadata.
    if content.startswith(('iVBORw0KGgo', '/9j/', 'R0lGODlh', 'R0lGODdh')) or (
            content.startswith('UklGR') and content[12:16] == 'RUJQ'):
        return len(content) >= 32 and bool(re.fullmatch(r'[A-Za-z0-9+/]+={0,2}', content))
    return False


class RequestedImages:
    def __init__(self):
        self._sent = set()
        self._pending = []

    def request(self, name, content):
        if name in self._sent:
            return f'FILE: {name} (image already attached in this request)'
        from PIL import Image

        try:
            # Uploads normally have a data URL; legacy image rows can be bare
            # base64. Inspect local bytes only. Never fetch a supplied URL.
            data = content
            if content.startswith('data:'):
                header, data = content.split(',', 1)
                if not header.endswith(';base64'):
                    raise ValueError
            raw = base64.b64decode(data, validate=True)
            with Image.open(io.BytesIO(raw), formats=['PNG', 'JPEG', 'WEBP', 'GIF']) as im:
                mime = Image.MIME[im.format]
                im.verify()
        except (ValueError, OSError, SyntaxError, KeyError, EOFError, Image.DecompressionBombError):
            return f'FILE: {name} (unreadable or unsupported image; ask for a PNG or JPEG)'
        self._pending.append((name, mime, data))
        self._sent.add(name)
        return f'FILE: {name} (image attached)'

    def take(self, *, claude=False):
        parts = []
        for name, mime, data in self._pending:
            parts.append({'type': 'text', 'text': f'Image file: {name}'})
            if claude:
                parts.append({'type': 'image', 'source': {
                    'type': 'base64', 'media_type': mime, 'data': data}})
            else:
                parts.append({'type': 'image_url', 'image_url': {
                    'url': f'data:{mime};base64,{data}'}})
        self._pending.clear()
        return parts
