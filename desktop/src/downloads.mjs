const installed = new WeakSet()

/** Only downloads started by the app's own window are allowed. */
export function shouldAllowDownload(sourceId, appId) {
  return Number.isInteger(sourceId) && Number.isInteger(appId) && sourceId === appId
}

/**
 * One will-download listener per session. Browser-tab downloads stay
 * blocked. App downloads get Electron's native Save dialog, and a failed
 * write is reported instead of vanishing silently.
 */
export function installDownloadPolicy(sess, getAppWebContents, { dialog }) {
  if (installed.has(sess)) return
  installed.add(sess)
  sess.on('will-download', (_event, item, sourceWebContents) => {
    if (!shouldAllowDownload(sourceWebContents?.id, getAppWebContents()?.id)) {
      item.cancel()
      return
    }
    item.once('done', (_e, state) => {
      if (state === 'interrupted') {
        dialog.showErrorBox('Download failed', `SurgicalAI could not save ${item.getFilename()}.`)
      }
    })
  })
}