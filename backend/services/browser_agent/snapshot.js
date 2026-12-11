// Evaluated in the page as (thisFunction)(method, arg). Returns plain JSON.
(method, arg) => {
  const MAX_ITEMS = 400
  const INTERACTIVE = [
    'a[href]', 'button', 'input:not([type=hidden])', 'select', 'textarea', 'summary',
    '[role=button]', '[role=link]', '[role=checkbox]', '[role=radio]', '[role=tab]',
    '[role=menuitem]', '[role=option]', '[role=switch]', '[role=combobox]', '[role=textbox]',
    '[contenteditable=""]', '[contenteditable=true]', '[onclick]',
  ].join(',')
  const HEAD = 'h1,h2,h3,h4,h5,h6,[role=alert],[role=status]'
  const TEXT = HEAD + ',p,li,td,th,label,legend,figcaption'
  const root = document.documentElement
  const clean = (s, n) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim().slice(0, n)

  const walk = (node, visit) => {
    for (const el of node.querySelectorAll('*')) {
      visit(el)
      if (el.shadowRoot) walk(el.shadowRoot, visit)
    }
  }
  const visible = (el) => {
    const r = el.getBoundingClientRect()
    if (r.width < 1 || r.height < 1) return false
    const cs = getComputedStyle(el)
    return cs.visibility !== 'hidden' && cs.display !== 'none'
  }
  const isPassword = (el) =>
    el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'password'
  const roleOf = (el) => {
    const explicit = el.getAttribute('role')
    if (explicit) return explicit
    const tag = el.tagName
    if (tag === 'A') return 'link'
    if (tag === 'BUTTON' || tag === 'SUMMARY') return 'button'
    if (tag === 'SELECT') return 'combobox'
    if (tag === 'TEXTAREA') return 'textbox'
    if (tag === 'INPUT') {
      const t = (el.getAttribute('type') || 'text').toLowerCase()
      if (t === 'checkbox' || t === 'radio' || t === 'password') return t
      if (t === 'submit' || t === 'button' || t === 'reset' || t === 'image') return 'button'
      return t === 'range' ? 'slider' : 'textbox'
    }
    return el.isContentEditable ? 'textbox' : 'clickable'
  }
  const nameOf = (el) => {
    const aria = el.getAttribute('aria-label')
    if (aria) return clean(aria, 80)
    if (el.labels && el.labels.length) return clean(el.labels[0].textContent, 80)
    const tag = el.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
      if (tag === 'INPUT' && /^(submit|button|reset)$/i.test(el.getAttribute('type') || '') && el.value) {
        return clean(el.value, 80)
      }
      return clean(el.getAttribute('placeholder') || el.getAttribute('name') || el.getAttribute('title') || '', 80)
    }
    const img = el.querySelector ? el.querySelector('img[alt]') : null
    return clean(el.innerText || el.getAttribute('title') || (img && img.getAttribute('alt')) || '', 80)
  }
  const refOf = (el) => {
    let ref = el.getAttribute('data-sa-ref')
    if (!ref) {
      const n = Number(root.getAttribute('data-sa-next') || '1')
      ref = 'e' + n
      root.setAttribute('data-sa-next', String(n + 1))
      el.setAttribute('data-sa-ref', ref)
    }
    return ref
  }
  const find = (ref) => {
    if (!/^e\d{1,6}$/.test(String(ref || ''))) return null
    const sel = '[data-sa-ref="' + ref + '"]'
    let hit = document.querySelector(sel)
    if (!hit) walk(document, (el) => { if (!hit && el.shadowRoot) hit = el.shadowRoot.querySelector(sel) })
    return hit && hit.isConnected ? hit : null
  }
  const appPage = () => {
    try {
      for (let i = 0; i < localStorage.length; i++) {
        if (String(localStorage.key(i)).startsWith('surgicalai-auth')) return true
      }
    } catch { return false }
    return false
  }

  const api = {
    info: () => ({
      ok: true, url: location.href, title: document.title, ready: document.readyState,
      app: appPage(), width: innerWidth,
    }),
    snapshot: (opts) => {
      const full = !!opts.full
      const maxChars = Number(opts.maxChars) || 24000
      // Every element that would be listed, in document order, with its bottom edge.
      const picked = []
      walk(document, (el) => {
        const interactive = el.matches(INTERACTIVE)
        if (!interactive) {
          if (!el.matches(full ? TEXT : HEAD)) return
          if (el.closest(INTERACTIVE) || el.querySelector(TEXT)) return
        }
        if (!visible(el)) return
        picked.push([el, interactive, el.getBoundingClientRect().bottom])
      })
      const lineFor = (el, interactive) => {
        if (!interactive) {
          const t = clean(el.innerText, full ? 200 : 100)
          return t ? '- ' + (/^H\d$/.test(el.tagName) ? 'heading' : 'text') + ' "' + t + '"' : ''
        }
        const role = roleOf(el)
        let line = '- ' + role + ' "' + nameOf(el) + '" [ref=' + refOf(el) + ']'
        if (el.disabled || el.getAttribute('aria-disabled') === 'true') line += ' (disabled)'
        if (role === 'checkbox' || role === 'radio' || role === 'switch') {
          line += (el.checked === true || el.getAttribute('aria-checked') === 'true') ? ' (checked)' : ' (unchecked)'
        } else if (isPassword(el)) {
          line += el.value ? ' value="(hidden)"' : ' (password, empty)'
        } else if (role === 'textbox' || role === 'combobox' || role === 'slider') {
          const v = el.tagName === 'SELECT'
            ? (el.selectedOptions[0] ? el.selectedOptions[0].textContent : '')
            : (el.value != null ? el.value : el.innerText)
          if (v) line += ' value="' + clean(v, 80) + '"'
        }
        if (el.tagName === 'A') line += ' -> ' + clean(el.getAttribute('href'), 120)
        return line
      }
      // Lines for as many items as fit both limits. left = items not reached.
      const build = (items) => {
        const lines = []
        let chars = 0
        let used = 0
        for (const [el, interactive] of items) {
          if (lines.length >= MAX_ITEMS) break
          const line = lineFor(el, interactive)
          if (line && chars + line.length + 1 > maxChars) break
          used += 1
          if (!line) continue
          lines.push(line)
          chars += line.length + 1
        }
        return { lines, left: items.length - used }
      }
      // A page that fits is listed whole. A longer page is listed from the current
      // scroll position down, so scrolling moves the list.
      let out = build(picked)
      let above = 0
      if (out.left > 0) {
        const rest = picked.filter((item) => item[2] >= 0)
        above = picked.length - rest.length
        if (above > 0) out = build(rest)
      }
      return {
        ok: true, url: location.href, title: document.title, lines: out.lines,
        truncated: above > 0 || out.left > 0, above, below: out.left, app: appPage(),
        scrollY: Math.round(scrollY), scrollMax: Math.max(0, Math.round(root.scrollHeight - innerHeight)),
      }
    },
    resolve: (opts) => {
      const el = find(opts.ref)
      if (!el) return { ok: false, error: 'STALE_REF', app: appPage() }
      el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' })
      const r = el.getBoundingClientRect()
      if (r.width < 1 || r.height < 1) return { ok: false, error: 'HIDDEN', app: appPage() }
      return {
        ok: true, x: r.left + r.width / 2, y: r.top + r.height / 2,
        role: roleOf(el), name: nameOf(el), disabled: !!el.disabled,
        password: isPassword(el), app: appPage(),
      }
    },
    prepare: (opts) => {
      const el = find(opts.ref)
      if (!el) return { ok: false, error: 'STALE_REF' }
      el.focus()
      if (opts.clear) {
        try {
          if (typeof el.select === 'function') el.select()
          else if (el.isContentEditable) getSelection().selectAllChildren(el)
        } catch { /* some input types cannot be selected */ }
      }
      return { ok: true, focused: document.activeElement === el }
    },
    choose: (opts) => {
      const el = find(opts.ref)
      if (!el) return { ok: false, error: 'STALE_REF' }
      if (el.tagName !== 'SELECT') return { ok: false, error: 'NOT_A_SELECT' }
      const want = String(opts.value)
      const opt = [...el.options].find((o) => o.value === want || clean(o.textContent, 200) === want)
      if (!opt) {
        return { ok: false, error: 'NO_OPTION', options: [...el.options].slice(0, 30).map((o) => clean(o.textContent, 60)) }
      }
      el.value = opt.value
      el.dispatchEvent(new Event('input', { bubbles: true }))
      el.dispatchEvent(new Event('change', { bubbles: true }))
      return { ok: true }
    },
    scroll: (opts) => {
      const el = opts.ref ? find(opts.ref) : null
      if (opts.ref && !el) return { ok: false, error: 'STALE_REF' }
      const sign = opts.direction === 'up' ? -1 : 1
      const page = el ? el.clientHeight : innerHeight
      ;(el || document.scrollingElement || root).scrollBy({
        top: sign * (Number(opts.amount) || 1) * page * 0.85, behavior: 'instant',
      })
      return { ok: true, scrollY: Math.round(scrollY) }
    },
    dom: (opts) => {
      let el = null
      try { el = opts.ref ? find(opts.ref) : document.querySelector(String(opts.selector || 'body')) }
      catch { return { ok: false, error: 'BAD_SELECTOR' } }
      if (!el) return { ok: false, error: opts.ref ? 'STALE_REF' : 'NO_MATCH' }
      const copy = el.cloneNode(true)
      copy.querySelectorAll('script,style,noscript,svg').forEach((n) => n.remove())
      if (isPassword(copy)) copy.removeAttribute('value')
      copy.querySelectorAll('input[type=password]').forEach((n) => n.removeAttribute('value'))
      const markup = copy.outerHTML
      const max = Number(opts.max) || 8000
      return { ok: true, html: markup.slice(0, max), truncated: markup.length > max }
    },
    network: (opts) => {
      const nav = performance.getEntriesByType('navigation')[0]
      const rows = performance.getEntriesByType('resource').slice(-(Number(opts.max) || 40)).map((e) => ({
        url: clean(e.name, 200), kind: e.initiatorType, ms: Math.round(e.duration),
        status: e.responseStatus || 0, bytes: e.transferSize || 0,
      }))
      return { ok: true, page: nav ? { status: nav.responseStatus || 0, ms: Math.round(nav.duration) } : null, rows }
    },
    hasText: (opts) => ({
      ok: true, found: ((document.body && document.body.innerText) || '').includes(String(opts.text || '')),
    }),
  }
  if (!Object.prototype.hasOwnProperty.call(api, method)) return { ok: false, error: 'BAD_METHOD' }
  try { return api[method](arg || {}) }
  catch (err) { return { ok: false, error: String((err && err.message) || err).slice(0, 200) } }
}
