"""use_browser approval policy."""
from services import inapp_browser
from services.browser_agent import constants, policy


def _c(action, **kw):
    return {"action": action, **kw}


def test_reads_are_read_in_every_mode():
    for mode in ("edit", "agent", "ask", "plan"):
        for action in constants.READ_ACTIONS:
            assert policy.classify(_c(action), mode=mode, target_url="https://x.com")[0] == "read"


def test_interact_denied_in_ask_and_plan():
    for mode in ("ask", "plan"):
        for action in ("click", "navigate", "screenshot", "type"):
            decision, reason = policy.classify(_c(action), mode=mode, target_url="http://localhost:3000")
            assert decision == "deny" and reason == policy.ASK_PLAN_NOTE


def test_localhost_auto_and_helper_port_denied():
    assert policy.classify(_c("click"), mode="edit", target_url="http://localhost:5173/")[0] == "auto"
    assert policy.classify(_c("click"), mode="edit", target_url="http://127.0.0.1:18765/x")[0] == "deny"
    assert policy.classify(_c("click"), mode="edit", target_url="http://dev.localhost:3000")[0] == "auto"
    assert policy.classify(_c("click"), mode="edit", target_url="http://[::1]:3000")[0] == "auto"


def test_app_page_blocks_everything_but_leaving():
    kw = dict(mode="edit", target_url="http://localhost:47321", is_app_page=True)
    assert policy.classify(_c("click"), **kw)[0] == "deny"
    assert policy.classify(_c("type"), **kw)[0] == "deny"
    assert policy.classify(_c("navigate"), **kw)[0] == "auto"
    assert policy.classify(_c("back"), **kw)[0] == "auto"


def test_password_always_asks():
    decision, reason = policy.classify(_c("type"), mode="edit", target_url="http://localhost:3000", is_password=True)
    assert (decision, reason) == ("ask", "password")
    decision, reason = policy.classify(
        _c("type"), mode="edit", target_url="https://a.com", allowed_hosts=["a.com"], is_password=True)
    assert (decision, reason) == ("ask", "password")


def test_unknown_site_asks_and_allowed_site_does_not():
    assert policy.classify(_c("click"), mode="edit", target_url="https://shop.example.com/cart") == ("ask", "site")
    assert policy.classify(
        _c("click"), mode="edit", target_url="https://shop.example.com/cart",
        allowed_hosts=["shop.example.com"])[0] == "auto"


def test_non_http_scheme_denied_and_blank_page_auto():
    assert policy.classify(_c("navigate"), mode="edit", target_url="file:///etc/passwd")[0] == "deny"
    assert policy.classify(_c("navigate"), mode="edit", target_url="javascript:alert(1)")[0] == "deny"
    assert policy.classify(_c("click"), mode="edit", target_url="about:blank")[0] == "auto"


def test_screenshot_and_wait_do_not_ask_in_edit():
    assert policy.classify(_c("screenshot"), mode="edit", target_url="https://x.com")[0] == "read"
    assert policy.classify(_c("wait"), mode="agent", target_url="https://x.com")[0] == "read"


def test_local_hosts_cover_the_existing_set():
    assert inapp_browser._LOCAL_HOSTS <= constants.LOCAL_HOSTS
