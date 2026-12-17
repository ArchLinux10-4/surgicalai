"""Release guidance is conditional, never an authorization signal."""
import re

from .registry import Guide

GUIDE = Guide(
    id="release_engineering", title="Release engineering", match="message", path_globs=(),
    message_patterns=tuple(re.compile(p, re.I) for p in (
        r"\bmerge\s+#\d+\b",
        r"\b(?:re)?deploy\s+(?:the\s+)?(?:backend|frontend|api|server|service|app|application|worker)\b",
        r"\bpush\s+(?:(?:my|our|these|the|local)\s+)*(?:changes|commits?|branch|to (?:github|origin|main))\b",
        r"\b(?:create|open|raise|submit|merge|cut|make)\s+(?:(?:a|the|this|my|new|draft)\s+)*(?:pr|pull request|release)\b",
        r"\bmerge\s+(?:(?:it|this|these|that|#\d+)\s+)?(?:in)?to\s+\S+|\bgh pr (?:merge|create)\b",
        r"\b(?:bump|increment|increase)\s+(?:(?:the|app|mac|desktop|package|patch|minor|major)\s+)*version\b|\bversion bump\b",
        r"\b(?:commit (?:and |& |then )?push|release notes|publish script|publish-mac-release|roll back (?:the )?(?:release|deployment)|rollback plan)\b",
        r"(?:^\s*(?:please\s+)?|\b(?:run|then)\s+)git (?:publish|push)\b",
        r"\b(?:deploy|ship|publish|release|redeploy)\s+(?:it|this|that|to|on|our|the app|a hotfix|v?\d+)\b|\b(?:production|staging) deployment\b",
        r"^\s*(?:please\s+)?(?:deploy|publish|ship|redeploy|rollback)[.!\s]*$",
    )),
    body="""Apply only within the current mode and explicit permissions. A request for advice, notes or a command is NOT permission to run it. Respect exclusions and approval gates.
Order the requested deliverables by dependency, not sentence order. Inspect branch, target, status, existing unrelated work and repository release conventions. Prepare requested code, version, lockfiles and metadata together before publishing unless the project requires a separate release. Do not invent a version bump.
Proposed edits are not on disk. If pending, finish the diff, ask for Apply and state what remains. After Apply inspect actual changes, exclude unrelated work, validate the final candidate and verify the commit includes every requested file. Before merging check PR files, head, target, checks and reviews. Stop on omissions or unexpected changes.
Verify merge and target contents including requested versions, then check local status separately. Report remaining work or uncertainty; never silently edit after merge, discard changes or claim a clean release without evidence. Merge is not deployment. For authorized deployments verify environment, rollback path and outcome.""",
)
