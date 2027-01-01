"""Publish a complete UTF-8 file without truncating a live editor's file.

The desktop uses local SQLite to serialize app writers. Git and external
editors do not participate in that lock. Exchange, rather than replace, lets
us check the actual displaced file and recover a racing external write.
"""
import ctypes
import os
from pathlib import Path
import stat
import sys
import uuid

from fastapi import HTTPException

from database import _dlog
from services.repositories import resolve_inside


def folder_path(root: str, rel: str) -> Path:
    target = resolve_inside(root, rel)
    # The stored path is canonical. Do not follow a symlink introduced by a
    # checkout, even when its destination also happens to be inside the repo.
    if (not rel or os.path.isabs(rel) or Path(root) != Path(os.path.realpath(root))
            or target != Path(root) / rel):
        raise HTTPException(status_code=409, detail="Folder path changed; check the file")
    return target


def read_text(path: Path) -> str:
    # Compare actual bytes. Lossy decoding and universal newlines can collapse
    # two distinct files to the same string and authorize an unsafe write.
    data = path.read_bytes()
    if b'\0' in data:
        raise ValueError('Not a text file')
    return data.decode('utf-8')


def _exchange(left: Path, right: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    a, b = os.fsencode(left), os.fsencode(right)
    if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        result = libc.renamex_np(a, b, 0x00000002)  # RENAME_SWAP
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        result = libc.renameat2(-100, a, -100, b, 2)  # AT_FDCWD, RENAME_EXCHANGE
    else:
        raise OSError('Atomic file exchange is unavailable on this system')
    if result:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _matches(path: Path, identity: os.stat_result, data: bytes) -> bool:
    try:
        now = path.lstat()
        return (os.path.samestat(now, identity) and now.st_mode == identity.st_mode
                and now.st_uid == identity.st_uid and now.st_gid == identity.st_gid
                and path.read_bytes() == data)
    except OSError:
        return False


def _preserve_metadata(target: Path, old: os.stat_result, dest: int) -> None:
    """Do not replace access controls with the directory's defaults."""
    with target.open('rb') as src:
        fd = src.fileno()
        if not os.path.samestat(old, os.fstat(fd)) or old.st_mode & (stat.S_ISUID | stat.S_ISGID):
            raise OSError('Changed or privileged file')
        current = os.fstat(dest)
        if current.st_uid != old.st_uid or current.st_gid != old.st_gid:
            os.fchown(dest, old.st_uid, old.st_gid)
        os.fchmod(dest, stat.S_IMODE(old.st_mode))
        if sys.platform == 'darwin':
            # Apple's copyfile.h: COPYFILE_ACL | COPYFILE_XATTR, not DATA.
            # Do not copy the old mtime: file watchers need to see the save.
            libc = ctypes.CDLL(None, use_errno=True)
            if not hasattr(libc, 'fcopyfile') or libc.fcopyfile(fd, dest, None, 0x01 | 0x04):
                raise OSError('Could not preserve file metadata')
            if getattr(old, 'st_flags', 0) != getattr(os.fstat(dest), 'st_flags', 0):
                raise OSError('Cannot preserve special file flags')
        elif sys.platform.startswith('linux'):
            # Includes POSIX ACLs. Do not propagate executable capabilities.
            attrs = set(os.listxattr(fd))
            if 'security.capability' in attrs:
                raise OSError('Cannot replace privileged files')
            inherited = set(os.listxattr(dest))
            for name in inherited - attrs:
                os.removexattr(dest, name)
            for name in attrs:
                value = os.getxattr(fd, name)
                if name not in inherited or os.getxattr(dest, name) != value:
                    os.setxattr(dest, name, value)
        current = os.fstat(dest)
        if (current.st_uid, current.st_gid, current.st_mode) != (old.st_uid, old.st_gid, old.st_mode):
            raise OSError('Cannot preserve file ownership and mode')


def _sync_directory(parent: Path) -> None:
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def write_disk(root: str, rel: str, content: str, expected: str, *, backup=None) -> dict:
    """``backup`` replaces the copy kept beside the file with the caller's own."""
    from services.repo_apply import content_sha
    from services.surgical_editor import _backup_file

    retry = {'ok': False, 'reason': 'retry'}
    temp = None
    discard = True
    try:
        target = folder_path(root, rel)
        if not os.path.isdir(root) or '\0' in content:
            return retry
        if expected:
            old = target.lstat()
            if not stat.S_ISREG(old.st_mode) or old.st_nlink != 1 or not os.access(target, os.W_OK):
                return {'ok': False, 'reason': 'unavailable'}
            before = read_text(target)
            if content_sha(before) != expected:
                return retry
            if backup is None and (target.parent / '.surgicalai_backups').is_symlink():
                return {'ok': False, 'reason': 'unavailable'}
            saved = (backup or _backup_file)(str(target))
            if saved:
                _sync_directory(Path(saved).parent)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode('utf-8')
        # Existing text stays private until its original permissions are
        # restored. New files use normal creation mode under the user's umask.
        candidate = target.parent / ('.sai-save-' + uuid.uuid4().hex)
        fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600 if expected else 0o666)
        temp = candidate
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            if expected:
                _preserve_metadata(target, old, out.fileno())
            os.fsync(out.fileno())
            ours = os.fstat(out.fileno())
        if folder_path(root, rel) != target:
            return retry
        if not expected:
            # An exclusive link publishes the entire file or nothing.
            os.link(temp, target)
        else:
            prior = before.encode('utf-8')
            if not _matches(target, old, prior):
                return retry
            _exchange(temp, target)
            discard = False
            if not _matches(temp, old, prior):
                # Another editor won the race. Put its file back only while
                # ours is still visible; never discard an unknown third copy.
                if _matches(target, ours, data):
                    _exchange(temp, target)
                    discard = _matches(temp, ours, data)
                return retry
        if not _matches(target, ours, data):
            return retry
        _sync_directory(target.parent)
        if expected:
            # If the old inode was edited after the swap, retain it as a
            # recovery file instead of deleting a third party's changes.
            if not _matches(temp, old, prior):
                return retry
            discard = True
        return {'ok': True, 'sha': content_sha(content)}
    except (HTTPException, OSError, ValueError) as exc:
        _dlog('folder_write_refused', filename=rel, error=str(exc)[:200])
        return retry
    finally:
        if temp is not None:
            if discard:
                try:
                    temp.unlink(missing_ok=True)
                except OSError as exc:
                    _dlog('folder_cleanup_failed', filename=rel, recovery=temp.name, error=str(exc)[:200])
            else:
                _dlog('folder_recovery_file', filename=rel, recovery=temp.name)
