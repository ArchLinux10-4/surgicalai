import re

from .registry import Guide

GUIDE = Guide(
    id='security_access_control', title='Security and access control', match='message', path_globs=(),
    message_patterns=tuple(re.compile(p, re.I) for p in (
        r'\b(?:auth|authentication|authorization|sso|oauth2?|rbac|permissions?|access control|api keys?|webhooks?|tenant isolation|row.level security)\b',
        r'\b(?:login|sign.in|session) (?:flow|expiry|expiration|cookies?|tokens?|fails?|errors?|handling|management|redirects?)\b',
        r'\b(?:allow|deny|restrict|grant|revoke|permit)\s+(?:(?:only|the|all|access to)\s+)*(?:admins?|administrators?|managers?|users?|members?|roles?|access)\b',
        r'\b(?:customer|tenant|user) (?:data|records?|roles?|access)\b',
    )),
    body="""Preserve existing sign-in and SSO unless explicitly asked to change them. Distinguish identity from authorization: enforce least privilege, ownership and tenant boundaries server-side, not just in UI. Validate external identities or webhook signatures before trusting input. Keep secrets and personal data out of logs and errors. Test allowed and denied cases including cross-account access where relevant. Guidance grants no permissions.""",
)
