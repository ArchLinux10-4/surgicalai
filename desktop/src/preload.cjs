const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('surgicalDesktop', {
  isDesktop: true,
  isPackaged: ipcRenderer.sendSync('app:isPackaged'),
  setBrowserBounds: (rect) => ipcRenderer.send('browser:bounds', rect),
  setBrowserVisible: (on) => ipcRenderer.send('browser:visible', !!on),
  captureBrowser: () => ipcRenderer.invoke('browser:capture'),
  focusBrowser: () => ipcRenderer.send('browser:focus'),
  onShortcut: (fn) => {
    const handler = (_e, name) => fn(name)
    ipcRenderer.on('shortcut', handler)
    return () => ipcRenderer.removeListener('shortcut', handler)
  },
  bootOk: () => ipcRenderer.send('app:bootOk'),
  bootFailed: (message) => ipcRenderer.send('app:bootFailed', message),
  checkForUpdates: () => ipcRenderer.invoke('app:checkForUpdates'),
  ensureMicAccess: () => ipcRenderer.invoke('voice:ensureMicAccess'),
})