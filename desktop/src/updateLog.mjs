import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

/** Append one line to the update log. Logging must never break an update. */
export function appendUpdateLog(line, home = os.homedir()) {
  try {
    const log = path.join(home, 'Library/Logs/SurgicalAI/update.log')
    fs.mkdirSync(path.dirname(log), { recursive: true })
    fs.appendFileSync(log, `${line}\n`, 'utf8')
  } catch { /* */ }
}
