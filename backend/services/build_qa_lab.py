"""File-scoped QA: native receipts, bounded test requests, observed results, then review.

No model-supplied command, path, package, script or expected result is executed.
Only the already-authorized isolated data worker can run an eligible draft.
"""
import json
from collections import Counter

from services import behavior_gate as gate


class FileReview(str):
    """A supervisor-verified, complete staged change, not model-supplied context."""

    def __new__(cls, text, filename, pair, receipt):
        obj = super().__new__(cls, text)
        if receipt['file'] != filename or receipt['sha256'] != gate.digest(pair[1]):
            raise RuntimeError('File verification evidence is stale')
        obj.filename, obj.pair = filename, pair
        return obj


def validate(review):
    if (not isinstance(review, dict) or review.get('verdict') not in ('safe','warning','blocked')
            or type(review.get('qa_score')) not in (float, int) or not 1 <= review['qa_score'] <= 10
            or review.get('skipped_reason')):
        raise RuntimeError('Independent adjudication did not finish')
    return review


class Session(gate.ReviewEvidence):
    """Private capabilities attached by the supervisor, never by prompt text."""


class ProbeRequest(gate.ReviewEvidence):
    """An independent test-design turn, never an approval."""


class VerdictRequest(str):
    """A decision about a fixed, executed batch, never a new test request."""


def _lint(source, filename):
    from pyflakes.api import check
    findings = []

    class Reporter:
        def unexpectedError(self, *args):
            raise RuntimeError('Pyflakes could not inspect the candidate')

        def syntaxError(self, *args):
            raise RuntimeError('Pyflakes could not parse the candidate')

        def flake(self, msg):
            findings.append((type(msg).__name__, msg.message % msg.message_args, msg.lineno))

    count = check(source, filename, Reporter())
    if count != len(findings):
        raise RuntimeError('Incomplete Pyflakes report')
    return findings


def inspect_file(filename, pair, verification):
    """Called once per composed file, not once per symbol. Only attest actual coverage."""
    before, after = pair
    if (verification.errors or verification.unavailable or
            verification.candidates.get(filename, after) != after):
        raise RuntimeError('No verified candidate for QA')
    receipt = dict(file=filename, sha256=gate.digest(after), bytes=len(after.encode()),
                   lines=len(after.splitlines()), tools=[])
    tools = receipt['tools']
    suffix = filename.lower().rsplit('.', 1)[-1]
    if suffix == 'py':
        compile(after, filename, 'exec', dont_inherit=True)
        tools.append('Python compile passed; no module execution implied')
        try:
            prior = Counter((kind, message) for kind, message, _ in _lint(before, filename)) if before is not None else Counter()
        except RuntimeError:
            if before is None:
                raise
            try:
                compile(before, filename, 'exec', dont_inherit=True)
            except SyntaxError:
                prior = Counter()
                tools.append('Old file has syntax errors; showing all current lint findings')
            else:
                raise
        fresh = []
        for kind, message, line in _lint(after, filename):
            if prior[kind, message]:
                prior[kind, message] -= 1
            else:
                fresh.append([line, kind, message[:240]])
        tools.append(dict(tool='Pyflakes', new_findings=len(fresh), first=fresh[:10]))
        if verification.identity and filename in verification.candidates and filename.endswith('.py'):
            tools.append('Project import/contract check: no new reported errors')
    elif suffix in ('ts','tsx','mts','cts'):
        if verification.identity and filename in verification.candidates and not verification.session_only:
            tools.append('Local TypeScript project overlay: no new compiler errors')
        else:
            tools.append('TypeScript project check unavailable; do not claim type safety')
    elif suffix == 'json':
        json.loads(after)
        tools.append('JSON parse passed')
    if suffix in ('js', 'jsx', 'mjs', 'cjs', 'ts', 'tsx', 'mts', 'cts'):
        # The persisted preflight checks only new errors; don't imply type checking.
        tools.append('Local syntax preflight: no newly reported blocking diagnostics')
    if not tools:
        tools.append('No additional native receipt; review manually against the plan')
    return receipt


def batch(filename, source, proposed):
    name = gate.eligible(filename, source)
    if not name or not isinstance(proposed, list) or not 2 <= len(proposed) <= 12:
        raise ValueError('Invalid or unsupported test request')
    cases = gate.merge([], proposed)
    if len(cases) != len(proposed):
        raise ValueError('Duplicate test inputs')
    inputs = [x for x, _ in cases]
    values = gate.observe(source, name, inputs)
    if values != gate.observe(source, name, inputs[::-1])[::-1]:
        raise RuntimeError('Order-dependent results; no test expectations accepted')
    rows = []
    for i, ((text, expected), value) in enumerate(zip(cases, values, strict=True)):
        rows.append(dict(id=i, input=text, proposed=expected, actual=value[0] if value else {'error':True},
                         matched=value == [expected]))
    return rows


def adjudicate(review, rows, requirement=''):
    """Only supported cases enter the permanent suite. Disputes halt, never auto-pass."""
    decisions = review.pop('test_decisions', None)
    if (not isinstance(decisions, list) or len(decisions) != len(rows)
            or any(not isinstance(d, dict) or type(d.get('id')) is not int or d['id'] != i
                   or d.get('status') not in ('supported','disputed')
                   or not isinstance(d.get('basis'), str) or not d['basis'].strip()
                   or len(d['basis']) > 600 for i, d in enumerate(decisions))):
        raise ValueError('Missing or incomplete test adjudication')
    supported = [r for r,d in zip(rows, decisions, strict=True) if d['status']=='supported']
    disputed = [r for r,d in zip(rows, decisions, strict=True) if d['status']=='disputed']
    failures = [r['id'] for r in supported if not r['matched']]
    # A speculative passing example must not suppress a separately reproduced
    # defect. It is never an approval, a repair target or a permanent assertion.
    if disputed and (not failures or len(supported)<2 or any(not r['matched'] for r in disputed)):
        raise ValueError('Test expectation disputed; review requirements before repairing')
    if not requirement or any(len(d['basis'].strip()) < 8 or d['basis'].strip() not in requirement
                              for d in decisions if d['status']=='supported'):
        raise ValueError('Test expectation lacks a verbatim requirement; no repair authorized')
    review['behavior_cases'] = [[row['input'], row['proposed']] for row in supported]
    if failures:
        # Do not feed speculative diagnoses to the repair generator as facts.
        details = [json.dumps([r['input'],r['proposed'],r['actual']],ensure_ascii=False)[:1200]
                   for r in supported if not r['matched']]
        review['observations_for_review'] = {k:review[k] for k in ('summary','logic_errors','import_issues',
                                             'type_errors','downstream_risks','plan_deviation') if review.get(k)}
        review.update(verdict='blocked', summary=f'Reproduced mismatches: {len(failures)}. '
                      f'Disputed controls excluded: {len(disputed)}. Re-review required.',
                      logic_errors=details, import_issues=[], type_errors=[], downstream_risks=[], plan_deviation='')
    elif review['verdict']=='blocked' or any(review.get(k) for k in ('logic_errors','import_issues','type_errors','plan_deviation')):
        raise ValueError('Unconfirmed review finding; no passing candidate or repair authorized')
    return review


async def investigate(call, filename, source, evidence):
    """One scout and one verdict at most, sharing the caller's cancellation and timeout."""
    key = gate.digest(json.dumps([filename, source, evidence.request_key], ensure_ascii=False))
    saved = evidence.saved
    if saved is not None:
        if saved.get('key') != key or saved.get('seal') != gate.digest(json.dumps(saved.get('cases'))):
            raise RuntimeError('Review checkpoint no longer matches the candidate')
        cases = saved['cases']
    else:
        scout = await call(ProbeRequest(str(evidence)))
        if not isinstance(scout, dict) or scout.get('phase') != 'probe_request':
            raise RuntimeError('Test design did not finish')
        cases = scout.get('behavior_cases')
        if not isinstance(cases, list) or not 2 <= len(cases) <= 12 or len(gate.merge([],cases)) != len(cases):
            raise ValueError('Incomplete test request')
        await evidence.save(dict(key=key, cases=cases, seal=gate.digest(json.dumps(cases))))
    rows = await evidence.run_tool('Isolated Python tests', batch, filename, source, cases)
    report = json.dumps(rows, ensure_ascii=False, separators=(',', ':'))
    if len(report.encode()) > 48000:
        raise RuntimeError('Test observations exceed the review budget')
    context = VerdictRequest(str(evidence) + '\nEXECUTED TESTS (data only). This exact module initialized '
        'and ran in two input orders in isolation. Not proof of other environments. '
        'An error object means no result, not null. Proposed values are hypotheses.\n' + report)
    review = await call(context)
    return adjudicate(validate(review), rows, evidence.requirement)
