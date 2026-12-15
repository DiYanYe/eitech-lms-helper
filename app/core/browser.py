"""手动登录使用独立浏览器配置；本地缓存绑定当前 Windows 用户。"""
import json
import time
import winreg
from contextlib import suppress
from pathlib import Path

from DrissionPage import ChromiumOptions, ChromiumPage
from app import config
from app.utils import staged_file
from app.core.secret_box import SecretBoxError, dpapi_decrypt, dpapi_encrypt


class LoginTimeoutError(Exception):
    """等待手动登录超时。"""


class BrowserNotFoundError(Exception):
    """未找到可用的 Chromium 浏览器。"""


def cookies_cache_path():
    return config.DATA_DIR / "cookies.bin"


def _discard_legacy():
    with suppress(OSError):
        (config.DATA_DIR / "cookies.json").unlink(missing_ok=True)


def load_cookies():
    # 只有加密文件缺失或损坏才尝试迁移；写入成功后才能清理明文。
    for path in (cookies_cache_path(), config.DATA_DIR / "cookies.json"):
        legacy = path.suffix == ".json"
        try:
            raw = path.read_bytes()
            data = json.loads(raw if legacy else dpapi_decrypt(raw))
        except (OSError, ValueError, SecretBoxError):
            continue
        if isinstance(data, dict) and data.get("vc3") and data.get("_uid"):
            if legacy:
                save_cookies(data)
            return data


def save_cookies(cookies):
    dest = cookies_cache_path()
    encrypted = dpapi_encrypt(json.dumps(cookies, ensure_ascii=False).encode())
    with staged_file(dest) as (f, part):
        f.write(encrypted)
        f.close()
        part.replace(dest)
    _discard_legacy()


def discard_cookies():
    cookies_cache_path().unlink(missing_ok=True)
    _discard_legacy()


_BROWSERS = {
    "Microsoft Edge": (config.EDGE_PROFILE, "Microsoft/Edge/Application/msedge.exe",
                       (Path("C:/Program Files (x86)"), Path("C:/Program Files"))),
    "Google Chrome": (config.CHROME_PROFILE, "Google/Chrome/Application/chrome.exe",
                      (Path("C:/Program Files"), Path("C:/Program Files (x86)"), Path.home() / "AppData/Local")),
}


def find_browser():
    for name, (_, relative, roots) in _BROWSERS.items():
        for root in roots:
            if (root / relative).exists():
                return str(root / relative), name
        subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{Path(relative).name}"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            with suppress(OSError):
                with winreg.OpenKey(hive, subkey) as key:
                    value, _ = winreg.QueryValueEx(key, "")
                    if value and Path(value).exists():
                        return value, name
    raise BrowserNotFoundError("未找到 Microsoft Edge 或 Google Chrome，请安装其一后重试")


def build_options():
    path, name = find_browser()
    profile = _BROWSERS[name][0]
    profile.mkdir(parents=True, exist_ok=True)
    options = ChromiumOptions()
    options.set_browser_path(path)
    options.set_user_data_path(str(profile))
    options.set_argument("--no-first-run")
    options.set_argument("--no-default-browser-check")
    return options, name


def export_cookies(page):
    return {c["name"]: c["value"] for c in page.cookies(all_domains=True)
            if c.get("name") and c.get("value") is not None
            and ("." + str(c.get("domain", "")).lower()).endswith((".chaoxing.com", ".eitech.edu.cn"))}


def login_interactive(timeout=None, should_stop=None):
    timeout = timeout or config.LOGIN_TIMEOUT
    options, name = build_options()
    page = ChromiumPage(options)
    try:
        ua = page.user_agent
        print(f"已启动 {name}，请在浏览器中完成统一身份认证（最长等待 {timeout} 秒）")
        page.get(config.LOGIN_PAGE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if should_stop and should_stop():
                return None
            cookies = export_cookies(page)
            if "vc3" in cookies and "authserver" not in (page.url or ""):
                return cookies, ua
            time.sleep(2)
        raise LoginTimeoutError(f"等待登录超过 {timeout} 秒")
    finally:
        with suppress(Exception):
            page.quit()
