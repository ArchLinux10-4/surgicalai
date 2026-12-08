import { fileURLToPath } from 'node:url'

const page = fileURLToPath(new URL('./updateStatus.html', import.meta.url))
const stages = new Map([
  ['downloading', ['Downloading update', 'Installation starts when the download finishes.', '1']],
  ['installing', ['Installing update', 'Keep your Mac on while the update is installed.', '2']],
])

export function openUpdateStatusWindow(BrowserWindow) {
  const win = new BrowserWindow({
    width: 540,
    height: 374,
    useContentSize: true,
    title: 'Surgical AI — Software Update',
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    backgroundColor: '#151e29',
    webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true },
  })
  const report = (err) => {
    if (!win.isDestroyed()) console.warn('Could not display the update status.', err)
  }
  const ready = win.loadFile(page).then(() => true, (err) => {
    report(err)
    return false
  })

  return {
    set(stage) {
      if (!stages.has(stage)) return
      const [title, detail, step] = stages.get(stage)
      ready.then((loaded) => {
        if (!loaded || win.isDestroyed()) return
        // Only locally defined display copy gets dispatched to the renderer.
        return win.webContents.executeJavaScript(`(() => {
          const [stage, title, detail, step] = ${JSON.stringify([stage, title, detail, step])};
          document.querySelector('#stage-title').textContent = title;
          document.querySelector('#stage-detail').textContent = detail;
          document.querySelector('#step-count').textContent = 'Step ' + step + ' of 2';
          document.body.dataset.stage = stage;
          document.querySelectorAll('[data-step]').forEach((item) => {
            if (item.dataset.step === step) item.setAttribute('aria-current', 'step');
            else item.removeAttribute('aria-current');
          });
          document.querySelector('#download-complete').hidden = step !== '2';
        })()`)
      }).catch(report)
    },
    close() {
      if (!win.isDestroyed()) win.close()
    },
  }
}
