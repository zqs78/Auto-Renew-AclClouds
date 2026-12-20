#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ACLClouds 免费服务自动续期（浏览器过验证 + 双通道续期）

为什么这么设计：
  - 站点登录页有 Cap 人机校验，只有在真实浏览器里才会静默通过，requests 直连必被判 bot；
  - SeleniumBase 4.60 起 execute_script 改走 CDP evaluate，不再支持 arguments 传参，
    所以登录后的接口调用不再用「页面内传参的 JS」，改用两条独立通道：
      A. Cookie 交接：把浏览器 Cookie 交给 requests 调接口（首选，日志最清楚）
      B. 页面内调用：用原生 WebDriver 的 execute_async_script 在页面里 fetch（A 失败时兜底）

流程：
  1. 真实 Chrome 打开 /auth/login，填账号密码
  2. 等 Cap 静默通过（input[name="cap-token"] 有 token / shadow DOM data-state=done）
  3. 提交登录，确认进入 /dashboard
  4. 通道 A：GET /api/client/hosting 读服务列表 → POST .../apps/{id}/renew → 回读 renews_at
     通道 A 读不到数据则走通道 B（同一套请求，只是发起方在页面里）
  5. 续期返回 403 captcha_required → 回服务列表点 Renew 按钮 + Cap 复选框
  6. 结果推 Telegram

环境变量：
  ACL_EMAIL / ACL_PASSWORD   账号密码（兼容 EMAIL / PASSWORD 等写法）
  TG_BOT_TOKEN / TG_CHAT_ID  Telegram（可选）
  IS_PROXY / PROXY_SERVER    可选代理，例如 http://127.0.0.1:1081
  NOTIFY_ALWAYS              默认 true：未到窗口也推；设 false 只推成功/失败

退出码：0 正常 / 1 失败 / 2 需要人工点击图片人机校验
"""

import os
import sys
import json
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import unquote

import requests
from seleniumbase import SB

BASE = "https://aclclouds.com"
LOGIN_URL = BASE + "/auth/login"
PROJECTS_URL = BASE + "/dashboard/projects"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _pick_env(*names):
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v, n
    return "", ""


EMAIL, EMAIL_SRC = _pick_env("ACL_EMAIL", "EMAIL", "ACL_USER", "USERNAME", "LOGIN", "ACL_ACCOUNT")
PASSWORD, PASS_SRC = _pick_env("ACL_PASSWORD", "PASSWORD", "ACL_PASS", "PASS", "ACL_PWD")
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""
NOTIFY_ALWAYS = (os.environ.get("NOTIFY_ALWAYS") or "true").lower() != "false"

HKT = timezone(timedelta(hours=8))


# ---------------------------------------------------------------- 通用小工具

def human_left(seconds):
    total = int(abs(seconds))
    if total < 86400:
        return f"{total // 3600} 小时 {(total % 3600) // 60} 分"
    return f"{total // 86400} 天 {(total % 86400) // 3600} 小时"


def fmt_hkt(iso):
    try:
        return datetime.fromisoformat(iso).astimezone(HKT).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return iso or "-"


def parse_iso(text):
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def err_detail(raw):
    if isinstance(raw, dict):
        errs = raw.get("errors")
        if isinstance(errs, list) and errs and isinstance(errs[0], dict):
            e = errs[0]
            return f"{e.get('code') or ''} {e.get('detail') or ''}".strip()
        return raw.get("error") or raw.get("message") or raw.get("detail") or \
            json.dumps(raw, ensure_ascii=False)[:160]
    return str(raw)[:160]


# ---------------------------------------------------------------- Telegram

def send_tg(status_icon, status_text, detail=""):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("ℹ️ 未配置 TG_BOT_TOKEN / TG_CHAT_ID，跳过 Telegram 推送。")
        return
    now = datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S")
    if "@" in EMAIL:
        name, domain = EMAIL.split("@", 1)
        masked = f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else EMAIL
    else:
        masked = (EMAIL[:2] + "****") if EMAIL else "未知"

    text = f"☁️ ACLClouds 续期通知\n\n{status_icon} {status_text}\n"
    if detail:
        text += f"\n{detail}\n"
    text += f"\n👤 续期账户: {masked}\n⏱️ 运行时间: {now}"
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=15,
        )
        print("📩 Telegram 通知发送成功！" if r.status_code == 200 else f"⚠️ TG 发送失败: {r.text[:200]}")
    except Exception as e:
        print(f"⚠️ TG 发送异常: {e}")


# ---------------------------------------------------------------- 浏览器侧

def run_js(sb, js):
    """优先原生 WebDriver（支持返回值与传参），失败再退回 SeleniumBase"""
    try:
        return sb.driver.execute_script(js)
    except Exception as e:
        try:
            return sb.execute_script(js)
        except Exception as e2:
            print(f"   ⚠️ JS 执行失败: {e2}")
            return None


def run_async_js(sb, js, *args, timeout=120):
    """原生 WebDriver 的异步脚本：支持传参 + 回调，绕过 SeleniumBase 4.60 的 CDP 实现"""
    try:
        sb.driver.set_script_timeout(timeout)
    except Exception:
        pass
    return sb.driver.execute_async_script(js, *args)


def fill_input(sb, selector, value):
    """值直接内联进 JS（不走 arguments），兼容任意 SeleniumBase 版本"""
    js = (
        "(function(){var el=document.querySelector(%s);"
        "if(!el)return false;"
        "var d=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value');"
        "if(d&&d.set){d.set.call(el,%s);}else{el.value=%s;}"
        "el.dispatchEvent(new Event('input',{bubbles:true}));"
        "el.dispatchEvent(new Event('change',{bubbles:true}));"
        "return true;})()"
    ) % (json.dumps(selector), json.dumps(value), json.dumps(value))
    return bool(run_js(sb, js))


_CAP_STATE_JS = """
(function(){
    var inp = document.querySelector('input[name="cap-token"]');
    var tokenLen = (inp && inp.value) ? inp.value.length : 0;
    var state = 'missing';
    var hosts = document.querySelectorAll('cap-widget');
    for (var i = 0; i < hosts.length; i++) {
        var h = hosts[i];
        if (!h.shadowRoot) continue;
        var box = h.shadowRoot.querySelector('.captcha');
        if (box) { state = box.getAttribute('data-state') || 'initial'; break; }
    }
    var prompt = document.querySelector('.auth-captcha-prompt');
    return JSON.stringify({
        tokenLen: tokenLen,
        state: state,
        interactive: !!document.querySelector('.auth-captcha-options'),
        prompt: prompt ? prompt.innerText.trim() : ''
    });
})()
"""


def cap_state(sb):
    try:
        return json.loads(run_js(sb, _CAP_STATE_JS) or "{}")
    except Exception:
        return {}


def dismiss_notifications(sb):
    run_js(sb, """
        (function(){
            var dlg = document.querySelector('div[role="dialog"][class*="NotificationModal"]');
            if (!dlg) return false;
            var btns = dlg.querySelectorAll('button');
            for (var i = 0; i < btns.length; i++) {
                var t = (btns[i].innerText || '').trim().toLowerCase();
                if (t === 'dismiss' || t === 'fermer' || t === 'close') { btns[i].click(); return true; }
            }
            return false;
        })()
    """)


def get_cookies(sb):
    try:
        cookies = sb.get_cookies()
        if cookies:
            return cookies
    except Exception:
        pass
    try:
        return sb.driver.get_cookies() or []
    except Exception as e:
        print(f"⚠️ 读取 Cookie 失败: {e}")
        return []


# ---------------------------------------------------------------- 登录

def wait_captcha(sb, max_seconds=25):
    print("🛡️ 等待人机校验...")
    clicked = False
    for i in range(max_seconds):
        time.sleep(1)
        st = cap_state(sb)
        if st.get("interactive"):
            print(f"🖐️ 触发图片点击校验：{st.get('prompt')}")
            return "interactive"
        if st.get("tokenLen", 0) > 20 or st.get("state") == "done":
            print(f"✅ 人机校验通过（{i + 1}s，token {st.get('tokenLen', 0)} 字符，state={st.get('state')}）")
            return "ok"
        if i == 8 and not clicked:
            clicked = True
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass
    print(f"⚠️ {max_seconds} 秒内没等到校验完成，仍尝试提交")
    return "timeout"


def login(sb):
    print(f"🌐 打开登录页: {LOGIN_URL}")
    sb.uc_open_with_reconnect(LOGIN_URL, reconnect_time=5)
    time.sleep(3)

    try:
        sb.wait_for_element('input#username, input[name="username"]', timeout=40)
    except Exception:
        print("❌ 登录表单没加载出来")
        sb.save_screenshot("acl_login_load_fail.png")
        return False

    if not fill_input(sb, 'input#username, input[name="username"]', EMAIL):
        print("❌ 没找到账号输入框")
        sb.save_screenshot("acl_username_missing.png")
        return False
    print("✏️ 已填账号")
    time.sleep(0.5)
    if not fill_input(sb, 'input[type="password"]', PASSWORD):
        print("❌ 没找到密码输入框")
        return False
    print("✏️ 已填密码")
    time.sleep(0.8)

    if wait_captcha(sb) == "interactive":
        sb.save_screenshot("acl_captcha_interactive.png")
        send_tg("🖐️", "登录被人机校验拦住", "站点要求点击图片，脚本无法自动完成。")
        return False

    for attempt in (1, 2):
        print(f"🖱️ 提交登录（第 {attempt} 次）...")
        run_js(sb, "(function(){var b=document.querySelector('form button[type=\"submit\"]');"
                   "if(b){b.click();return true;}return false;})()")
        for _ in range(40):
            time.sleep(1)
            if "/dashboard" in (sb.get_current_url() or ""):
                print("✅ 登录成功")
                time.sleep(2)
                dismiss_notifications(sb)
                return True
        print(f"⚠️ 第 {attempt} 次提交没进 dashboard，当前: {sb.get_current_url()}")
        if attempt == 1:
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass
            wait_captcha(sb, 15)

    sb.save_screenshot("acl_login_failed.png")
    return False


# ---------------------------------------------------------------- 通道 A：requests 会话

def make_session(cookies):
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": BASE,
        "Referer": BASE + "/dashboard",
    })
    for c in cookies or []:
        name, value = c.get("name"), c.get("value")
        if not name:
            continue
        s.cookies.set(name, value, domain=c.get("domain") or "aclclouds.com",
                      path=c.get("path") or "/")
    tok = s.cookies.get("XSRF-TOKEN")
    if tok:
        s.headers["X-XSRF-TOKEN"] = unquote(tok)
    print(f"🍪 接管 {len(s.cookies)} 个 Cookie（{'含' if tok else '缺'} XSRF-TOKEN）")
    return s


def api(sess, path, method="GET", body=None, timeout=30):
    url = BASE + path
    try:
        if method == "POST":
            r = sess.post(url, json=body if body is not None else {}, timeout=timeout)
        else:
            r = sess.get(url, timeout=timeout)
    except Exception as e:
        return None, None, f"请求异常: {e}"
    text = r.text or ""
    try:
        data = json.loads(text)
    except Exception:
        data = text
    return r.status_code, data, ""


# ---------------------------------------------------------------- 通道 B：页面内 fetch

_PAGE_RENEW_JS = r"""
var done = arguments[arguments.length - 1];
var readOnlyId = arguments.length > 1 ? arguments[0] : null;
(async function () {
    var m = document.cookie.match(/(?:^|; )XSRF-TOKEN=([^;]*)/);
    var H = {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'X-Requested-With': 'XMLHttpRequest',
        'X-XSRF-TOKEN': m ? decodeURIComponent(m[1]) : ''
    };
    if (readOnlyId) {
        var rr = await fetch('/api/client/hosting/apps/' + readOnlyId, { headers: H });
        var rj = await rr.text();
        return JSON.stringify({ read: rj.slice(0, 400) });
    }
    var lr = await fetch('/api/client/hosting', { headers: H });
    var lt = await lr.text();
    if (lt.trim().charAt(0) !== '{') return JSON.stringify({ fatal: 'NOT_LOGGED_IN', body: lt.slice(0, 120) });
    var list = JSON.parse(lt);
    var apps = list.apps || [];
    var now = Date.now();
    var out = [];
    for (var i = 0; i < apps.length; i++) {
        var a = apps[i];
        var plan = a.plan || {};
        var win = plan.renew_window_days || 0;
        var ra = a.renews_at ? Date.parse(a.renews_at) : null;
        var item = { id: a.id, name: a.name, plan: plan.name || plan.key || '',
                     renews_at: a.renews_at || '', leftS: ra === null ? null : (ra - now) / 1000,
                     status: '', detail: '' };
        if (ra === null) { item.status = 'no_expiry'; out.push(item); continue; }
        if (ra - now < 0) { item.status = 'expired'; out.push(item); continue; }
        if (win && (ra - now) > win * 86400000) { item.status = 'wait'; out.push(item); continue; }
        var r = await fetch('/api/client/hosting/apps/' + a.id + '/renew', { method: 'POST', headers: H, body: '{}' });
        var txt = await r.text();
        if (r.ok) {
            var gj = {};
            try { gj = await (await fetch('/api/client/hosting/apps/' + a.id, { headers: H })).json(); } catch (e) {}
            item.status = 'renewed'; item.detail = gj.renews_at || '';
        } else if (r.status === 403 && txt.toLowerCase().indexOf('captcha') >= 0) {
            item.status = 'captcha'; item.detail = txt.slice(0, 200);
        } else {
            item.status = 'error_' + r.status; item.detail = txt.slice(0, 240);
        }
        out.push(item);
    }
    return JSON.stringify({ apps: out });
})().then(function (t) { done(t); }).catch(function (e) { done('ERR:' + (e && e.message ? e.message : e)); });
"""


# ---------------------------------------------------------------- 页面点击续期（403 兜底）

def ui_renew(sb, sess, app_id):
    print(f"   ↪️ 改走页面点击续期（{app_id}）")
    sb.open(PROJECTS_URL)
    try:
        sb.wait_for_ready_state_complete()
    except Exception:
        pass
    time.sleep(4)
    dismiss_notifications(sb)

    js_click = """
        (function(){
            var row = document.querySelector('li[data-service-id="hosting-%s"]');
            if (!row) return 'NO_ROW';
            var btn = row.querySelector('button[data-renew-action="renew"]');
            if (!btn) return 'NO_BTN';
            btn.scrollIntoView({block:'center'});
            btn.click();
            return 'CLICKED';
        })()
    """ % app_id
    res = run_js(sb, js_click)
    print(f"   🖱️ 点击 Renew → {res}")
    if res != "CLICKED":
        sb.save_screenshot("acl_projects_row_missing.png")
        return False, "", f"页面上没有可点的 Renew（{res}）"

    time.sleep(3)
    for attempt in range(3):
        if cap_state(sb).get("state") in ("done", "missing"):
            break
        print(f"   🔐 Cap 弹窗验证（第 {attempt + 1} 次）")
        run_js(sb, """
            (function(){
                var hosts = document.querySelectorAll('cap-widget');
                for (var i = 0; i < hosts.length; i++) {
                    var h = hosts[i];
                    if (!h.shadowRoot) continue;
                    var t = h.shadowRoot.querySelector('.captcha-trigger');
                    if (t) { t.click(); return true; }
                }
                return false;
            })()
        """)
        for _ in range(20):
            time.sleep(1)
            if cap_state(sb).get("state") == "done":
                break
        if cap_state(sb).get("state") == "done":
            print("   ✅ Cap 验证通过")
            break

    for _ in range(30):
        time.sleep(2)
        if sess is not None:
            code, data, _ = api(sess, f"/api/client/hosting/apps/{app_id}")
        else:
            raw = run_async_js(sb, _PAGE_RENEW_JS, app_id, timeout=40)
            try:
                data = json.loads(json.loads(raw).get("read") or "{}")
            except Exception:
                data = {}
        if isinstance(data, dict) and data.get("renews_at"):
            return True, data["renews_at"], "已在页面完成续期"
    sb.save_screenshot("acl_ui_renew_unconfirmed.png")
    return False, "", "点了 Renew 但没读到新的到期时间"


# ---------------------------------------------------------------- 两条通道

def channel_requests(sb, sess):
    """返回 (results, fatal)。fatal 非空代表通道不可用。"""
    code, data, err = api(sess, "/api/client/hosting")
    if err or not isinstance(data, dict) or "apps" not in data:
        return None, f"读服务列表失败 HTTP {code} {err or str(data)[:160]}"

    apps = data.get("apps") or []
    if not apps:
        return [], ""

    results = []
    for a in apps:
        app_id = a.get("id")
        name = a.get("name") or "?"
        plan = a.get("plan") or {}
        plan_name = plan.get("name") or plan.get("key") or ""
        win = plan.get("renew_window_days") or 0
        renews_at = a.get("renews_at") or ""
        item = {"id": app_id, "name": name, "plan": plan_name, "renews_at": renews_at,
                "win": win, "status": "", "detail": ""}

        ra = parse_iso(renews_at)
        if not ra:
            item["status"] = "no_expiry"
            results.append(item)
            continue
        left = (ra - datetime.now(timezone.utc)).total_seconds()
        item["left"] = left
        if left < 0:
            item["status"] = "expired"
            results.append(item)
            continue
        if win and left > win * 86400:
            item["status"] = "wait"
            results.append(item)
            continue

        code, data2, err2 = api(sess, f"/api/client/hosting/apps/{app_id}/renew", method="POST")
        if err2:
            item["status"] = "error"
            item["detail"] = err2
        elif code and 200 <= code < 300:
            code3, d3, _ = api(sess, f"/api/client/hosting/apps/{app_id}")
            item["status"] = "renewed"
            item["detail"] = d3.get("renews_at", "") if isinstance(d3, dict) else ""
        else:
            detail = err_detail(data2)
            low = (str(data2) + detail).lower()
            if code == 403 and "captcha" in low:
                ok, new_at, note = ui_renew(sb, sess, app_id)
                item["status"] = "renewed" if ok else "failed_captcha"
                item["detail"] = new_at or note
            elif "too_early" in low:
                item["status"] = "wait"
                item["detail"] = detail
            else:
                item["status"] = f"error_{code}"
                item["detail"] = detail
        results.append(item)
    return results, ""


def channel_browser(sb, sess):
    """在页面里 fetch，适合 Cookie 交接失败时兜底。返回 (results, fatal)。"""
    raw = run_async_js(sb, _PAGE_RENEW_JS)
    if not raw or str(raw).startswith("ERR:"):
        return None, f"页面内请求异常 {raw}"
    data = json.loads(raw)
    if data.get("fatal"):
        return None, f"页面内未登录 {data.get('fatal')}"
    out = []
    for a in data.get("apps") or []:
        item = {"id": a.get("id"), "name": a.get("name"), "plan": a.get("plan"),
                "renews_at": a.get("renews_at"), "left": a.get("leftS"),
                "status": a.get("status"), "detail": a.get("detail") or ""}
        out.append(item)
    return out, ""


# ---------------------------------------------------------------- 主流程

def report(results):
    lines, renewed, failed, waited = [], 0, 0, 0
    for r in results:
        name, plan = r["name"], r["plan"]
        status, detail = r["status"], r.get("detail") or ""
        left = r.get("left")

        if status == "renewed":
            renewed += 1
            lines.append(f"• {name}（{plan}）：✅ 续期成功，新到期 {fmt_hkt(detail)}")
        elif status == "wait":
            waited += 1
            if left is not None:
                lines.append(f"• {name}（{plan}）：⏳ 未到续期时间，还剩 {human_left(left)}")
            else:
                lines.append(f"• {name}（{plan}）：⏳ 未到续期时间（{detail}）")
        elif status == "expired":
            waited += 1
            lines.append(f"• {name}（{plan}）：⌛ 已过期 {human_left(left or 0)}")
        elif status == "no_expiry":
            lines.append(f"• {name}（{plan}）：ℹ️ 无到期时间，跳过")
        elif status == "failed_captcha":
            failed += 1
            lines.append(f"• {name}（{plan}）：❌ 需人机校验且页面兜底失败（{detail}）")
        else:
            failed += 1
            lines.append(f"• {name}（{plan}）：❌ 续期失败 {status} {detail}")

    text = "\n".join(lines)
    print("\n" + text)

    if failed:
        send_tg("❌", f"续期结束：成功 {renewed}，失败 {failed}", text)
        return 1
    if renewed:
        send_tg("✅", f"续期成功 {renewed} 个服务", text)
        return 0
    if NOTIFY_ALWAYS:
        send_tg("⏳", "未到续期时间", text)
    return 0


def main():
    print("#" * 25)
    print("   ACLClouds 自动续期（浏览器 + 双通道）")
    print("#" * 25)

    watched = ["ACL_EMAIL", "EMAIL", "ACL_USER", "USERNAME", "LOGIN", "ACL_ACCOUNT",
               "ACL_PASSWORD", "PASSWORD", "ACL_PASS", "TG_BOT_TOKEN", "TG_CHAT_ID"]
    print("🔎 环境变量：")
    for n in watched:
        v = os.environ.get(n)
        print(f"   {n:<14} = {'空' if not v else str(len(v)) + ' 字符'}")
    print(f"   → 取用：邮箱来自 {EMAIL_SRC or '无'}，密码来自 {PASS_SRC or '无'}")

    if not EMAIL or not PASSWORD:
        print("❌ 没读到账号密码：ACL_EMAIL / ACL_PASSWORD（也接受 EMAIL / PASSWORD）为空。")
        print("   请到 Settings → Secrets and variables → Actions → 【Secrets】标签页核对名称。")
        send_tg("❌", "配置缺失", "没读到账号密码，请在仓库 Secrets 里核对 ACL_EMAIL / ACL_PASSWORD")
        return 1

    is_proxy = (os.environ.get("IS_PROXY") or "false").lower() == "true"
    proxy = (os.environ.get("PROXY_SERVER") or "").strip() or "http://127.0.0.1:1081"
    kwargs = {"uc": True, "headless": False}
    if is_proxy:
        print(f"🔗 挂载代理: {proxy}")
        kwargs["proxy"] = proxy
        os.environ.setdefault("HTTP_PROXY", proxy)
        os.environ.setdefault("HTTPS_PROXY", proxy)
    else:
        print("🌐 未使用代理，直连访问")

    with SB(**kwargs) as sb:
        try:
            sb.open("https://api.ip.sb/ip")
            print(f"📍 当前出口 IP: {(sb.get_text('body') or '').strip()}")
        except Exception:
            pass

        if not login(sb):
            return 2

        cookies = get_cookies(sb)
        sess = make_session(cookies) if cookies else None

        results, fatal = (None, "没有 Cookie")
        if sess is not None:
            results, fatal = channel_requests(sb, sess)
            if fatal:
                print(f"⚠️ 通道 A（requests+Cookie）不可用：{fatal}")

        if results is None:
            print("↪️ 切到通道 B（页面内请求）")
            results, fatal_b = channel_browser(sb, sess)
            if results is None:
                msg = f"通道 A：{fatal}；通道 B：{fatal_b}"
                print(f"❌ 两条通道都失败：{msg}")
                send_tg("❌", "读服务列表失败", msg[:400])
                return 1

        if not results:
            print("ℹ️ 账号下没有 hosting 服务")
            send_tg("ℹ️", "没有找到服务", "账号下没有 hosting 服务")
            return 0

        return report(results)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        import traceback
        traceback.print_exc()
        send_tg("❌", "脚本异常", str(e)[:300])
        sys.exit(1)
