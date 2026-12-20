#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ACLClouds 免费服务自动续期（浏览器版，SeleniumBase UC）

流程：
  1. 真实 Chrome 打开 /auth/login，填账号密码
  2. 等 Cap 人机校验静默通过（token 写进 input[name="cap-token"]，shadow DOM 里 data-state=done）
  3. 登录后在页面内用 fetch 调接口：
       GET  /api/client/hosting                       取服务列表（bot + 网页服务都在里面）
       POST /api/client/hosting/apps/{id}/renew       续期（无 body）
       GET  /api/client/hosting/apps/{id}             回读新的 renews_at
  4. 若续期返回 403 captcha_required，则退回 UI：在 /dashboard/projects 点该服务的 Renew
     按钮，并在弹出的 Cap 弹窗里点「Verify you're human」复选框
  5. 结果推 Telegram

环境变量：
  ACL_EMAIL / ACL_PASSWORD   账号密码（兼容 EMAIL / PASSWORD）
  TG_BOT_TOKEN / TG_CHAT_ID  Telegram 通知（可选）
  IS_PROXY / PROXY_SERVER    可选代理，例如 http://127.0.0.1:1081
  NOTIFY_ALWAYS              默认 true：未到窗口也推；设 false 只推成功/失败

退出码：0 正常 / 1 失败 / 2 需要人工点击图片人机校验
"""

import os
import sys
import json
import time
from datetime import datetime, timezone, timedelta

import requests
from seleniumbase import SB

BASE = "https://aclclouds.com"
LOGIN_URL = BASE + "/auth/login"
DASHBOARD_URL = BASE + "/dashboard"
PROJECTS_URL = BASE + "/dashboard/projects"

EMAIL = os.environ.get("ACL_EMAIL") or os.environ.get("EMAIL") or ""
PASSWORD = os.environ.get("ACL_PASSWORD") or os.environ.get("PASSWORD") or ""
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""
NOTIFY_ALWAYS = (os.environ.get("NOTIFY_ALWAYS") or "true").lower() != "false"

HKT = timezone(timedelta(hours=8))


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


# ---------------------------------------------------------------- 页面脚本

# 一次读出：cap token 长度 / cap 组件状态（shadow DOM）/ 是否被要求点图片
_CAP_STATE_JS = """
(function(){
    var inp = document.querySelector('input[name="cap-token"]');
    var tokenLen = inp && inp.value ? inp.value.length : 0;
    var state = 'missing';
    var hosts = document.querySelectorAll('cap-widget');
    for (var i = 0; i < hosts.length; i++) {
        var h = hosts[i];
        if (!h.shadowRoot) continue;
        var box = h.shadowRoot.querySelector('.captcha');
        if (box) { state = box.getAttribute('data-state') || 'initial'; break; }
    }
    var box2 = document.querySelector('.auth-captcha-options');
    var p = document.querySelector('.auth-captcha-prompt');
    return JSON.stringify({
        tokenLen: tokenLen,
        state: state,
        interactive: !!box2,
        prompt: p ? p.innerText.trim() : ''
    });
})()
"""

_FILL_JS = """
(function(args){
    var el = document.querySelector(args.sel);
    if (!el) return false;
    var setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    if (setter) { setter.call(el, args.val); } else { el.value = args.val; }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
})(arguments[0])
"""

# 登录后：读列表 → 判断窗口 → 续期 → 回读新到期时间
_RENEW_ASYNC_JS = r"""
var cb = arguments[arguments.length - 1];
(async function () {
    var m = document.cookie.match(/(?:^|; )XSRF-TOKEN=([^;]*)/);
    var xsrf = m ? decodeURIComponent(m[1]) : '';
    var H = {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'X-Requested-With': 'XMLHttpRequest',
        'X-XSRF-TOKEN': xsrf
    };
    var listResp = await fetch('/api/client/hosting', { headers: H });
    var listText = await listResp.text();
    if (listText.trim().charAt(0) !== '{') {
        return JSON.stringify({ fatal: 'NOT_LOGGED_IN', body: listText.slice(0, 120) });
    }
    var list = JSON.parse(listText);
    var apps = list.apps || [];
    var now = Date.now();
    var out = [];
    for (var i = 0; i < apps.length; i++) {
        var a = apps[i];
        var plan = a.plan || {};
        var win = plan.renew_window_days || 0;
        var ra = a.renews_at ? Date.parse(a.renews_at) : null;
        var item = {
            id: a.id, name: a.name, plan: plan.name || '',
            renews_at: a.renews_at || '', window: win,
            leftMs: ra === null ? null : (ra - now),
            status: '', detail: ''
        };
        if (ra === null) {
            item.status = 'no_expiry';
        } else if (ra - now < 0) {
            item.status = 'expired';
        } else if (win && (ra - now) > win * 86400000) {
            item.status = 'wait';
        } else {
            var r = await fetch('/api/client/hosting/apps/' + a.id + '/renew', {
                method: 'POST', headers: H, body: '{}'
            });
            var txt = await r.text();
            if (r.ok) {
                var gj = {};
                try { gj = await (await fetch('/api/client/hosting/apps/' + a.id, { headers: H })).json(); } catch (e) {}
                item.status = 'renewed';
                item.detail = gj.renews_at || '';
            } else if (r.status === 403 && txt.toLowerCase().indexOf('captcha') >= 0) {
                item.status = 'captcha';
                item.detail = txt.slice(0, 200);
            } else {
                item.status = 'error_' + r.status;
                item.detail = txt.slice(0, 240);
            }
        }
        out.push(item);
    }
    return JSON.stringify({ apps: out });
})().then(function (t) { cb(t); }).catch(function (e) { cb('ERR:' + (e && e.message ? e.message : e)); });
"""

# UI 兜底用：读某个 hosting app 当前的 renews_at
_READ_APP_JS = r"""
var cb = arguments[arguments.length - 1];
var appId = arguments[0];
(async function () {
    var m = document.cookie.match(/(?:^|; )XSRF-TOKEN=([^;]*)/);
    var H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','X-XSRF-TOKEN': m ? decodeURIComponent(m[1]) : ''};
    try {
        var r = await fetch('/api/client/hosting/apps/' + appId, { headers: H });
        var j = await r.json();
        return JSON.stringify({ renews_at: j.renews_at || '', suspended: !!j.suspended });
    } catch (e) { return JSON.stringify({ renews_at: '', error: String(e) }); }
})().then(function (t) { cb(t); });
"""


# ---------------------------------------------------------------- 工具

def human_left(ms):
    total = int(abs(ms) / 1000)
    d, h = total // 86400, (total % 86400) // 3600
    return f"{d} 天 {h} 小时"


def fmt_hkt(iso):
    try:
        return datetime.fromisoformat(iso).astimezone(HKT).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return iso or "-"


def err_detail(raw):
    try:
        j = json.loads(raw)
    except Exception:
        return str(raw)[:160]
    errs = j.get("errors")
    if isinstance(errs, list) and errs:
        e = errs[0] or {}
        return f"{e.get('code') or ''} {e.get('detail') or ''}".strip()
    return j.get("error") or j.get("detail") or json.dumps(j, ensure_ascii=False)[:160]


def dismiss_notifications(sb):
    """登录/刷新后常见 Notifications 弹窗，顺手关掉，避免挡住按钮。"""
    for sel in ('//div[@role="dialog"][contains(@class, "NotificationModal")]',):
        try:
            if sb.is_element_visible(sel):
                for btn in sb.find_elements(sel + '//button'):
                    txt = (btn.text or '').strip().lower()
                    if txt in ("dismiss", "fermer", "close"):
                        btn.click()
                        time.sleep(0.8)
                        return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------- 登录

def wait_captcha(sb, max_seconds=25):
    """等 Cap 静默通过：token 落进 input[name=cap-token]，或 shadow DOM 里 data-state=done"""
    print("🛡️ 等待人机校验...")
    clicked = False
    for i in range(max_seconds):
        time.sleep(1)
        try:
            st = json.loads(sb.execute_script(_CAP_STATE_JS) or "{}")
        except Exception:
            st = {}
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
                print("🖱️ 已尝试点击验证组件")
            except Exception as e:
                print(f"ℹ️ 点击验证组件失败（可忽略）: {e}")
    print(f"⚠️ {max_seconds} 秒内没等到校验完成，直接尝试提交")
    return "timeout"


def submit_login(sb):
    try:
        sb.click('form button[type="submit"]')
    except Exception:
        sb.execute_script("""
            var b = document.querySelector('form button[type="submit"]');
            if (b) b.click();
        """)


def login(sb):
    print(f"🌐 打开登录页: {LOGIN_URL}")
    sb.uc_open_with_reconnect(LOGIN_URL, reconnect_time=5)
    time.sleep(3)

    try:
        sb.wait_for_element('input#username, input[name="username"]', timeout=40)
    except Exception:
        print("❌ 登录表单未加载")
        sb.save_screenshot("acl_login_load_fail.png")
        return False

    sb.execute_script(_FILL_JS, {"sel": 'input#username, input[name="username"]', "val": EMAIL})
    time.sleep(0.6)
    sb.execute_script(_FILL_JS, {"sel": 'input[type="password"]', "val": PASSWORD})
    time.sleep(1.0)

    state = wait_captcha(sb)
    if state == "interactive":
        sb.save_screenshot("acl_captcha_interactive.png")
        send_tg("🖐️", "登录被人机校验拦住",
                "站点要求点击图片校验，脚本无法自动完成。请稍后重试或手动登录一次。")
        return False

    for attempt in (1, 2):
        print(f"🖱️ 提交登录（第 {attempt} 次）...")
        submit_login(sb)
        for _ in range(40):
            time.sleep(1)
            if "/dashboard" in (sb.get_current_url() or ""):
                print("✅ 登录成功")
                return True
            if sb.is_element_present('.auth-captcha-error'):
                break
        if "/dashboard" in (sb.get_current_url() or ""):
            print("✅ 登录成功")
            return True

        err = ""
        try:
            if sb.is_element_present('.auth-captcha-error'):
                err = (sb.get_text('.auth-captcha-error') or "").strip()
        except Exception:
            pass
        print(f"⚠️ 第 {attempt} 次提交未进 dashboard{('：' + err) if err else ''}")

        if attempt == 1:
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass
            wait_captcha(sb, 15)

    print(f"❌ 登录失败，当前页面: {sb.get_current_url()}")
    sb.save_screenshot("acl_login_failed.png")
    return False


# ---------------------------------------------------------------- UI 兜底续期

def ui_renew(sb, app_id):
    """接口返回 403 captcha_required 时，退回页面点击 Renew + Cap 复选框。
    返回 (是否成功, 新 renews_at, 提示)"""
    print(f"   ↪️ 改走页面点击续期（{app_id}）")
    sb.open(PROJECTS_URL)
    sb.wait_for_ready_state_complete()
    time.sleep(4)
    dismiss_notifications(sb)

    row_sel = f'li[data-service-id="hosting-{app_id}"]'
    btn_sel = row_sel + ' button[data-renew-action="renew"]'
    try:
        sb.wait_for_element(row_sel, timeout=25)
    except Exception:
        sb.save_screenshot("acl_projects_row_missing.png")
        return False, "", "服务行未找到"

    if not sb.is_element_present(btn_sel):
        # 可能还没进入窗口，或按钮文案变了
        return False, "", "页面上没有可点的 Renew 按钮"

    print("   🖱️ 点击 Renew")
    try:
        sb.execute_script(
            "arguments[0].scrollIntoView({block:'center'}); arguments[0].click();",
            sb.find_element(btn_sel),
        )
    except Exception as e:
        print(f"   ⚠️ 点击失败: {e}")
        return False, "", f"点击 Renew 失败: {e}"

    # 如果弹出 Cap 弹窗：点 shadow DOM 里的复选框，等 data-state=done
    time.sleep(3)
    for attempt in range(3):
        st = {}
        try:
            st = json.loads(sb.execute_script(_CAP_STATE_JS) or "{}")
        except Exception:
            pass
        if st.get("state") in ("done", "missing"):
            break
        print(f"   🔐 Cap 弹窗验证（第 {attempt + 1} 次）")
        try:
            sb.execute_script("""
                var hosts = document.querySelectorAll('cap-widget');
                for (var i = 0; i < hosts.length; i++) {
                    var t = hosts[i].shadowRoot && hosts[i].shadowRoot.querySelector('.captcha-trigger');
                    if (t) { t.click(); return true; }
                }
                return false;
            """)
        except Exception as e:
            print(f"   ⚠️ 点击 Cap 复选框失败: {e}")
        for _ in range(20):
            time.sleep(1)
            try:
                st = json.loads(sb.execute_script(_CAP_STATE_JS) or "{}")
            except Exception:
                st = {}
            if st.get("state") == "done":
                break
        if st.get("state") == "done":
            print("   ✅ Cap 验证通过")
            break

    # 轮询接口确认到期时间是否变化
    for _ in range(30):
        time.sleep(2)
        try:
            info = json.loads(sb.execute_async_script(_READ_APP_JS, app_id) or "{}")
        except Exception:
            info = {}
        if info.get("renews_at"):
            return True, info["renews_at"], "已在页面完成续期"
    sb.save_screenshot("acl_ui_renew_unconfirmed.png")
    return False, "", "点击 Renew 后未读到新的到期时间"


# ---------------------------------------------------------------- 主流程

def main():
    print("#" * 25)
    print("   ACLClouds 自动续期（浏览器模式）")
    print("#" * 25)

    if not EMAIL or not PASSWORD:
        send_tg("❌", "配置缺失", "未设置 ACL_EMAIL / ACL_PASSWORD")
        return 1

    is_proxy = (os.environ.get("IS_PROXY") or "false").lower() == "true"
    proxy = (os.environ.get("PROXY_SERVER") or "").strip() or "http://127.0.0.1:1081"
    kwargs = {"uc": True, "headless": False}
    if is_proxy:
        print(f"🔗 挂载代理: {proxy}")
        kwargs["proxy"] = proxy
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

        print("\n🔄 读取服务列表并续期...")
        try:
            raw = sb.execute_async_script(_RENEW_ASYNC_JS)
        except Exception as e:
            print(f"❌ 执行续期请求失败: {e}")
            send_tg("❌", "续期请求失败", str(e)[:300])
            return 1

        if not raw or str(raw).startswith("ERR:"):
            print(f"❌ 页面内请求异常: {raw}")
            send_tg("❌", "页面内请求异常", str(raw)[:300])
            return 1

        data = json.loads(raw)
        if data.get("fatal") == "NOT_LOGGED_IN":
            send_tg("❌", "登录状态异常", "会话未建立，无法读取服务列表")
            return 1

        apps = data.get("apps") or []
        if not apps:
            print("ℹ️ 没有可续期的服务")
            send_tg("ℹ️", "没有找到服务", "账号下没有 hosting 服务")
            return 0

        lines, renewed, failed, waited = [], 0, 0, 0
        for a in apps:
            name, plan = a["name"], a["plan"]

            if a["status"] == "captcha":
                ok, new_at, note = ui_renew(sb, a["id"])
                if ok and new_at:
                    renewed += 1
                    print(f"✅ {name} 续期成功（页面）→ {fmt_hkt(new_at)}")
                    lines.append(f"• {name}（{plan}）：✅ 续期成功，新到期 {fmt_hkt(new_at)}")
                else:
                    failed += 1
                    lines.append(f"• {name}（{plan}）：❌ 续期需人机校验且页面兜底失败（{note}）")
                continue

            if a["status"] == "renewed":
                renewed += 1
                print(f"✅ {name} 续期成功 → {fmt_hkt(a.get('detail'))}")
                lines.append(f"• {name}（{plan}）：✅ 续期成功，新到期 {fmt_hkt(a.get('detail'))}")
            elif a["status"] == "wait":
                waited += 1
                lines.append(f"• {name}（{plan}）：⏳ 未到续期时间，还剩 {human_left(a['leftMs'])}（窗口 {a['window']} 天）")
            elif a["status"] == "expired":
                waited += 1
                lines.append(f"• {name}（{plan}）：⌛ 已过期 {human_left(a['leftMs'])}")
            elif a["status"] == "no_expiry":
                lines.append(f"• {name}（{plan}）：ℹ️ 无到期时间，跳过")
            else:
                detail = err_detail(a.get("detail") or "")
                low = str(a.get("detail")).lower()
                if "too_early" in low:
                    waited += 1
                    lines.append(f"• {name}（{plan}）：⏳ 未到续期时间（{detail}）")
                else:
                    failed += 1
                    print(f"❌ {name} 续期失败: {a['status']} {detail}")
                    lines.append(f"• {name}（{plan}）：❌ 续期失败 {detail}")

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


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        import traceback
        traceback.print_exc()
        send_tg("❌", "脚本异常", str(e)[:300])
        sys.exit(1)
