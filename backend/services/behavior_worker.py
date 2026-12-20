"""One-shot, opt-in worker for pure Python string transformations. No project imports."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _darwin_mapped_bytes():
    """MACH_TASK_BASIC_INFO.virtual_size for this worker, before candidate execution."""
    import ctypes as c
    lib = c.CDLL(None)
    task = c.c_uint.in_dll(lib, 'mach_task_self_').value
    info = (c.c_uint64 * 6)()  # 48-byte mach_task_basic_info, aligned for virtual_size
    count = c.c_uint(c.sizeof(info) // c.sizeof(c.c_int))
    lib.task_info.argtypes = [c.c_uint, c.c_int, c.c_void_p, c.POINTER(c.c_uint)]
    lib.task_info.restype = c.c_int
    if lib.task_info(task, 20, c.byref(info), c.byref(count)) or count.value != 12 or not info[0]:
        raise RuntimeError('Cannot measure Mac worker mappings')
    return info[0]


def _darwin_limit(resource, mapped):
    # XNU vm_map_set_data_limit compares against the *entire* existing map,
    # including shared libraries. Bound growth, never raise an inherited limit.
    if type(mapped) is not int or not 0 < mapped < (1 << 63) - (192 << 20):
        raise RuntimeError('Invalid Mac worker mapping size')
    limits = resource.getrlimit(resource.RLIMIT_DATA)
    ceiling = min([mapped + (192 << 20)] + [x for x in limits if x != resource.RLIM_INFINITY])
    if ceiling <= mapped:
        raise RuntimeError('Insufficient inherited Mac worker limit')
    resource.setrlimit(resource.RLIMIT_DATA, (ceiling, ceiling))
    if resource.getrlimit(resource.RLIMIT_DATA) != (ceiling, ceiling):
        raise RuntimeError('Cannot confirm Mac worker limit')


def _confine():
    import ctypes as c
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1048576, 1048576))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform == 'linux':
        resource.setrlimit(resource.RLIMIT_AS, (192 << 20, 192 << 20))
        lib = c.CDLL('libseccomp.so.2')
        lib.seccomp_init.restype = c.c_void_p
        ctx = c.c_void_p(lib.seccomp_init(0x00050001))  # deny with EPERM by default
        if not ctx:
            raise RuntimeError('Cannot initialize isolation')
        for name in (b'write', b'exit', b'exit_group', b'brk', b'mmap', b'munmap', b'mremap',
                     b'mprotect', b'madvise', b'rt_sigreturn', b'rt_sigaction', b'rt_sigprocmask',
                     b'getpid', b'gettid', b'clock_gettime', b'futex', b'getrandom', b'sigaltstack'):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr < 0 or lib.seccomp_rule_add(ctx, 0x7fff0000, nr, 0):
                raise RuntimeError('Cannot install isolation rule')
        if lib.seccomp_load(ctx):
            raise RuntimeError('Cannot activate isolation')
    elif sys.platform == 'darwin':
        lib = c.CDLL('/usr/lib/libsandbox.dylib')
        _darwin_limit(resource, _darwin_mapped_bytes())
        if lib.sandbox_init(b'(version 1)(deny default)', 0, None):
            raise RuntimeError('Cannot activate isolation')
    else:
        raise RuntimeError('Isolation unavailable')


def _main():
    # Preload standard modules and only explicitly enabled, referenced libraries.
    import __future__, ast, collections.abc, math, re, unicodedata, functools, itertools, string, typing
    source, name, inputs, trace, libraries = json.load(sys.stdin)
    if libraries:
        # Explicit operator opt-in only. Never import from the candidate project,
        # PYTHONPATH, user site, .pth startup hooks, or an input-supplied path.
        site = Path(sys.executable).parent.parent / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'site-packages'
        sys.path.append(str(site))
        try:
            modules = set()
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Import):
                    modules.update(alias.name.partition('.')[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    modules.add(node.module.partition('.')[0])
            if 'icu' in modules:
                import icu
                if icu.ICU_VERSION != '78.3':
                    raise RuntimeError('Unexpected ICU version')
            if 'sqlparse' in modules:
                import sqlparse
                if sqlparse.__version__ != '0.5.5':
                    raise RuntimeError('Unexpected sqlparse version')
        finally:
            sys.path.pop()
    sys.stdin.close()
    try:
        _confine()
    except Exception:
        os._exit(78)  # Never execute a candidate if limits or sandbox setup fail.
    scope = {'__name__': '_candidate_'}
    try:
        exec(compile(source, '<candidate>', 'exec', dont_inherit=True), scope)
        fn = scope[name]
    except Exception as exc:
        tb, line = exc.__traceback__, 0
        while tb:
            if tb.tb_frame.f_code.co_filename == '<candidate>':
                line = tb.tb_lineno
            tb = tb.tb_next
        kind = 'invalid regular expression' if isinstance(exc, re.error) else 'module initialization error'
        os.write(1, json.dumps({'startup': kind, 'line': line}).encode('ascii'))
        os._exit(0)
    values = []
    for text in inputs:
        events = collections.deque(maxlen=24)
        def capture(frame, event, result):
            code = frame.f_code
            if event == 'return' and code.co_filename == '<candidate>' and not code.co_name.startswith('<'):
                arg = frame.f_locals.get(code.co_varnames[0]) if code.co_argcount else None
                events.append([code.co_name, frame.f_lineno, arg[:64] if type(arg) is str else None,
                               result[:64] if type(result) is str else result if type(result) is bool else None])
        try:
            if trace:
                sys.setprofile(capture)
            value = fn(text)
            if value is not None and (type(value) is not str or len(value) > 1024):
                raise ValueError()
            values.append([value])
        except Exception:
            values.append([])
        finally:
            if trace:
                sys.setprofile(None)
                values[-1] = [json.dumps(list(events))]
    os.write(1, json.dumps(values, ensure_ascii=True).encode('ascii'))
    os._exit(0)


def observe(source, name, inputs, *, trace=False):
    """Expected values never enter the candidate process. Fail closed on any worker loss."""
    if os.environ.get('SURGICALAI_ISOLATED_PROBES') != '1':
        raise RuntimeError('Isolated behavior checks are not enabled')
    libraries = os.environ.get('SURGICALAI_PROBE_TEXT_LIBS') == '1'
    payload = json.dumps([source, name, inputs, trace, libraries]).encode()
    if len(payload) > 1048576 or not 1 <= len(inputs) <= 2048:
        raise RuntimeError('Behavior check limit exceeded')
    try:
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as out:
            proc = subprocess.run([sys.executable, '-I', '-B', '-S', str(Path(__file__).resolve())],
                                  cwd=cwd, env={}, input=payload, stdout=out, stderr=subprocess.DEVNULL,
                                  close_fds=True, timeout=5)
            if proc.returncode == 78:
                raise RuntimeError('Worker isolation setup failed; behavior not evaluated')
            if proc.returncode:
                raise RuntimeError('Isolated behavior check unavailable or candidate failed')
            out.seek(0)
            values = json.loads(out.read(1048577))
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        raise RuntimeError('Isolated behavior check did not finish') from None
    if (isinstance(values, dict) and values.get('startup') in ('invalid regular expression', 'module initialization error')
            and type(values.get('line')) is int and 0 < values['line'] <= len(source.splitlines())):
        raise CandidateStartupError(f"{values['startup']} at candidate line {values['line']}")
    if (not isinstance(values, list) or len(values) != len(inputs) or
            any(not isinstance(v, list) or len(v) > 1 or
                (v and v[0] is not None and (not isinstance(v[0], str) or len(v[0]) > (32768 if trace else 1024))) for v in values)):
        raise RuntimeError('Invalid behavior results')
    return values


class CandidateStartupError(RuntimeError):
    pass


if __name__ == '__main__':
    _main()
