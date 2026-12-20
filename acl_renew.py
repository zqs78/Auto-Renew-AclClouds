#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ACLClouds 免费服务自动续期（接口直连版）

站点：https://aclclouds.com
流程：登录（含 cap 人机校验）→ GET /api/client/hosting 取服务列表
      → 判断是否进入续期窗口（plan.renew_window_days）→ POST /api/client/hosting/apps/{id}/renew

环境变量：
  ACL_EMAIL / ACL_PASSWORD      账号密码（也兼容 EMAIL / PASSWORD）
  TG_BOT_TOKEN / TG_CHAT_ID     Telegram 通知（可选）
  IS_PROXY / PROXY_SERVER       可选代理，例如 http://127.0.0.1:1081
  NOTIFY_ALWAYS                 默认 true：未到窗口也推 TG；设 false 则只推成功/失败
  NO_FALLBACK                   设 true 时，人机校验失败也推 TG（无浏览器兜底时用）

退出码：
  0  正常（含“未到续期时间”）
  3  人机校验要求交互（交给浏览器兜底）
  1  其他失败
"""

import os
import sys
import json
import time
import random
import urllib.parse
from datetime import datetime, timezone, timedelta

import requests

BASE = "https://aclclouds.com"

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
NO_FALLBACK = (os.environ.get("NO_FALLBACK") or "").lower() == "true"

HKT = timezone(timedelta(hours=8))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class CaptchaInteractive(Exception):
    """站点要求点击图片人机校验，接口直连拿不到 token。"""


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
    text += f"\n👤 续期账户: {masked}\n⏱️ 续期时间: {now}"

    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=15,
        )
        if r.status_code == 200:
            print("📩 Telegram 通知发送成功！")
        else:
            print(f"⚠️ Telegram 通知发送失败: {r.text[:200]}")
    except Exception as e:
        print(f"⚠️ Telegram 通知发送异常: {e}")


# ---------------------------------------------------------------- 站点客户端

class AclClient:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": BASE,
            "Referer": BASE + "/auth/login",
        })
        self._sync_xsrf()

    def _sync_xsrf(self):
        tok = self.s.cookies.get("XSRF-TOKEN")
        if tok:
            self.s.headers["X-XSRF-TOKEN"] = urllib.parse.unquote(tok)

    def _get(self, path, **kw):
        r = self.s.get(BASE + path, timeout=30, **kw)
        self._sync_xsrf()
        return r

    def _post(self, path, payload=None, **kw):
        r = self.s.post(BASE + path, json=(payload if payload is not None else {}), timeout=60, **kw)
        self._sync_xsrf()
        return r

    # --- 人机校验 ---
    def captcha_token(self, context="login", rounds=3):
        last = ""
        for i in range(1, rounds + 1):
            ch = self._get(f"/auth/captcha/challenge?context={context}").json()
            # 模拟人类填表耗时，太快会被判定为机器人
            elapsed = random.randint(1800, 3200)
            time.sleep(elapsed / 1000.0)
            r = self._post("/auth/captcha", {
                "context": ch.get("context", context),
                "id": ch.get("id"),
                "ts": ch.get("ts"),
                "sig": ch.get("sig"),
                "elapsed": elapsed,
            })
            try:
                j = r.json()
            except Exception:
                raise RuntimeError(f"人机校验返回异常: {r.status_code} {r.text[:200]}")

            if j.get("passed") and j.get("token"):
                print(f"✅ 人机校验通过（第 {i} 轮，elapsed={elapsed}ms）")
                return j["token"]

            if j.get("interactive"):
                last = f"interactive(target={j.get('target')}, options={len(j.get('options') or [])})"
                print(f"⚠️ 第 {i} 轮被要求点击图片校验 {last}")
                continue
            last = json.dumps(j, ensure_ascii=False)[:200]
            print(f"⚠️ 第 {i} 轮人机校验未通过: {last}")

        raise CaptchaInteractive(last or "unknown")

    # --- 登录 ---
    def warmup(self):
        self._get("/auth/login", headers={"Accept": "text/html"})
        self._get("/sanctum/csrf-cookie")

    def login(self):
        self.warmup()
        token = self.captcha_token("login")
        r = self._post("/auth/login", {
            "user": EMAIL,
            "password": PASSWORD,
            "captcha_token": token,
            "captcha_answer": "",
            "marketing_attribution": {},
        })
        if r.status_code >= 400:
            raise RuntimeError(f"登录接口失败: {r.status_code} {r.text[:300]}")

        # 验证会话是否真的建立
        h = self._get("/api/client/hosting")
        if "application/json" not in (h.headers.get("content-type") or ""):
            raise RuntimeError("登录后仍拿不到接口数据（会话未建立，可能是账号/密码或 2FA 问题）")
        print("✅ 登录成功")

    # --- 服务 ---
    def apps(self):
        r = self._get("/api/client/hosting")
        r.raise_for_status()
        return r.json().get("apps") or []

    def app(self, app_id):
        r = self._get(f"/api/client/hosting/apps/{app_id}")
        return r.json() if r.status_code == 200 else {}

    def renew(self, app_id):
        r = self._post(f"/api/client/hosting/apps/{app_id}/renew")
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:300]}
        return r.status_code, body


# ---------------------------------------------------------------- 工具

def parse_time(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def human_left(delta):
    total = int(delta.total_seconds())
    if total < 0:
        total = -total
        d, h = total // 86400, (total % 86400) // 3600
        return f"已过期 {d} 天 {h} 小时"
    d, h = total // 86400, (total % 86400) // 3600
    return f"{d} 天 {h} 小时"


def err_detail(body):
    """兼容 {errors:[{code,detail}]} 与 {error:'xxx'} 两种返回。"""
    if not isinstance(body, dict):
        return str(body)[:200]
    errs = body.get("errors")
    if isinstance(errs, list) and errs:
        e = errs[0] or {}
        return f"{e.get('code') or e.get('status') or ''} {e.get('detail') or ''}".strip() or json.dumps(e, ensure_ascii=False)[:200]
    if body.get("error"):
        meta = []
        if body.get("hours_remaining"):
            meta.append(f"还需等 {int(body['hours_remaining'])} 小时")
        if body.get("days_remaining"):
            meta.append(f"还需等 {body['days_remaining']} 天")
        return " ".join([str(body["error"])] + meta)
    return json.dumps(body, ensure_ascii=False)[:200]


# ---------------------------------------------------------------- 主流程

def main():
    print("#" * 25)
    print("   ACLClouds 自动续期（接口直连）")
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
        send_tg("❌", "配置缺失",
                "没读到账号密码，请在仓库 Secrets 里核对 ACL_EMAIL / ACL_PASSWORD")
        return 1

    proxy = (os.environ.get("PROXY_SERVER") or "").strip()
    if (os.environ.get("IS_PROXY") or "false").lower() == "true" or proxy:
        proxy = proxy or "http://127.0.0.1:1081"
        print(f"🔗 使用代理: {proxy}")
        os.environ.setdefault("HTTP_PROXY", proxy)
        os.environ.setdefault("HTTPS_PROXY", proxy)

    cli = AclClient()
    try:
        cli.login()
    except CaptchaInteractive as e:
        print(f"🖐️ 站点要求点击图片人机校验，接口直连无法通过：{e}")
        if NO_FALLBACK:
            send_tg("🖐️", "需要人工验证", "接口直连被人机校验拦截，请改用浏览器模式（browser_only）。")
        return 3
    except Exception as e:
        print(f"❌ 登录失败: {e}")
        send_tg("❌", "登录失败", str(e)[:300])
        return 1

    try:
        apps = cli.apps()
    except Exception as e:
        print(f"❌ 读取服务列表失败: {e}")
        send_tg("❌", "读取服务列表失败", str(e)[:300])
        return 1

    if not apps:
        print("ℹ️ 账号下没有可续期的托管服务")
        send_tg("ℹ️", "没有找到服务", "账号下没有 hosting 服务")
        return 0

    now = datetime.now(timezone.utc)
    lines, renewed, skipped, failed = [], 0, 0, 0

    for a in apps:
        name = a.get("name") or a.get("id")
        plan = a.get("plan") or {}
        ra = parse_time(a.get("renews_at"))
        window = plan.get("renew_window_days") or 0
        if not ra:
            lines.append(f"• {name}：ℹ️ 无到期时间（付费/长期服务），跳过")
            skipped += 1
            continue

        left = ra - now
        left_days = left.total_seconds() / 86400
        print(f"\n📦 {name}（{plan.get('name')}）到期 {ra.astimezone(HKT):%Y-%m-%d %H:%M}，还剩 {human_left(left)}，窗口 {window} 天")

        if left.total_seconds() < 0:
            lines.append(f"• {name}：⌛ {human_left(left)}（服务可能已暂停）")
            skipped += 1
            continue

        if window and left_days > window:
            lines.append(f"• {name}：⏳ 未到续期时间，还剩 {human_left(left)}")
            skipped += 1
            continue

        code, body = cli.renew(a["id"])
        print(f"   续期返回 {code}: {json.dumps(body, ensure_ascii=False)[:300]}")

        if 200 <= code < 300:
            new_t = parse_time(cli.app(a["id"]).get("renews_at"))
            renewed += 1
            if new_t:
                lines.append(f"• {name}：✅ 续期成功，新到期 {new_t.astimezone(HKT):%Y-%m-%d %H:%M}")
            else:
                lines.append(f"• {name}：✅ 续期成功")
        else:
            detail = err_detail(body)
            if code == 422 and "too_early" in str(body).lower():
                skipped += 1
                lines.append(f"• {name}：⏳ 未到续期时间（{detail}）")
                continue
            failed += 1
            if code == 403 and "captcha" in str(body).lower():
                lines.append(f"• {name}：🖐️ 续期需人机校验，请用浏览器模式")
            elif code == 402:
                lines.append(f"• {name}：💳 需要付款（免费额度可能已用尽）")
            else:
                lines.append(f"• {name}：❌ 续期失败 {detail}")

    detail_text = "\n".join(lines)
    print("\n" + detail_text)

    if failed:
        send_tg("❌", f"续期结束：成功 {renewed}，失败 {failed}", detail_text)
        return 1
    if renewed:
        send_tg("✅", f"续期成功 {renewed} 个服务", detail_text)
        return 0
    if NOTIFY_ALWAYS:
        send_tg("⏳", "未到续期时间", detail_text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        import traceback
        traceback.print_exc()
        send_tg("❌", "脚本异常", str(e)[:300])
        sys.exit(1)
