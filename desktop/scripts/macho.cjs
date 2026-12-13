const fs = require('node:fs')

// Mach-O magic numbers, read big-endian from the first four bytes.
const THIN = new Set([0xfeedface, 0xfeedfacf, 0xcefaedfe, 0xcffaedfe])
const FAT = new Set([0xcafebabe, 0xbebafeca])

/**
 * True when the file starts with a Mach-O header (thin or universal).
 * Reads eight bytes and spawns nothing. The signing hook used to run `file`
 * once per file over ~27,000 files in the bundled Python, which cost minutes.
 */
function isMachO(file) {
  let fd
  try {
    fd = fs.openSync(file, 'r')
    const head = Buffer.alloc(8)
    if (fs.readSync(fd, head, 0, 8, 0) < 8) return false
    const magic = head.readUInt32BE(0)
    if (THIN.has(magic)) return true
    if (FAT.has(magic)) {
      // 0xcafebabe is also the Java class magic. A universal binary stores a
      // small architecture count next; a class file stores its version there.
      const count = magic === 0xcafebabe ? head.readUInt32BE(4) : head.readUInt32LE(4)
      return count > 0 && count < 20
    }
    return false
  } catch {
    return false
  } finally {
    if (fd !== undefined) {
      try { fs.closeSync(fd) } catch { /* nothing to do */ }
    }
  }
}

module.exports = { isMachO }
