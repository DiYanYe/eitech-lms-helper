"""只读探针共用会话。仅缓存过期时切换为手动登录，风控禁止重试。"""
from app.core import browser
from app.core.api.courses import fetch_course_list
from app.core.session import ChaoxingSession, RiskControlError, SessionExpiredError


def bootstrap():
    def start(cookies):
        session = ChaoxingSession(cookies)
        try:
            return session, fetch_course_list(session)
        except Exception:
            session.close()
            raise

    if cached := browser.load_cookies():
        try:
            return start(cached)
        except SessionExpiredError:
            print("缓存已失效，请在浏览器中重新登录")
    cookies, _ = browser.login_interactive()
    browser.save_cookies(cookies)
    return start(cookies)


def run(start, probe, args):
    try:
        session, courses = start()
    except Exception as exc:
        print(f"[FAIL] 会话获取失败（{type(exc).__name__}）")
        return 1
    try:
        return probe(session, courses, args)
    except RiskControlError as exc:
        print(f"[FAIL] 命中风控，立即停止（{exc}）")
        return 2
    except SessionExpiredError:
        print("[FAIL] 登录态失效")
        return 1
    except Exception as exc:
        print(f"[FAIL] 探测失败（{type(exc).__name__}）")
        return 2
    finally:
        session.close()


def hints(html, keywords):
    for keyword in keywords:
        if (index := html.find(keyword)) >= 0:
            print(f"  线索“{keyword}”@{index}")
