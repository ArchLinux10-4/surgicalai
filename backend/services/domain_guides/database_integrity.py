import re

from .registry import Guide

GUIDE = Guide(
    id='database_integrity', title='Database integrity', match='message', path_globs=(),
    message_patterns=tuple(re.compile(p, re.I) for p in (
        r'\b(?:database|db|schema|sql)\s+(?:schemas?|migrations?|changes?|imports?|tables?)\b',
        r'\b(?:supabase|postgres(?:ql)?|mysql|sqlite|sql|backfill(?:ing)?|bulk (?:update|delete|import)s?)\b',
        r'\b(?:drop|alter|truncate|create|rename|add)\s+(?:(?:a|the|new|legacy)\s+)*(?:table|column|index|constraint)s?\b',
    )),
    body="""Within scope, inspect the actual schema, relationships, constraints and target environment first. Prefer backward-compatible changes preserving records and settings. Check existing rows before adding constraints; plan safe backfills, transaction boundaries, concurrency and recovery. Never assume permission for destructive operations or production writes; require explicit authorization. Verify integrity and rollback feasibility using safe fixtures before rollout, then verify authorized results.""",
)
