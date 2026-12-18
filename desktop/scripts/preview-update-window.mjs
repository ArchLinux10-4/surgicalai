/**
 * Preview of the update progress window, using the real page and real copy.
 * It touches no install, no download and nothing in Applications.
 *
 *   npm run preview-update                  a successful update
 *   npm run preview-update -- --failed      the install failed
 *   npm run preview-update -- --rolled-back the new version did not start
 *   npm run preview-update -- --slow        the same, with a step that takes long
 */
import { app, BrowserWindow } from 'electron'
import { viewFor } from '../src/updateProgress.mjs'
import { createUpdatePage } from '../src/updateStatusWindow.mjs'

const to = '0.1.117'
const flags = new Set(process.argv.slice(2))
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

app.whenReady().then(async () => {
  const page = createUpdatePage(BrowserWindow, { closable: true })
  await page.ready
  const show = (state, options) => page.render(viewFor({ to, ...state }, options))

  for (let percent = 0; percent <= 100; percent += 2) {
    show({ phase: 'downloading', percent, received: percent * 5.24e6, total: 524e6 })
    await sleep(90)
  }
  for (let percent = 0; percent <= 100; percent += 4) {
    show({ phase: 'preparing', percent })
    await sleep(90)
  }
  show({ phase: 'closing' })
  await sleep(flags.has('--slow') ? 400 : 1800)
  if (flags.has('--slow')) {
    show({ phase: 'closing' }, { stalledMs: 25_000 })
    await sleep(3000)
  }
  show({ phase: 'installing' })
  await sleep(1500)
  if (flags.has('--failed')) {
    show({ phase: 'failed', reason: 'install' }, { lastStep: 3 })
    return // stay open, like the real window
  }
  show({ phase: 'restarting' })
  await sleep(1500)
  show({ phase: 'starting' })
  await sleep(3000)
  if (flags.has('--rolled-back')) {
    show({ phase: 'rolled-back' }, { lastStep: 4 })
    return
  }
  show({ phase: 'done' })
  await sleep(1800)
  app.quit()
})

app.on('window-all-closed', () => app.quit())
