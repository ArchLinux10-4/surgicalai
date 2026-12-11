const { execFileSync } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')

module.exports = async function adhocSign(context) {
  const appPath = path.join(context.appOutDir, `${context.packager.appInfo.productFilename}.app`)
  const pythonRoot = path.join(appPath, 'Contents/Resources/python')
  if (fs.existsSync(pythonRoot)) {
    for (const file of walkFiles(pythonRoot)) {
      if (isMachO(file)) {
        execFileSync('codesign', ['--force', '--sign', '-', file], { stdio: 'inherit' })
      }
    }
  }
  const rg = path.join(appPath, 'Contents/Resources/bin/rg')
  if (fs.existsSync(rg)) {
    execFileSync('codesign', ['--force', '--sign', '-', rg], { stdio: 'inherit' })
  }
  execFileSync('codesign', ['--force', '--deep', '--sign', '-', appPath], { stdio: 'inherit' })
  execFileSync('codesign', ['--verify', '--deep', '--strict', appPath], { stdio: 'inherit' })
}

function walkFiles(dir) {
  const out = []
  for (const name of fs.readdirSync(dir)) {
    const full = path.join(dir, name)
    const st = fs.lstatSync(full)
    if (st.isDirectory()) out.push(...walkFiles(full))
    else if (st.isFile()) out.push(full)
  }
  return out
}

function isMachO(file) {
  try {
  const out = execFileSync('file', ['-b', file], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
    return /Mach-O/.test(out)
  } catch {
    return false
  }
}