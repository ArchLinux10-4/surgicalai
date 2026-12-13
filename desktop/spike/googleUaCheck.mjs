/**
 * Throwaway Step-0 check: Electron 45.6.1 vs Google sign-in identity page.
 * Compares cleaned (Chrome-shaped) UA vs untouched Electron UA.
 * Pass = final URL does not contain /v3/signin/rejected after a fake email Next.
 * Usage: cd desktop && npx electron spike/googleUaCheck.mjs
 */
import { app, BrowserWindow, session } from 'electron'
import { cleanUserAgent } from '../src/pure.mjs'

const FAKE_EMAIL = 'surgicalai-ua-probe-does-not-exist@example.com'
const START = 'https://accounts.google.com/signin/v2/identifier?flowName=GlifWebSignIn&flowEntry=ServiceLogin'

async function probe(label, userAgent) {
  const part = session.fromPartition(`google-ua-check-${label}-${Date.now()}`, { cache: false })
  part.setUserAgent(userAgent)
  const win = new BrowserWindow({
    show: false,
    width: 900,
    height: 700,
    webPreferences: {
      session: part,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
    },
  })
  const wc = win.webContents
  wc.setUserAgent(userAgent)
  await wc.loadURL(START)
  await sleep(2500)
  // Type email + Next the same way a user would (DOM), no credentials beyond identifier.
  await wc.executeJavaScript(`
    (async () => {
      const email = ${JSON.stringify(FAKE_EMAIL)};
      const input = document.querySelector('input[type="email"]')
        || document.querySelector('input[name="identifier"]')
        || document.querySelector('#identifierId');
      if (!input) return { ok: false, reason: 'no-email-input', href: location.href };
      input.focus();
      input.value = email;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      const next = [...document.querySelectorAll('button')].find((b) =>
        /next|далее|siguiente|suivant/i.test((b.innerText || b.textContent || '').trim())
      ) || document.querySelector('#identifierNext');
      if (next) next.click();
      else {
        const form = input.closest('form');
        if (form) form.requestSubmit ? form.requestSubmit() : form.submit();
      }
      return { ok: true, href: location.href };
    })()
  `)
  await sleep(4000)
  const href = wc.getURL()
  const rejected = href.includes('/v3/signin/rejected') || /browser or app may not be secure/i.test(
    await wc.executeJavaScript('document.body?.innerText || ""').catch(() => ''),
  )
  win.destroy()
  return { label, userAgent, href, rejected }
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

app.whenReady().then(async () => {
  const native = session.defaultSession.getUserAgent()
  const cleaned = cleanUserAgent(native, app.getName())
  console.log('native UA:', native)
  console.log('cleaned UA:', cleaned)
  const a = await probe('cleaned', cleaned)
  const b = await probe('native', native)
  console.log(JSON.stringify({ cleaned: a, native: b }, null, 2))
  if (a.rejected && !b.rejected) {
    console.log('RESULT: PASS gate — cleaned rejected, native accepted')
    app.exit(0)
  } else if (!a.rejected && !b.rejected) {
    console.log('RESULT: BOTH PASSED — host-scoped native UA still safe; cleaned may no longer be required to strip for Google')
    app.exit(0)
  } else if (a.rejected && b.rejected) {
    console.log('RESULT: FAIL — native also rejected; do not ship UA workaround')
    app.exit(2)
  } else {
    console.log('RESULT: UNEXPECTED — cleaned passed, native rejected')
    app.exit(3)
  }
}).catch((err) => {
  console.error(err)
  app.exit(1)
})
