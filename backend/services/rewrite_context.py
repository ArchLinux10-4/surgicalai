"""Read only explicitly selected uploads; never load the chat or a repository."""
import base64
import io
import json
import re

from fastapi import HTTPException
from PIL import Image, ImageOps

from database import get_db_ctx

TEXT_LIMIT = 12_000
IMAGE_LIMIT = 2
MAX_ENCODED = 8_000_000


def _preview(url):
    # Decode locally, never fetch a supplied URL. Strip metadata and bound vision input.
    try:
        header, data = url.split(',', 1)
        if not header.startswith('data:image/') or not header.endswith(';base64'):
            raise ValueError
        with Image.open(io.BytesIO(base64.b64decode(data, validate=True)),
                        formats=['PNG', 'JPEG', 'WEBP', 'GIF']) as im:
            if im.width * im.height > 16_000_000:
                raise ValueError
            im.thumbnail((1280, 1280))
            frame = ImageOps.exif_transpose(im).convert('RGBA')
            canvas = Image.new('RGB', frame.size, 'white')
            canvas.paste(frame, mask=frame.getchannel('A'))
            out = io.BytesIO()
            canvas.save(out, format='JPEG', quality=90)
            return base64.b64encode(out.getvalue()).decode('ascii')
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError, OverflowError):
        raise HTTPException(422, 'Image unreadable or too large. Deselect it or attach a smaller screenshot.') from None


def _uploads(session_id, ids):
    if not ids:
        return []
    marks = ','.join('?' for _ in ids)
    with get_db_ctx() as db:
        rows = db.execute(f'''SELECT id, filename, file_type, length(content) AS size,
            substr(content, 1, CASE WHEN file_type='image' THEN ? ELSE 64000 END) AS body
            FROM session_files WHERE session_id=? AND id IN ({marks})
            AND origin='uploaded' AND COALESCE(repo_path, '')='' AND COALESCE(github_meta, '')='' ''',
                          (MAX_ENCODED, session_id, *ids)).fetchall()
    by_id = {r['id']: r for r in rows}
    if len(by_id) != len(ids):
        raise HTTPException(422, 'Attachment selection changed. Refresh the chat and try again.')
    return [by_id[i] for i in ids]


def prepare(session_id, ids, pastes, draft, provider):
    uploads = _uploads(session_id, ids)
    images = [r for r in uploads if r['file_type'] == 'image']
    if len(images) > IMAGE_LIMIT or any(r['size'] > MAX_ENCODED for r in images):
        raise HTTPException(422, 'Choose up to two images under 6 MB each.')
    texts = [(r['filename'][:160], r['body'], r['size']) for r in uploads if r['file_type'] != 'image']
    texts.extend((f'Paste {i}', text, len(text)) for i, text in enumerate(pastes, 1))
    claude = provider == 'anthropic'
    parts = []

    def add_text(value):
        parts.append({'type': 'text' if claude else 'input_text', 'text': value})

    # Share space across sources; center long excerpts on a matching identifier.
    terms = sorted(set(re.findall(r'[\w.-]{4,}', draft.lower())), key=len, reverse=True)[:12]
    remaining = TEXT_LIMIT
    clipped = False
    for i, (name, text, size) in enumerate(sorted(texts, key=lambda item: item[2])):
        if not text.strip() or '\x00' in text or text.startswith(('(CSV parse error:', '(PDF has no extractable', '(pdfplumber not',
                '(PDF extraction error:', '(pandas/openpyxl not', '(Excel parse error:', 'data:image/')):
            raise HTTPException(422, 'An attachment has no readable text. Deselect it or provide text or a screenshot.')
        limit = remaining // (len(texts) - i)
        start = 0
        if len(text) > limit:
            folded = text.lower()
            hit = next((folded.find(t) for t in terms if t in folded), 0)
            start = max(0, min(hit - limit // 3, len(text) - limit))
        excerpt = text[start:start + limit]
        partial = size > len(excerpt) or 'more rows not shown]' in text
        clipped |= partial
        add_text(json.dumps({'attachment': name, 'excerpt_only': partial, 'content': excerpt}, ensure_ascii=False))
        remaining -= len(excerpt)
    for row in images:
        data = _preview(row['body'])
        add_text(json.dumps({'image_preview': row['filename'][:160]}))
        parts.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': data}}
                     if claude else {'type': 'input_image', 'image_url': 'data:image/jpeg;base64,' + data})
    add_text(json.dumps({'draft_to_rewrite': draft}, ensure_ascii=False))
    return parts, clipped
