# WeChat AutoReply Lab

`wechat-autoreply-lab` 是一个在 Windows 本机运行的实验性微信自动回复工具。它仅通过已登录桌面微信的**可见界面 UI 自动化**读取和发送消息；不是微信官方集成，也不适合作为生产客服系统。

第二版提供仅绑定到 `127.0.0.1` 的本地运营控制台：管理精确白名单与规则、模拟回复、查看 7 天脱敏审计，并在同一进程内启动、停止或暂停轮询。它不会开放局域网或公网访问。

## 安全边界

- 仅限专用测试账号，以及已明确同意自动回复的联系人或群组。
- 默认启用 `dry_run: true`：程序只记录拟发送操作，不会真正发送消息。人工验证无误后才可显式关闭。
- 不使用、不实现协议逆向、抓包改包、Hook、内存注入或批量群发。
- 微信客户端更新、登录失效、窗口不可见或平台风控都可能导致自动化失效；发生异常时应停止真实发送并进行本地告警。
- 个人微信没有面向此用途的受支持机器人接口。若需要长期稳定、合规的客服能力，应评估企业微信的官方能力。

## 当前目标

- 对精确匹配的白名单会话进行规则优先的自动回复。
- 对未命中规则的白名单消息，可选地调用由环境变量配置的兼容云端模型。
- 对白名单会话执行定时通知，并使用本地 SQLite 保存去重和执行状态。
- 提供冷却、去重、暂停和本地告警等保护措施；非白名单会话永不发送。

## 本地准备

需要 Windows、Python 3.12 和一个已登录的专用测试微信账号。项目依赖与开发工具在 `pyproject.toml` 中声明：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
# 如需在已验证的 Windows 测试环境连接桌面微信，再额外安装：
python -m pip install -e ".[windows]"
Copy-Item .env.example .env
```

不要把 `.env`、真实账号信息、聊天内容或模型密钥提交到版本库。

## 控制台（推荐）

安装依赖后启动本机控制台：

```powershell
wechat-autoreply console
# 或：python -m wechat_autoreply console
```

在浏览器打开 `http://127.0.0.1:8765`。首次启动会在 `data/wechat_autoreply.db` 创建安全默认配置：运行器停止、`dry_run` 为 `true`、没有白名单，因此不会发送任何消息。

- 先填写精确会话标题白名单和规则，再用“模拟回复”验证规则命中；模拟不会连接或发送微信消息。
- 保存任意运行、白名单、规则或模型配置时，运行器会先停止并保持暂停；请人工检查后显式启动。
- 模型 API Key 只在控制台中写入 Windows 凭据管理器，数据库和审计日志仅保存凭据引用。保留 `.env` 变量仅用于兼容第一版 JSON 配置。
- 控制台展示消息的脱敏、截断预览；原始聊天正文不会存入 SQLite，审计、去重与定时任务状态会在 7 天后清理。

本机诊断命令：

```powershell
wechat-autoreply diagnose
```

## 配置兼容

示例配置均位于 `config/`，请复制后按实际测试会话修改：

- `settings.example.json`：第一版运行方式、白名单、冷却时间、模型与本地状态设置；`dry_run` 默认值必须保持为 `true`，直到人工验证完成。
- `rules.example.json`：放在 `reply.rules` 下的关键词规则。关键词按不区分大小写的字面子串匹配，优先级数值越大越优先，同优先级按声明顺序处理。
- `notifications.example.json`：定时消息。目标必须是 `reply.whitelist` 中的精确会话标题，Cron 采用五段格式（分 时 日 月 周，周日为 `0`）。
- `.env.example`：可选云端模型凭据的变量名；真实值只放在未跟踪的 `.env`。

第一版 JSON 可一次性导入至控制台数据库：

```powershell
wechat-autoreply import-legacy --settings config/settings.json --rules config/rules.json --notifications config/notifications.json
```

导入后运行器保持暂停。配置中的“测试联系人”和“测试群”只是占位名称。请不要扩大白名单范围，也不要对未经同意的会话开启真实发送。

## 开发检查

```powershell
pytest
ruff check .
ruff format --check .
```

启用 Windows 微信适配器前，先以 `dry_run` 对专用测试账号进行人工回归：验证白名单、规则优先级、冷却与去重、定时任务、暂停开关，以及异常时不发送消息。

## 第一版 CLI 运行方式

先复制三个 JSON 示例文件，使用精确的测试会话标题替换占位白名单；首次保持 `dry_run: true`：

```powershell
Copy-Item config/settings.example.json config/settings.json
Copy-Item config/rules.example.json config/rules.json
Copy-Item config/notifications.example.json config/notifications.json
python -m wechat_autoreply run --once
python -m wechat_autoreply pause
python -m wechat_autoreply status
```

Windows 适配器使用可选的 `wxauto4` UI 自动化后端，只轮询精确白名单会话；首次轮询只建立可见消息快照，不会回复历史消息。为避免 UI ID 变化造成重复发送，同一会话中同一发送者的相同可见文本可能被保守地忽略。运行期间会切换这些测试会话，需在专用、未锁屏的 Windows 用户会话中执行。真实发送还要求同时满足：`dry_run: false`、环境变量 `WECHAT_AUTOREPLY_ALLOW_LIVE_SEND=I_UNDERSTAND_THE_RISK`、已安装 `[windows]` 扩展，并完成专用测试号人工验证。
