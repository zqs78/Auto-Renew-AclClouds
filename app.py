#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import time
import requests
from datetime import datetime, timedelta, timezone
from seleniumbase import SB
from selenium.common.exceptions import ElementClickInterceptedException, WebDriverException, StaleElementReferenceException
from selenium.webdriver.common.by import By
from zoneinfo import ZoneInfo

# ----- 配置（从环境变量读取或在双引号内填写） -----
EMAIL = os.getenv('EMAIL') or ""         # 邮箱必填
PASSWORD = os.getenv('PASSWORD') or ""   # 密码必填
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""  # CHAT_ID 可选
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or "" # BOT_TOKEN 可选，需同时填写CHAT_ID生效

LOGIN_PATH = '/auth/login'
LOGIN_URL = f'https://aclclouds.com{LOGIN_PATH}'
BASE_URL = 'https://aclclouds.com'
PROJECTS_URL = f'{BASE_URL}/dashboard/projects'
DASHBOARD_URL = f'{BASE_URL}/dashboard'

def beijing_time_str():
    try:
        return datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        return datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')

def send_telegram(message):
    if TG_BOT_TOKEN and TG_CHAT_ID:
        url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
        data = {'chat_id': TG_CHAT_ID, 'text': message}
        try:
            requests.post(url, data=data, timeout=10)
            print(f"Telegram sent: {message[:50]}...")
        except Exception as e:
            print(f"Failed to send Telegram: {e}")
    else:
        print(f"[Telegram disabled] {message}")

def wait_for_url_change(sb, original_url, timeout=30):
    start_time = time.time()
    while time.time() - start_time < timeout:
        current_url = sb.get_current_url()
        if current_url != original_url:
            return True
        sb.sleep(0.5)
    raise Exception(f"等待 URL 变化超时 ({timeout}秒)，当前仍为: {original_url}")

def is_login_page(sb):
    return LOGIN_PATH in sb.get_current_url()

def is_logged_in(sb):
    current_url = sb.get_current_url()
    return BASE_URL in current_url and LOGIN_PATH not in current_url

def scroll_to_selector(sb, selector):
    sb.scroll_to(selector)
    sb.sleep(0.2)

def safe_click_element(sb, element, label):
    try:
        sb.driver.execute_script(
            'arguments[0].scrollIntoView({block: "center", inline: "center"});',
            element,
        )
        sb.sleep(0.5)

        try:
            element.click()
            return True
        except (ElementClickInterceptedException, WebDriverException, StaleElementReferenceException) as e:
            print(f"{label} 普通点击失败，改用 JavaScript 点击: {e}")

        sb.driver.execute_script('arguments[0].click();', element)
        sb.sleep(0.5)
        return True
    except StaleElementReferenceException:
        print(f"{label} 元素已失效，点击前需要重新定位")
        return False

def element_text(element):
    try:
        return element.text.strip()
    except Exception:
        return ''

def unique_elements(elements):
    unique = []
    seen = set()
    for element in elements:
        element_id = getattr(element, 'id', None)
        if element_id and element_id in seen:
            continue
        if element_id:
            seen.add(element_id)
        unique.append(element)
    return unique

def element_contains(parent, child):
    if parent == child:
        return True
    try:
        return parent.find_elements(By.XPATH, './/*').count(child) > 0
    except Exception:
        return False

def dedupe_project_cards(cards):
    cards = unique_elements(cards)
    if not cards:
        return []

    keep = []
    for card in cards:
        card_text = element_text(card)
        if len(card_text) < 3:
            continue

        duplicate = False
        for kept in list(keep):
            kept_text = element_text(kept)
            if element_contains(kept, card):
                duplicate = True
                break
            if element_contains(card, kept):
                if len(card_text) > len(kept_text):
                    keep.remove(kept)
                else:
                    duplicate = True
                break

        if not duplicate:
            keep.append(card)

    deduped = []
    seen_signatures = set()
    for card in keep:
        text = element_text(card)
        name = ''
        for line in text.splitlines():
            line = line.strip()
            if line and not re.search(r'expires|renewal|renew|reactivate|suspended|expiry|expire|valid|续期|重新激活|恢复|暂停|过期|到期', line, re.I):
                name = line
                break
        signature = (name.lower(), get_project_expiry(card).lower())
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        deduped.append(card)

    return deduped

def find_elements(root, selector):
    by = By.XPATH if selector.startswith(('/', './/')) else By.CSS_SELECTOR
    return root.find_elements(by, selector)

def find_renew_buttons(root):
    selectors = [
        '.projects-renew-btn',
        # 续期按钮已改为图标按钮，没有文字，只能靠 title / aria-label 识别
        './/button['
        'contains(translate(@title, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "renew") or '
        'contains(translate(@aria-label, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "renew")]',
        './/button['
        'contains(translate(@title, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "reactivate") or '
        'contains(translate(@aria-label, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "reactivate")]',
        './/button[contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "renew")]',
        './/button[contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "reactivate")]',
        './/*[(@role="button" or self::a) and contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "renew")]',
        './/*[(@role="button" or self::a) and contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "reactivate")]',
    ]
    buttons = []
    for selector in selectors:
        try:
            buttons.extend(find_elements(root, selector))
        except Exception:
            continue
    return unique_elements([button for button in buttons if element_text(button) or button.is_displayed()])

def find_card_container_from_child(sb, child):
    return sb.driver.execute_script(
        '''
        const start = arguments[0];
        let node = start;
        for (let i = 0; node && i < 10; i += 1, node = node.parentElement) {
          const text = (node.innerText || '').trim();
          const cls = (node.className || '').toString().toLowerCase();
          const looksLikeProject = /renew|reactivate|suspended|expiry|expire|expires|valid|续期|重新激活|恢复|暂停|过期|到期/i.test(text);
          const looksLikeCard = /card|project|service|server|item|row/.test(cls);
          if (node !== start && text.length > 20 && (looksLikeProject || looksLikeCard)) {
            return node;
          }
        }
        return start.parentElement || start;
        ''',
        child,
    )

def find_project_cards(sb):
    candidate_selectors = [
        '.projects-card',
        '[class*="projects-card"]',
        '[class*="project"][class*="card"]',
        '[class*="Project"][class*="Card"]',
        '[class*="service"][class*="card"]',
        '[class*="server"][class*="card"]',
        'article',
    ]
    cards = []
    for selector in candidate_selectors:
        try:
            for card in sb.driver.find_elements(By.CSS_SELECTOR, selector):
                text = element_text(card).lower()
                if any(keyword in text for keyword in ['renew', 'reactivate', 'suspended', 'expiry', 'expire', 'valid', '续期', '重新激活', '恢复', '暂停', '过期', '到期']):
                    cards.append(card)
        except Exception:
            continue

    if cards:
        return dedupe_project_cards(cards)

    for button in find_renew_buttons(sb.driver):
        try:
            cards.append(find_card_container_from_child(sb, button))
        except Exception:
            continue

    if cards:
        return dedupe_project_cards(cards)

    expiry_xpath = (
        '//*[contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "expiry") '
        'or contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "expire") '
        'or contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "valid") '
        'or contains(normalize-space(.), "过期") or contains(normalize-space(.), "到期")]'
    )
    for elem in sb.driver.find_elements(By.XPATH, expiry_xpath):
        try:
            cards.append(find_card_container_from_child(sb, elem))
        except Exception:
            continue

    return dedupe_project_cards(cards)

def extract_date_like(text):
    if not text:
        return ''
    patterns = [
        r'\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?',
        r'\d{1,2}[-/]\d{1,2}[-/]\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?',
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    return ''

def extract_duration_like(text):
    if not text:
        return ''

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for idx, line in enumerate(lines):
        if re.search(r'expires\s+in|剩余|还有', line, re.I) and idx + 1 < len(lines):
            candidate = lines[idx + 1]
            if extract_date_like(candidate) or re.search(r'\d', candidate):
                # “Expires in”标签单独占一行，时长值在下一行，去掉标签只保留数值
                return re.sub(r'^(?:expires\s*in|剩余|还有)\s*[:：]?\s*', '', candidate, flags=re.I).strip()

    match = re.search(
        r'(?:expires\s*in\s*)?(\d+\s*(?:days|day|d|j|天|日)\s*\d*\s*(?:hours|hour|h|小时)?)',
        text,
        re.I,
    )
    if match:
        return match.group(1).strip()

    match = re.search(r'\d+\s*(?:hours|hour|h|小时)', text, re.I)
    if match:
        return match.group(0).strip()

    return ''

def get_project_name(card, idx):
    selectors = [
        '.projects-card-title',
        'h1',
        'h2',
        'h3',
        'h4',
        '[class*="title"]',
        '[class*="name"]',
    ]
    for selector in selectors:
        try:
            for elem in card.find_elements(By.CSS_SELECTOR, selector):
                text = element_text(elem)
                if text and len(text) <= 80 and 'renew' not in text.lower() and 'expiry' not in text.lower() and not extract_duration_like(text):
                    return text
        except Exception:
            continue

    for line in element_text(card).splitlines():
        line = line.strip()
        if line and len(line) <= 80 and not extract_duration_like(line) and not re.search(r'renew|reactivate|suspended|expiry|expire|valid|续期|重新激活|恢复|暂停|过期|到期', line, re.I):
            return line
    return f"项目 #{idx}"

def get_project_expiry(card):
    selectors = [
        '.projects-expiry-value',
        '.projects-service-cell--expiry strong',
        '[class*="expiry"] strong',
        '[class*="expiry"] [class*="value"]',
        '[class*="expiry"]',
        '[class*="expire"]',
        '[class*="Expires"]',
        './/*[contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "expiry")]',
        './/*[contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "expire")]',
        './/*[contains(translate(normalize-space(.), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "valid")]',
        './/*[contains(normalize-space(.), "过期") or contains(normalize-space(.), "到期")]',
    ]
    for selector in selectors:
        try:
            for elem in find_elements(card, selector):
                text = element_text(elem)
                date_text = extract_date_like(text)
                if date_text:
                    return date_text
                duration_text = extract_duration_like(text)
                if duration_text:
                    return duration_text
                if text and len(text) <= 120:
                    return text
        except Exception:
            continue

    card_text = element_text(card)
    return extract_date_like(card_text) or extract_duration_like(card_text) or '未知'

def get_renewal_available_note(card):
    text = element_text(card)
    patterns = [
        r'Renewal\s+will\s+be\s+available[^\n]*',
        r'可续期[^\n]*',
        r'续期[^\n]*前[^\n]*',
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(0).strip()
    return ''

def get_card_by_index(sb, idx):
    cards = find_project_cards(sb)
    if idx <= len(cards):
        return cards[idx - 1]
    return None

def get_renew_note(card):
    selectors = [
        '.projects-renew-note',
        '[class*="renew-note"]',
        '[class*="note"]',
        '[class*="tip"]',
    ]
    for selector in selectors:
        try:
            for elem in card.find_elements(By.CSS_SELECTOR, selector):
                text = element_text(elem)
                if text:
                    return text
        except Exception:
            continue
    return '未到续期时间'

def get_action_button_label(button):
    text = element_text(button)
    # 图标按钮没有文字，从 title / aria-label 里取按钮含义
    for attr in ('aria-label', 'title'):
        try:
            value = (button.get_attribute(attr) or '').strip()
        except Exception:
            value = ''
        if value:
            text = f"{text} {value}"
    lowered = text.lower()
    if 'reactivate' in lowered or '重新激活' in text or '恢复' in text:
        return 'Reactivate'
    return 'Renew'

def log_projects_page_diagnostics(sb):
    current_url = sb.get_current_url()
    title = sb.get_title()
    body_text = ''
    try:
        body_text = sb.driver.find_element(By.TAG_NAME, 'body').text.strip()
    except Exception:
        pass
    print(f"项目页诊断 URL: {current_url}")
    print(f"项目页诊断标题: {title}")
    print(f"项目页可见文本摘要: {body_text[:1200]}")

def has_renew_antibot_modal(sb):
    selectors = [
        '//div[contains(., "Anti-bot confirmation")]',
        '//div[contains(., "Confirm you are human")]',
        '//div[contains(., "I am not a robot")]',
        '//div[contains(., "Confirmation anti-robot")]',
        '//div[contains(., "Confirmez que vous êtes humain")]',
    ]
    for selector in selectors:
        try:
            if any(elem.is_displayed() for elem in sb.driver.find_elements(By.XPATH, selector)):
                return True
        except Exception:
            continue
    return False

def get_cap_widget_state(sb):
    """读取 Cap 验证组件当前状态：initial / verifying / done / error / missing。

    Cap 组件渲染在 <cap-widget> 的 shadow DOM 里，成功（绿色对勾）时
    .captcha 元素的 data-state 属性为 done。
    """
    return sb.driver.execute_script(
        '''
        const hosts = document.querySelectorAll('cap-widget');
        for (const host of hosts) {
          if (!host.shadowRoot) continue;
          const box = host.shadowRoot.querySelector('.captcha');
          if (box) return box.getAttribute('data-state') || 'initial';
        }
        return 'missing';
        '''
    )

def find_cap_trigger(sb):
    """定位 Cap 组件里 "Verify you're human" 前面的复选框（shadow DOM 内）。"""
    return sb.driver.execute_script(
        '''
        const hosts = document.querySelectorAll('cap-widget');
        for (const host of hosts) {
          if (!host.shadowRoot) continue;
          const trigger = host.shadowRoot.querySelector('.captcha-trigger');
          if (trigger) return trigger;
        }
        return null;
        '''
    )

def click_captcha_checkbox(sb, label='验证码', timeout=10):
    """新版 Cap 人机验证：点击 "Verify you're human" 前面的复选框，
    等待 5 秒后检查是否出现绿色对勾（data-state=done），出现即代表验证通过。"""
    max_attempts = 3
    state = ''
    for attempt in range(1, max_attempts + 1):
        try:
            sb.wait_for_element_visible('cap-widget', timeout=timeout)
        except Exception as e:
            print(f"{label} 未找到 Cap 验证组件: {e}")
            return False

        if attempt > 1:
            print(f"{label} 第 {attempt} 次尝试...")

        trigger = find_cap_trigger(sb)
        if trigger is None:
            print(f"{label} 未找到验证复选框")
            return False

        try:
            sb.driver.execute_script(
                'arguments[0].scrollIntoView({block: "center", inline: "center"});',
                trigger,
            )
        except Exception:
            pass

        # verifying 状态下说明上一次点击仍在校验中，不要重复点击
        state = get_cap_widget_state(sb)
        if state != 'verifying':
            try:
                trigger.click()
                print(f"{label} 已点击 Verify you're human 复选框")
            except (ElementClickInterceptedException, WebDriverException, StaleElementReferenceException) as e:
                print(f"{label} 普通点击失败，改用 JavaScript 点击: {e}")
                try:
                    sb.driver.execute_script('arguments[0].click();', trigger)
                except Exception as e2:
                    print(f"{label} JavaScript 点击也失败: {e2}")
                    return False

        # 等待 5 秒，让 Cap 开始校验
        sb.sleep(5)

        # 轮询等待绿色对勾（成功状态 data-state=done）
        start_time = time.time()
        while time.time() - start_time < 30:
            state = get_cap_widget_state(sb)
            if state == 'done':
                print(f"{label} 验证通过（绿色对勾已出现）")
                return True
            if state == 'error':
                print(f"{label} 本次校验未通过（error 状态），准备重试")
                break
            sb.sleep(1)

    print(f"{label} 验证未通过，最后状态: {state}")
    return False

# ==========================================================================
# 【已停用】2026-10 登录页验证码改版为 Cap 人机验证组件（shadow DOM），
# 不再出现“点击候选词”的图形验证码挑战，以下旧逻辑整体注释保留备查。
# ==========================================================================
# def handle_captcha_challenge(sb, label='验证码', timeout=20):
#     """处理图形验证码挑战：先等待挑战加载，再尝试点击对应图像。"""
#     start_time = time.time()
#     challenge = None
#     last_error = None
#     challenge_selectors = [
#         '.auth-captcha-challenge',
#         '.auth-capcha-challenge',
#         '//*[contains(@class, "captcha") and contains(@class, "challenge")]',
#         '//*[contains(@aria-label, "Click on ") or contains(@aria-label, "Select ") or contains(@class, "challenge")]',
#     ]

#     def get_challenge():
#         for selector in challenge_selectors:
#             try:
#                 if selector.startswith('/'):
#                     elems = sb.driver.find_elements(By.XPATH, selector)
#                     for elem in elems:
#                         if elem.is_displayed():
#                             return elem
#                 else:
#                     elem = sb.wait_for_element_visible(selector, timeout=1)
#                     if elem and elem.is_displayed():
#                         return elem
#             except Exception:
#                 continue
#         return None

#     while time.time() - start_time < timeout:
#         challenge = get_challenge()
#         if challenge:
#             print(f"{label} 检测到图形验证码挑战")
#             break
#         try:
#             checkbox = sb.driver.find_element(By.CSS_SELECTOR, 'div.auth-captcha-inner[role="checkbox"]')
#             if checkbox.get_attribute('aria-checked') == 'true':
#                 print(f"{label} 验证复选框已勾选，验证码流程已完成")
#                 return True
#         except Exception:
#             pass
#         sb.sleep(0.3)

#     if not challenge:
#         print(f"{label} 等待验证码挑战加载超时: {last_error}")
#         return False

#     target = ''
#     try:
#         prompt = challenge.find_element(By.CSS_SELECTOR, '.auth-captcha-prompt strong')
#         target = prompt.text.strip()
#     except Exception:
#         pass
#     if not target:
#         try:
#             prompt = challenge.find_element(By.CSS_SELECTOR, '.auth-capcha-prompt strong')
#             target = prompt.text.strip()
#         except Exception:
#             pass
#     if not target:
#         aria_label = challenge.get_attribute('aria-label') or ''
#         if 'Click on ' in aria_label:
#             target = aria_label.split('Click on ')[-1].strip()

#     print(f"{label} 目标文本: {target or '未识别'}")

#     option_selectors = [
#         '.auth-captcha-option',
#         '.auth-capcha-option',
#         '[class*="captcha-option"]',
#         '[class*="capcha-option"]',
#         'button',
#         'a',
#         '[role="button"]',
#         'img',
#     ]

#     def get_options(challenge_elem):
#         options = []
#         for sel in option_selectors:
#             try:
#                 elems = challenge_elem.find_elements(By.CSS_SELECTOR, sel)
#                 options.extend(elems)
#             except Exception:
#                 continue

#         unique = []
#         seen = set()
#         for elem in options:
#             try:
#                 if not elem.is_displayed() or not elem.is_enabled():
#                     continue
#                 elem_id = getattr(elem, 'id', None)
#                 if elem_id and elem_id in seen:
#                     continue
#                 if elem_id:
#                     seen.add(elem_id)
#                 unique.append(elem)
#             except Exception:
#                 continue
#         return unique

#     options = get_options(challenge)
#     if not options:
#         print(f"{label} 未找到可点击的选项")
#         return False

#     matched = None
#     if target:
#         for opt in options:
#             opt_text = (opt.text or '').strip()
#             if not opt_text:
#                 try:
#                     img = opt.find_element(By.TAG_NAME, 'img')
#                     opt_text = (img.get_attribute('alt') or '').strip()
#                 except Exception:
#                     pass
#             if not opt_text:
#                 try:
#                     opt_text = (opt.get_attribute('aria-label') or '').strip()
#                 except Exception:
#                     pass
#             if target.lower() in opt_text.lower():
#                 matched = opt
#                 break

#     attempts = 0
#     max_attempts = 8
#     while attempts < max_attempts:
#         challenge = get_challenge()
#         if not challenge:
#             return False

#         options = get_options(challenge)
#         if not options:
#             print(f"{label} 当前挑战没有可点击选项，重试中...")
#             attempts += 1
#             sb.sleep(0.8)
#             continue

#         current_target = ''
#         try:
#             prompt = challenge.find_element(By.CSS_SELECTOR, '.auth-captcha-prompt strong')
#             current_target = prompt.text.strip()
#         except Exception:
#             pass
#         if not current_target:
#             aria_label = challenge.get_attribute('aria-label') or ''
#             if 'Click on ' in aria_label:
#                 current_target = aria_label.split('Click on ')[-1].strip()

#         candidate = None
#         if target and current_target and current_target.lower() == target.lower():
#             for opt in options:
#                 opt_text = (opt.text or '').strip()
#                 if not opt_text:
#                     try:
#                         img = opt.find_element(By.TAG_NAME, 'img')
#                         opt_text = (img.get_attribute('alt') or '').strip()
#                     except Exception:
#                         pass
#                 if not opt_text:
#                     try:
#                         opt_text = (opt.get_attribute('aria-label') or '').strip()
#                     except Exception:
#                         pass
#                 if target.lower() in opt_text.lower():
#                     candidate = opt
#                     break

#         if candidate is None:
#             candidate = options[0]

#         print(f"{label} 点击候选选项 #{attempts + 1} ...")
#         clicked = safe_click_element(sb, candidate, f"{label} 选项候选")
#         if not clicked:
#             attempts += 1
#             sb.sleep(0.8)
#             continue

#         sb.sleep(4.5)

#         try:
#             checkbox = sb.driver.find_element(By.CSS_SELECTOR, 'div.auth-captcha-inner[role="checkbox"]')
#             if checkbox.get_attribute('aria-checked') == 'true':
#                 print(f"{label} 验证复选框已勾选，验证码流程已完成")
#                 return True
#         except Exception:
#             pass

#         if not get_challenge():
#             print(f"{label} 挑战已消失，验证完成")
#             return True

#         attempts += 1

#     print(f"{label} 多次尝试后仍未完成验证码")
#     return False

def mask_email(email):
    if not email or '@' not in email:
        return email or ''

    local, domain = email.split('@', 1)
    if len(local) <= 2:
        masked_local = local[0] + '****' if local else '****'
    elif len(local) <= 4:
        masked_local = f"{local[0]}****{local[-1]}"
    else:
        masked_local = f"{local[:2]}****{local[-2:]}"
    return f"{masked_local}@{domain}"

def build_success_message(project_name, old_expiry, new_expiry, next_opens=''):
    masked_email = mask_email(EMAIL)
    lines = [
        "🇫🇷 Aclclouds 续期通知",
        "",
        "✅ 续期成功",
        f"📦 服务: {project_name}",
        f"⏱️ 新过期时间: {new_expiry}",
    ]
    if next_opens and next_opens != '未知':
        lines.append(f"🔄 下次可续期: {next_opens}")
    lines.extend([
        f"👤 登录账户: {masked_email}",
        f"⏱️ 运行时间: {beijing_time_str()}",
    ])
    return "\n".join(lines)

def build_not_yet_due_message(pending_services):
    masked_email = mask_email(EMAIL)
    lines = ["🇫🇷 Aclclouds 续期通知", ""]
    if pending_services:
        lines.append("⏳ 未到续期时间")
        for service in pending_services:
            name = service.get('name') or service_key(service) or '未知服务'
            expiry = format_iso_beijing(service.get('expires_at')) or '未知'
            opens = format_iso_beijing(service_opens_at(service)) or '未知'
            lines.extend([
                f"📦 服务: {name}",
                f"⏱️ 当前过期时间: {expiry}",
                f"🔄 可续期时间: {opens}",
            ])
    else:
        lines.append("✅ 当前没有待续期的服务")
    lines.extend([
        f"👤 登录账户: {masked_email}",
        f"⏱️ 运行时间: {beijing_time_str()}",
    ])
    return "\n".join(lines)

def build_unconfirmed_message(project_name, old_expiry, new_expiry, result_note):
    masked_email = mask_email(EMAIL)
    lines = [
        "🇫🇷 Aclclouds 续期通知",
        "",
        f"❌ 续期状态未确认: {project_name}",
        f"👤 登录账户: {masked_email}",
    ]
    if old_expiry and old_expiry.lower() not in ['suspended', 'paused', '暂停']:
        lines.append(f"旧过期: {old_expiry}")
    lines.extend([
        f"当前过期: {new_expiry}",
        f"页面提示: {result_note or '未发现成功提示'}",
    ])
    return "\n".join(lines)

def handle_renew_antibot(sb, project_name, timeout=15):
    """Renew 后如果弹出 Anti-bot confirmation，则点击确认。"""
    start_time = time.time()
    while time.time() - start_time < timeout:
        if has_renew_antibot_modal(sb):
            print(f"[{project_name}] 检测到续期人机验证窗口")
            return click_captcha_checkbox(sb, '续期人机验证', timeout=5)
        sb.sleep(0.5)

    print(f"[{project_name}] 未检测到续期人机验证窗口，继续等待续期结果")
    return False

def cancel_renew_antibot_dialog(sb):
    """Cap 验证失败时点击续期弹窗里的 Cancel 关闭弹窗。"""
    selectors = [
        '//div[@role="dialog"]//button[normalize-space(.)="Cancel"]',
        '//div[@role="dialog"]//button[normalize-space(.)="Annuler"]',
        '//button[normalize-space(.)="Cancel"]',
        '//button[normalize-space(.)="Annuler"]',
    ]
    for selector in selectors:
        try:
            buttons = [b for b in sb.driver.find_elements(By.XPATH, selector) if b.is_displayed()]
            if buttons:
                safe_click_element(sb, buttons[0], '续期弹窗 Cancel')
                sb.sleep(1)
                return True
        except Exception:
            continue
    return False

def close_notifications_popup(sb, label='通知弹窗', timeout=8):
    """登录后若弹出 Notifications 通知弹窗，点击 Dismiss（或右上角关闭按钮）关掉。

    弹窗结构：div[role="dialog"]（class 含 NotificationModal），内含
    Dismiss 按钮和 aria-label="Fermer" 的关闭按钮。没有弹窗时直接跳过。
    """
    dialog_selectors = [
        '//div[@role="dialog"][contains(@class, "NotificationModal")]',
        '//div[@role="dialog"][@aria-label="Notifications"]',
    ]
    dialog = None
    for selector in dialog_selectors:
        try:
            elems = [el for el in sb.driver.find_elements(By.XPATH, selector) if el.is_displayed()]
            if elems:
                dialog = elems[0]
                break
        except Exception:
            continue

    if dialog is None:
        print(f"未检测到{label}，跳过关闭。")
        return False

    button_xpaths = [
        './/button[contains(normalize-space(.), "Dismiss")]',
        './/button[contains(@class, "NotificationModalSecondaryAction")]',
        './/button[@aria-label="Fermer" or @aria-label="Close"]',
        './/button[contains(@class, "NotificationModalClose")]',
    ]
    for selector in button_xpaths:
        try:
            buttons = [b for b in dialog.find_elements(By.XPATH, selector) if b.is_displayed()]
        except Exception:
            continue
        if buttons:
            safe_click_element(sb, buttons[0], f'{label} 关闭按钮')
            sb.sleep(1)
            print(f"{label} 已关闭。")
            return True

    print(f"{label} 未找到可点击的关闭按钮。")
    return False

# ==========================================================================
# 新版面板（2026-12 起）：
#   - dashboard 用 “Pending renewals” 列表展示待续期服务；
#   - My services 页面的服务行带 data-service-id，续期按钮带 data-renew-action；
#   - 站点自身接口 /api/client 返回精确的 expires_at 和 renewal.opens_at。
# 续期成功后按钮位置会从 “Renew” 变成 “Renewable from <时间>”，
# 同时接口里的 expires_at / renewal.opens_at 会更新，以此判断续期是否成功。
# ==========================================================================

def fetch_client_services(sb):
    """读取站点自身的 /api/client 接口，返回服务列表；失败返回 None。"""
    try:
        result = sb.driver.execute_async_script(
            '''
            const done = arguments[arguments.length - 1];
            fetch('/api/client', {credentials: 'same-origin', headers: {'Accept': 'application/json'}})
              .then(r => r.json().then(data => done({ok: r.ok, status: r.status, data: data})))
              .catch(e => done({ok: false, status: -1, error: String(e)}));
            '''
        )
    except Exception as e:
        print(f"读取服务列表失败: {e}")
        return None

    if not isinstance(result, dict) or not result.get('ok'):
        print(f"读取服务列表失败: {result}")
        return None

    items = (result.get('data') or {}).get('data') or []
    services = []
    for item in items:
        if not isinstance(item, dict):
            continue
        attrs = item.get('attributes')
        services.append(attrs if isinstance(attrs, dict) else item)
    return services

def service_key(service):
    return str(service.get('identifier') or service.get('uuid') or service.get('id') or service.get('name') or '')

def service_is_suspended(service):
    status = str(service.get('status') or '').lower()
    return bool(service.get('is_suspended')) or bool(service.get('suspended_at')) or status == 'suspended'

def service_can_renew(service):
    # 以站点接口的 can_renew 为准；suspended 的服务是否可续期也由该字段决定
    return bool(service.get('can_renew'))

def service_opens_at(service):
    renewal = service.get('renewal') or {}
    return renewal.get('opens_at') or service.get('renew_opens_at') or ''

def service_auto_renew(service):
    renewal = service.get('renewal') or {}
    return bool(renewal.get('auto'))

def parse_iso_datetime(value):
    try:
        text = str(value).replace('Z', '+00:00')
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None

def format_iso_beijing(value):
    """把接口返回的 ISO 时间转换为北京时间字符串。"""
    dt = parse_iso_datetime(value)
    if dt is None:
        return str(value) if value else ''
    try:
        tz = ZoneInfo('Asia/Shanghai')
    except Exception:
        tz = timezone(timedelta(hours=8))
    return dt.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')

def is_future_iso(value):
    dt = parse_iso_datetime(value)
    return bool(dt) and dt > datetime.now(timezone.utc)

def iso_equal(first, second):
    first_dt = parse_iso_datetime(first)
    second_dt = parse_iso_datetime(second)
    if first_dt is not None and second_dt is not None:
        return first_dt == second_dt
    return str(first) == str(second)

def service_expiring_within(service, days=7):
    dt = parse_iso_datetime(service.get('expires_at'))
    if dt is None:
        return False
    delta = dt - datetime.now(timezone.utc)
    return timedelta(0) <= delta <= timedelta(days=days)

def find_service_row(sb, service):
    """在 My services 页面按 data-service-id 定位服务行。"""
    key = service_key(service)
    if key:
        try:
            for row in sb.driver.find_elements(By.CSS_SELECTOR, f'li[data-service-id="{key}"]'):
                if row.is_displayed():
                    return row
        except Exception:
            pass

    name = (service.get('name') or '').strip()
    if name:
        try:
            for row in sb.driver.find_elements(By.CSS_SELECTOR, 'li[data-service-id]'):
                try:
                    row_name = row.find_element(By.CSS_SELECTOR, 'h3').text.strip()
                except Exception:
                    row_name = ''
                if row_name == name and row.is_displayed():
                    return row
        except Exception:
            pass
    return None

def wait_for_service_row(sb, service, timeout=20):
    start_time = time.time()
    while time.time() - start_time < timeout:
        row = find_service_row(sb, service)
        if row is not None:
            return row
        sb.sleep(1)
    return None

def find_row_renew_button(row):
    """在服务行里找可点击的 Renew 按钮（data-renew-action=renew）。"""
    if row is None:
        return None

    try:
        for btn in row.find_elements(By.CSS_SELECTOR, 'button[data-renew-action="renew"]'):
            if btn.is_displayed() and btn.is_enabled():
                return btn
    except Exception:
        pass

    # 兼容旧版/其他语言：按按钮文案兜底
    try:
        for btn in row.find_elements(By.CSS_SELECTOR, '.hp-renew-action button'):
            if not btn.is_displayed() or not btn.is_enabled():
                continue
            text = (btn.text or '').strip().lower()
            if 'renew' in text or 'renouvel' in text:
                return btn
    except Exception:
        pass
    return None

def get_row_renewal_info(row):
    """读取服务行里的过期时间、剩余时间和续期按钮状态。"""
    info = {'name': '', 'expires_text': '', 'count_text': '', 'note': '', 'action_text': '', 'action_kind': ''}
    if row is None:
        return info
    for field, selector in (
        ('name', 'h3'),
        ('expires_text', '.hp-renew-date span'),
        ('count_text', '.hp-renew-count'),
        ('note', '.hp-renew-note'),
    ):
        try:
            info[field] = row.find_element(By.CSS_SELECTOR, selector).text.strip()
        except Exception:
            continue
    try:
        btn = row.find_element(By.CSS_SELECTOR, '.hp-renew-action button')
        info['action_text'] = btn.text.strip()
        info['action_kind'] = btn.get_attribute('data-renew-action') or ''
    except Exception:
        pass
    return info

def get_renew_ui_message(sb):
    """读取页面上的续期结果提示，返回 (text, is_error)。"""
    try:
        for elem in sb.driver.find_elements(By.CSS_SELECTOR, '.hp-renew-msg'):
            if elem.is_displayed():
                cls = elem.get_attribute('class') or ''
                return elem.text.strip(), 'hp-renew-msg--error' in cls
    except Exception:
        pass
    return '', False

def wait_for_renew_result(sb, service, old_expires_at, timeout=60):
    """点击 Renew 后等待续期结果。

    续期成功后站点会更新服务的 expires_at / renewal.opens_at，并把按钮上的
    “Renew” 换成 “Renewable from ...”。返回 (success, new_expiry, next_opens, note)。
    """
    key = service_key(service)
    old_opens_at = service_opens_at(service)
    start_time = time.time()
    note = ''
    current = dict(service)

    # 记录点击前的按钮状态，只有 “Renew -> Renewable from ...” 的变化才算成功
    initial_row = find_service_row(sb, service)
    initial_action_kind = get_row_renewal_info(initial_row).get('action_kind') or ''

    while time.time() - start_time < timeout:
        ui_text, ui_error = get_renew_ui_message(sb)
        if ui_text:
            note = ui_text

        url = ''
        try:
            url = sb.get_current_url()
        except Exception:
            pass
        if '/checkout' in url or 'bot-offer' in url:
            return (
                False,
                format_iso_beijing(current.get('expires_at')) or '未知',
                format_iso_beijing(service_opens_at(current)) or '未知',
                '续期需要付款，已跳转到结算页面',
            )

        services = fetch_client_services(sb)
        if services is not None:
            found = None
            for svc in services:
                if service_key(svc) == key:
                    found = svc
                    break

            if found is None:
                return True, '未知', '未知', '服务已从列表移除'

            current = found
            new_expires_at = current.get('expires_at') or ''
            new_opens_at = service_opens_at(current)
            can_renew_now = service_can_renew(current)

            if old_expires_at and new_expires_at and not iso_equal(old_expires_at, new_expires_at):
                return True, format_iso_beijing(new_expires_at), format_iso_beijing(new_opens_at) or '未知', note or '过期时间已更新'
            if not can_renew_now and new_opens_at and is_future_iso(new_opens_at) and not iso_equal(old_opens_at, new_opens_at):
                return True, format_iso_beijing(new_expires_at) or '未知', format_iso_beijing(new_opens_at) or '未知', note or '续期完成'
            if ui_text and not ui_error and re.search(r'renewed|renouvel', ui_text, re.I):
                return True, format_iso_beijing(new_expires_at) or '未知', format_iso_beijing(new_opens_at) or '未知', ui_text

        else:
            # 接口暂时读不到时，用页面按钮状态兜底：Renew -> Renewable from ...
            row = find_service_row(sb, current)
            if row is not None:
                info = get_row_renewal_info(row)
                if (
                    initial_action_kind == 'renew'
                    and info.get('action_kind') == 'opens'
                    and info.get('action_text')
                ):
                    opens_text = info['action_text']
                    return True, '未知', opens_text, opens_text

        sb.sleep(2)

    return (
        False,
        format_iso_beijing(current.get('expires_at')) or '未知',
        format_iso_beijing(service_opens_at(current)) or '未知',
        note or '等待续期结果超时',
    )

def js_set_input_value(sb, selector, value):
    sb.execute_script(
        '''
        const el = document.querySelector(arguments[0]);
        if (!el) return false;
        el.focus();
        el.value = arguments[1];
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.dispatchEvent(new Event('blur', { bubbles: true }));
        return true;
        ''',
        selector,
        value,
    )

def fill_input(sb, selector, value, label, timeout=15):
    sb.wait_for_element_visible(selector, timeout=timeout)
    scroll_to_selector(sb, selector)
    sb.click(selector)
    sb.clear(selector)
    sb.type(selector, value)

    entered_value = sb.get_value(selector)
    if label == '密码':
        print(f"{label}输入框当前值长度: {len(entered_value)}")
    else:
        print(f"{label}输入框当前值: '{entered_value}'")

    if entered_value != value:
        print(f"{label}输入未生效，使用 JavaScript 强制赋值并触发事件")
        js_set_input_value(sb, selector, value)
        entered_value = sb.get_value(selector)
        if label == '密码':
            print(f"JS 赋值后{label}长度: {len(entered_value)}")
        else:
            print(f"JS 赋值后{label}值: '{entered_value}'")

    return entered_value == value

def login(sb, email, password):
    """执行登录，返回是否成功"""
    print("开始登录流程...")

    # ---- 填写邮箱 ----
    if not fill_input(sb, '#username', email, '邮箱'):
        print("⚠️ 邮箱仍未能正确填入，可能页面有动态行为。")

    # ---- 填写密码 ----
    if not fill_input(sb, '#password', password, '密码'):
        print("⚠️ 密码仍未能正确填入。")

    ######## 已移除验证码
    # # ---- 验证码（2026-10 改版：Cap 组件，点击复选框后等 5 秒检查绿色对勾）----
    # captcha_ok = click_captcha_checkbox(sb, '登录验证码', timeout=15)
    # if not captcha_ok:
    #     print("⚠️ 登录验证码未完成，暂不点击登录按钮，避免直接提交。")
    #     return False

    sb.sleep(2)

    # ---- 点击登录按钮 ----
    login_page_url = sb.get_current_url()
    clicked = False

    # 优先尝试提交按钮
    for selector in ['button[type="submit"]', 'div.auth-submit-btn',
                     '//button[contains(text(), "Sign in")]',
                     '//div[contains(text(), "Sign in")]']:
        try:
            sb.wait_for_element_visible(selector, timeout=5)
            scroll_to_selector(sb, selector)
            sb.click(selector)
            clicked = True
            print(f"点击 Sign in 使用: {selector}")
            break
        except Exception as e:
            print(f"选择器 {selector} 失败: {e}")
    if not clicked:
        print("所有选择器失败，使用 JS 点击")
        sb.execute_script('''
            var els = document.querySelectorAll('div, button, a');
            for (var el of els) {
                if (el.textContent.trim() === 'Sign in') {
                    el.click();
                    return true;
                }
            }
            return false;
        ''')

    # ---- 等待登录结果 ----
    try:
        wait_for_url_change(sb, login_page_url, timeout=30)
        if '/auth/login' not in sb.get_current_url():
            sb.assert_title('Home | ACLClouds')
            print("✅ 登录成功！")
            return True
        else:
            # 提取错误信息
            error_msg = ""
            try:
                errors = sb.driver.find_elements(By.CSS_SELECTOR, '.auth-error-text, .alert-danger, .error-message')
                error_msg = errors[0].text.strip() if errors else ''
            except:
                pass
            print(f"❌ 登录失败，错误: {error_msg}")
            return False
    except Exception as e:
        print(f"登录过程异常: {e}")
        return False
    
# 获取当前出口ip
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

def main():

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.getenv('S5_PROXY') or os.getenv('PROXY_SERVER') or "socks://127.0.0.1:1080"

    sb_options = {'uc': True, 'headless': False}
    if IS_PROXY:
        sb_options['proxy'] = PROXY_SERVER
        print(f"🔗 挂载代理: {PROXY_SERVER}")
    else:
        print("🍭 未使用代理，直连访问")

    with SB(**sb_options) as sb:   # 本地调试 headless=False，CI 改为 True
        try:
            ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"获取出口IP失败: {e}")

        sb.set_window_size(1366, 768)

        sb.open(LOGIN_URL)
        sb.wait_for_ready_state_complete()
        time.sleep(2)

        if is_login_page(sb):
            print("执行正常登录...")
            if not EMAIL or not PASSWORD:
                print("❌ 未配置 ACL_EMAIL 或 ACL_PASSWORD，无法执行账号密码登录。")
                send_telegram("⚠️ 未配置 ACL_EMAIL 或 ACL_PASSWORD。")
                return
            if not login(sb, EMAIL, PASSWORD):
                return
        elif is_logged_in(sb):
            print(f"✅ 当前已登录。URL: {sb.get_current_url()}，标题: {sb.get_title()}")
        else:
            print(f"❌ 未能确认登录状态。URL: {sb.get_current_url()}，标题: {sb.get_title()}")
            send_telegram("⚠️ 未能确认登录状态，请检查账号密码配置。")
            return

        # 2. 进入 dashboard 首页，关闭登录后的 Notifications 通知弹窗
        sb.open(DASHBOARD_URL)
        sb.wait_for_ready_state_complete()
        time.sleep(3)
        close_notifications_popup(sb)

        # 3. 读取服务列表：/api/client 返回精确的 expires_at 与 renewal.opens_at
        services = fetch_client_services(sb)
        if services is None:
            print("❌ 无法通过 /api/client 读取服务列表。")
            log_projects_page_diagnostics(sb)
            send_telegram("⚠️ 无法读取服务列表，请检查登录状态或页面接口。")
            return

        renewable = [service for service in services if service_can_renew(service)]
        pending = [
            service for service in services
            if not service_can_renew(service)
            and not service_is_suspended(service)
            and not service_auto_renew(service)
            and service_opens_at(service)
            and is_future_iso(service_opens_at(service))
            and service_expiring_within(service, days=7)
        ]

        # 4. 有可续期服务时，到 My services 页面逐个点击 Renew 并完成 Cap 人机验证
        processed = 0
        attempted = set()
        max_services = 10  # 防止异常页面导致死循环

        if renewable:
            sb.open(PROJECTS_URL)
            sb.wait_for_ready_state_complete()
            time.sleep(4)
            close_notifications_popup(sb)

        while processed < max_services:
            latest_services = fetch_client_services(sb)
            if latest_services is None:
                break

            candidates = [
                service for service in latest_services
                if service_can_renew(service) and service_key(service) not in attempted
            ]
            if not candidates:
                break

            service = candidates[0]
            key = service_key(service)
            attempted.add(key)
            project_name = service.get('name') or key or '未知服务'
            old_expires_at = service.get('expires_at') or ''
            old_expiry = format_iso_beijing(old_expires_at) or '未知'
            print(f"[{project_name}] 当前过期: {old_expiry}（服务ID: {key or '未知'}）")

            row = wait_for_service_row(sb, service, timeout=20)
            button = find_row_renew_button(row)
            if button is None:
                print(f"[{project_name}] 未找到 Renew 按钮，刷新页面重试。")
                sb.open(PROJECTS_URL)
                sb.wait_for_ready_state_complete()
                time.sleep(4)
                close_notifications_popup(sb)
                row = wait_for_service_row(sb, service, timeout=20)
                button = find_row_renew_button(row)

            if button is None:
                print(f"[{project_name}] 页面上没有可点击的 Renew 按钮，跳过。")
                send_telegram(f"⚠️ {project_name} 显示可续期，但页面上找不到 Renew 按钮。")
                processed += 1
                continue

            try:
                clicked = safe_click_element(sb, button, f"[{project_name}] Renew按钮")
                if not clicked:
                    print(f"[{project_name}] 首次点击失败，重新定位按钮重试。")
                    row = find_service_row(sb, service)
                    button = find_row_renew_button(row)
                    if button is not None:
                        safe_click_element(sb, button, f"[{project_name}] Renew按钮(重试)")
                print(f"[{project_name}] 点击 Renew...")
                captcha_ok = handle_renew_antibot(sb, project_name)
                if not captcha_ok:
                    print(f"[{project_name}] 未检测到 Cap 验证弹窗，继续等待续期结果。")
                    cancel_renew_antibot_dialog(sb)

                success, new_expiry, next_opens, result_note = wait_for_renew_result(
                    sb, service, old_expires_at, timeout=60
                )
                if success:
                    print(f"续期成功！状态: {result_note}，新过期: {new_expiry}，下次可续期: {next_opens}")
                    send_telegram(build_success_message(project_name, old_expiry, new_expiry, next_opens))
                else:
                    print(f"续期状态未确认: {result_note}")
                    send_telegram(build_unconfirmed_message(project_name, old_expiry, new_expiry, result_note))
            except Exception as e:
                print(f"处理 [{project_name}] 出错: {e}")
                send_telegram(f"🇫🇷 Aclclouds 续期通知\n\n⚠️ 处理出错: {str(e)}")

            processed += 1

            # 回到 My services 页面，准备处理下一个服务
            sb.open(PROJECTS_URL)
            sb.wait_for_ready_state_complete()
            time.sleep(3)
            close_notifications_popup(sb)

        if processed == 0:
            if renewable:
                print("❌ 检测到可续期服务，但未能完成续期流程。")
                log_projects_page_diagnostics(sb)
                send_telegram("⚠️ 检测到可续期服务，但未能完成续期流程，请检查页面。")
            else:
                if pending:
                    print("当前没有可续期的服务，以下服务未到续期时间：")
                    for service in pending:
                        name = service.get('name') or service_key(service) or '未知服务'
                        print(
                            f"[{name}] 当前过期: {format_iso_beijing(service.get('expires_at')) or '未知'}"
                            f"，可续期时间: {format_iso_beijing(service_opens_at(service)) or '未知'}"
                        )
                else:
                    print("当前没有可续期的服务。")
                send_telegram(build_not_yet_due_message(pending))

        print("所有项目处理完成。")

if __name__ == '__main__':
    main()
