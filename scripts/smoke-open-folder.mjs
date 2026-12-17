// Called only from an explicitly requested smoke run, after fresh-profile setup.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

export async function smokeOpenFolder(base, token) {
  assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/)
  assert.ok(token)
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'sai-folder-')))
  const run = (program, ...args) => execFileSync(program, args, {
    encoding: 'utf8', cwd: root, timeout: 15000,
  }).trim()
  const git = (...args) => run('git', '-c', 'core.hooksPath=/dev/null', ...args)
  const api = async (url, body, method = body ? 'POST' : 'GET') => {
    const response = await fetch(`${base}/api${url}`, {
      method, redirect: 'error', signal: AbortSignal.timeout(20000),
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    })
    assert.ok(response.ok, `${method} ${url} returned ${response.status}`)
    return response.json()
  }
  try {
    const desktop = 'desktop/package.json', frontend = 'frontend/package.json'
    const file = (name) => path.join(root, name)
    const read = (name) => fs.readFileSync(file(name), 'utf8')
    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 'smoke@example.invalid')
    git('config', 'user.name', 'Folder smoke test')
    fs.writeFileSync(file('.gitignore'), '.surgicalai_backups/\n')
    for (const name of [desktop, frontend]) {
      fs.mkdirSync(path.dirname(file(name)))
      fs.writeFileSync(file(name), '1\n')
    }
    git('add', '.')
    git('commit', '-qm', 'initial')
    git('switch', '-qc', 'next')
    fs.writeFileSync(file(desktop), '2\n')
    git('commit', '-qam', 'later release')
    git('switch', '-q', 'main')
    const repo = await api('/repositories/open', { path: root })
    assert.equal(repo.root_path, root)
    assert.ok(!repo.auto_apply)
    const session = await api('/chat/sessions', { title: 'Smoke', repository_id: repo.id })
    const files = `/chat/${session.id}/files`
    const stage = async (name) => (await api(`/repositories/${repo.id}/stage`, {
      session_id: session.id, path: name,
    })).id
    const status = async (id) => (await api(files)).find(row => row.id === id)
    const edit = async (id, content) => {
      const url = `${files}/${id}`
      const { content_sha } = await api(url)
      return api(url, { content, expected_sha: content_sha }, 'PUT')
    }
    const save = async ({ id, disk_revision }) => {
      assert.ok(disk_revision)
      return api(`${files}/apply`, { file_ids: [id], revisions: { [id]: disk_revision } })
    }
    const a = await stage(desktop), b = await stage(frontend)
    assert.ok(a && b && a !== b)
    git('switch', '-q', 'next')
    assert.equal((await status(a)).disk_state, 'outdated')
    assert.equal((await status(b)).disk_state, 'applied')
    assert.equal(git('status', '--porcelain', '--untracked-files=all'), '')
    await api(`${files}/${a}/reload-folder`, {})
    assert.equal((await api(`${files}/${a}`)).content, '2\n')
    console.log('PASS: clean branch switch, distinct package.json identities, reload')

    const target = file(desktop)
    fs.chmodSync(target, 0o750)
    const mac = process.platform === 'darwin'
    const attr = 'com.surgicalai.smoke'
    const acl = () => run('/bin/ls', '-lde', target).split('\n').slice(1).join('\n')
    if (mac) {
      run('/usr/bin/xattr', '-w', attr, 'retained', target)
      run('/bin/chmod', '+a', 'everyone allow readattr', target)
    }
    const before = fs.statSync(target)
    const entries = mac ? acl() : ''
    if (mac) assert.match(entries, /everyone.*allow.*readattr/)
    const verify = () => {
      const now = fs.statSync(target)
      for (const key of ['uid', 'gid', 'mode']) assert.equal(now[key], before[key], key)
      if (mac) {
        assert.equal(run('/usr/bin/xattr', '-p', attr, target), 'retained')
        assert.equal(acl(), entries)
      }
    }
    await edit(a, '3\r\n')
    assert.equal(read(desktop), '2\n')
    assert.equal((await save(await status(a))).applied.length, 1)
    assert.equal(read(desktop), '3\r\n')
    assert.notEqual(fs.statSync(target).ino, before.ino)
    verify()
    assert.equal((await api(`${files}/${a}/undo`, {})).disk, 'written')
    assert.equal(read(desktop), '2\n')
    verify()
    const backups = file('desktop/.surgicalai_backups')
    const copies = fs.readdirSync(backups).filter(name => name.endsWith('.bak'))
      .map(name => fs.readFileSync(path.join(backups, name), 'utf8'))
    assert.deepEqual(copies.sort(), ['2\n', '3\r\n'])
    console.log('PASS: existing file exchange, exact bytes, mode, owner, two backups, undo')
    if (mac) console.log('PASS: macOS ACL and extended attribute after both exchanges')
    const name = 'src/new file ü.py'
    const created = await api(files, { filename: name, origin: 'created', content: '# created\n' })
    assert.ok(!fs.existsSync(file(name)))
    assert.equal((await save(await status(created.id))).applied.length, 1)
    assert.equal(read(name), '# created\n')
    await edit(a, '4\n')
    const reviewed = await status(a)
    assert.equal(reviewed.disk_state, 'pending')
    fs.writeFileSync(target, '5\n')
    assert.equal((await save(reviewed)).applied.length, 0)
    assert.equal((await status(a)).disk_state, 'conflict')
    assert.equal((await api(`${files}/${a}`)).content, '4\n')
    assert.equal(read(desktop), '5\n')
    assert.equal(read(frontend), '1\n')
    assert.deepEqual(fs.readdirSync(root, { recursive: true })
      .filter(p => path.basename(p).startsWith('.sai-save-')), [])
    console.log('PASS: new nested file, stale review rejected, external copy and draft intact')
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
}
