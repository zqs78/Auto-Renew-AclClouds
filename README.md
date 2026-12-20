# Auto-Renew-ACLClouds

ACLClouds（`aclclouds.com`）免费版本 **Discord bot / 网页服务** 自动续期，跑在 GitHub Actions 上，结果推 Telegram。

## 它做了什么

1. 用 `ACL_EMAIL` / `ACL_PASSWORD` 登录 `https://aclclouds.com/auth/login`
2. 过站点的人机校验（Cap 组件，token 写进 `input[name="cap-token"]`）
3. `GET /api/client/hosting` 读出账号下所有托管服务（bot 和网页服务都在这一份列表里）
4. 逐个判断是否进入续期窗口：`plan.renew_window_days` 天前才允许续
   - 免费 bot（plan `free`）：`renew_window_days = 2`，`renew_days = 4`
   - 免费网页（plan `web-free`）：`renew_window_days = 7`，`renew_days = 30`
5. 在窗口内的服务调用 `POST /api/client/hosting/apps/{id}/renew`，成功后回读新的 `renews_at`
6. 汇总结果推 Telegram

## 两套脚本

| 文件 | 通道 | 说明 |
| --- | --- | --- |
| `acl_renew_browser.py` | SeleniumBase UC 浏览器（**默认路径**） | 真实 Chrome 登录，登录后在页面内用 `fetch` 调接口续期；若续期返回 `403 captcha_required`，自动退回页面点 Renew + Cap 复选框 |
| `acl_renew.py` | 纯 requests 快通道（可选） | 十几秒跑完；人机校验是「点击图片」时无法通过，会退出码 3 |

工作流默认只跑浏览器通道（勾 `fast_first` 才会先试接口快通道，成功则跳过浏览器）。

实测结论：从机房 / 云主机 IP 直连时，站点的人机校验几乎必定要求**点击图片**（`interactive`），requests 通道拿不到 token；真实浏览器打开登录页后 Cap 组件会静默通过（`data-state=done`，`input[name="cap-token"]` 写入 58 字符 token）。所以可靠路径是浏览器。

## Secrets（Settings → Secrets and variables → Actions）

| 名称 | 必填 | 说明 |
| --- | --- | --- |
| `ACL_EMAIL` | ✅ | 登录邮箱/用户名，例如 `xxx@outlook.tw` |
| `ACL_PASSWORD` | ✅ | 登录密码（该站密码可与邮箱相同） |
| `TG_BOT_TOKEN` | 可选 | Telegram bot token |
| `TG_CHAT_ID` | 可选 | Telegram chat id |
| `NODE_LINK` | 可选 | 勾选 `use_proxy` 时才用，节点链接（vless/vmess 等） |

## 定时

```yaml
on:
  schedule:
  - cron: '30 22 * * *'   # 每天 22:30 UTC = 次日 06:30 北京时间
  - cron: '30 8 * * *'    # 每天 08:30 UTC = 16:30 北京时间（第二枪）
```

⚠️ 关于 `*/3` 的坑：`cron` 的 5 个字段是 `分 时 日 月 周`。写 `30 22 */3 * *` 里的 `*/3` 落的是**「日」**字段，意思是「每月 1、4、7、10…号」，不是「每 3 天」。要每天跑就写 `30 22 * * *`；真要「每 3 天」得写 `30 22 */3 * *` 并且接受它其实是按「每月第 1/4/7…天」跳的，不是严格 72 小时一次。

## 手动触发

Actions → `ACLClouds Auto Renew` → Run workflow：

- `fast_first`：先跑 requests 快通道，成功就跳过浏览器（默认关，机房 IP 上基本不会成功）
- `use_proxy`：挂载代理后再跑（需先配好 `NODE_LINK`）

## 和佬王 Auto-Renew-AclClouds 的关系

他的脚本不能直接用在这个账号上：它的服务列表取自 `GET /api/client`（Pterodactyl 风格，读取 `data[].attributes.{can_renew,expires_at,renewal.opens_at,identifier}`），而 aclclouds 的 `/api/client` 在免费 hosting 账号上返回**空列表** `data: []`，所以他的 `renewable` 永远为空，只会推「当前没有待续期的服务」。他的登录段和 Cap 处理思路是对的，本项目的登录/Cap 部分与之一致，并吸收了它的 Cap `data-state` 检测与「页面点 Renew + 复选框」兜底做法。

## 常见返回

| 返回 | 含义 | 处理 |
| --- | --- | --- |
| `422 renew_too_early` | 还没进续期窗口 | 正常，等窗口开了再跑 |
| `403 captcha_required` | 续期动作本身要人机校验 | 用浏览器模式再跑一次 |
| `402 / requires_payment` | 需要付款（免费额度用尽） | 账号侧处理 |
| 登录返回 `Captcha incorrect.` | 人机校验 token 缺失/失效 | 走浏览器模式 |

## 注意

- 免费版 `free` 计划每续一次只加 4 天，窗口只有 2 天，所以脚本必须**每天**跑，别改成每周。
- 站点页面语言会跟随 IP/浏览器，脚本里用的是 `input#username`、`input[type="password"]`、`form button[type="submit"]` 这类与语言无关的选择器。
- 续期是幂等的：续完 `renews_at` 前移，下一次跑会自动判定「未到窗口」，不会重复叠加。
