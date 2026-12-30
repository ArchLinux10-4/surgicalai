"""Pick the browser backend for one call.

Both drivers expose: ensure(), eval(expression, timeout), click(x, y, count), key(name),
insert_text(text), screenshot(css_width), navigate(url), back(), forward(), reload(),
new_tab(url), switch_tab(i), close_tab(i), status(), console(), keepalive(delta).
"""


class DriverError(RuntimeError):
    """The message is shown to the model."""


def get_driver():
    """Choose native (Mac app bridge) or Playwright. Called once per call so keepalive balances."""
    from services.inapp_browser import active, session
    backend = active()
    if backend is session:
        from .driver_playwright import PlaywrightDriver
        return PlaywrightDriver(backend)
    from .driver_native import NativeDriver
    return NativeDriver(backend)


def get_local_driver():
    """The offline agent browser, in the Mac app only."""
    from services.inapp_browser_native import native
    from .driver_local import LocalNativeDriver
    return LocalNativeDriver(native)
