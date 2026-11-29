# NokiaWeb 部署指南

一个**零 JavaScript** 的极简 AI 对话页，专为功能机与代理型浏览器（Nokia 220 4G +
Opera Mini 4.4.34）设计，靠 frp 之类的内网穿透暴露到公网即可使用。

- 核心只用 Python 3 标准库；**搜索结果配图**要缩图，需 `pip install Pillow`（可选，缺失只退化不出图）
- 会话存在**服务端** `data/chat/*.jsonl`，一个会话一个文件，完整上下文（含工具调用）
- 单页体积 1.4 ~ 1.9KB，图片只有用户附图和搜索结果配图，无脚本、无 web 字体

> 本文件同时是发布包的 `README.md`。

---

## 一、最低要求

| 项 | 要求 |
|---|---|
| Python | 3.10 或更高（用到 `X | None` 类型语法） |
| 依赖 | 核心无。搜索结果配图需 Pillow（可选，缺失则不出图） |
| 系统 | Windows / Linux 均可 |
| 出网 | 需要能访问 `api.deepseek.com`（国内可直连，无需代理） |
| DeepSeek API Key | 需要自备，见 <https://platform.deepseek.com> |

---

## 二、跑起来

### Windows

双击 **`deploy\start.bat`**（会先杀掉占用 8000 端口的旧进程再启动）。

### Linux

```bash
chmod +x deploy/start.sh
./deploy/start.sh                 # 默认 127.0.0.1:8000
./deploy/start.sh 8080            # 换端口
```

### 通用（任何系统）

```bash
python src/app.py --host 127.0.0.1 --port 8000
```

启动后会打印一行状态，看到这样就对了：

```
NokiaWeb 服务已启动
  地址： http://127.0.0.1:8000/
  状态： 尚未配置 API Key，首次访问会显示输入页
  会话： 服务端 data/chat/*.jsonl（每个会话一个文件，完整上下文）
  口令： 未启用 —— 暴露公网前请设置 access_code
```

然后浏览器打开 `http://127.0.0.1:8000/`，**在电脑上**填一次 API Key，即可开始对话。

> **Key 一定要在电脑上填**。在 Nokia 的 Opera Mini 上输入的话，Key 会先经过 Opera 的
> 转码服务器——这是 Opera Mini 的架构决定的，不是本程序的漏洞。

---

## 三、配置

首次保存 Key 时会自动生成 `data/config.json`。所有项都可在文件里直接改，
**改完不用重启**（每次请求都会重新读配置）。

| 键 | 默认值 | 说明 |
|---|---|---|
| `api_key` | `""` | DeepSeek API Key。也可用环境变量 `DEEPSEEK_API_KEY` 启动，优先级更高 |
| `api_url` | `https://api.deepseek.com/anthropic/v1/messages` | 接口地址。官方 Messages / Responses / Chat Completions 都支持联网工具，本项目沿用 Anthropic 兼容端点 |
| `model` | `deepseek-flash` | 当前可用型号。`deepseek-chat` / `deepseek-reasoner` 已于 2026-07-24 退役 |
| `max_tokens` | `600` | 限流用，压低单次响应时间 |
| `timeout` | `25` | 后端硬超时（秒）。要小于 Opera 代理取源站的约 30 秒超时 |
| `visible_messages` | `6` | 页面上渲染的消息条数，更早的折叠成一行提示 |
| `web_search` | `true` | 联网搜索开关。官方来源由服务端执行，tavily/exa 走客户端工具调用；改 `false` 可省钱省时 |
| `web_search_max_uses` | `2` | tavily/exa 单条回答最多触发几次搜索；官方来源由服务端控制，不使用该值 |
| `image_result_max` | `2` | 搜索结果配图最多几张；`0` 关闭 |
| `image_search` | `bing` | 文字提问出图的图源；`off` 关闭整条链路 |
| `image_search_max` | `2` | 文字提问最多补几张图 |
| `image_search_timeout` | `6` | 抓 Bing 图片结果的超时（秒） |
| `image_search_keywords` | 见 `src/app.py` | 触发文字配图的关键词列表 |
| `image_thumb_px` | `220` | 缩略图宽度，对齐页面 `<img width="220">` |
| `image_fetch_timeout` | `5` | 下载原图的超时（秒），失败退回 302 原图 |
| `search_default` | `deepseek` | 默认搜索来源（`search_providers` 里的键）。官方不额外计费，所以默认用它 |
| `search_providers` | 见下 | 多个搜索来源（对象）：键是内部名（也用于网页上的 `?src=` 切换），值为 `type`/`label`/`base_url`/`api_key`/`model`/`timeout_s`/... 内置 `deepseek`（官方，无需搜索 Key）、`tavily`、`exa` |
| `access_code` | `""` | **访问口令。留空 = 不设闸门。暴露公网前必须填！** |
| `proxy` | `""` | 留空 = 强制直连。要代理时填 `http://127.0.0.1:7890` |
| `system_prompt` | 见 `data/config.json` | 当前是天童爱丽丝人设（720 字，RPG 口吻 + 5 条硬规则），改这里即改人格 |

### 贴图与识图（图片链接）

Opera Mini 4.4 没有文件上传，所以「贴图」是**图片链接**，不是从手机相册选图。

- 对话页的「图片链接」填 `http/https` 地址；提交时服务端构造 Anthropic `image` 块，`deepseek-flash` 识图。
- 只贴图不写字时，自动用「描述这张图片。」作为提问。
- 官方来源下，图片 + 提问还会触发官方**以图搜图**；tavily/exa 下只做识图。
- 页面通过 `/i/<16位ID>` 显示：服务端缩到 220px 再下发，`?full=1` 才是原图的 302。
- 链接上限 2048 字符；JPEG/PNG/GIF/WebP；原图防盗链或已失效时页面可能显示不出来。

### 搜索结果配图（官方以图搜图）

官方图片搜索的结果里带 `image_url`，代码会把它抓下来缩成 220px 的小 JPEG 附在回答后面：

- 最多 `image_result_max` 张（默认 2，设 0 关闭）；缩略图宽度 `image_thumb_px`。
- **必须先缩**：原图常见 800~2000px，转码器转不完会在功能机上显示成一个纯色块。
  这里用 Pillow（`src/imgproc.py`）缩到 220px / q85 / 非渐进，透明图铺白底。
- `/send` 不同步下载图片：先入库返回页面，后台单线程预热缩图；`<img>` 首次请求若还没命中缓存，
  会现缩一次（默认 5 秒超时），失败就退回 302 原图。
- 没装 Pillow 时不会报错，只是搜到的图只能直跳原图（很可能显示为色块）。启动日志「配图」一行会写明。
- 官方只在**用户消息带图**时才走图片搜索；纯文字问「搜几张猫的图」不会走这条链路。

### 文字提问出图（Bing 补搜）

官方图片搜索驱动不了纯文字（`queries` 恒为空数组），所以另有一条自建兜底：

- 问句命中触发词（`image_search_keywords`，默认「图片/照片/壁纸/头像/插画/海报/表情包/搜图/找图/来几张/配图/图集/动图/摄影」）
  且本条消息**没贴图**时，服务端在回答后补搜一次 Bing 图片。
- 结果与官方图搜走同一条渲染路径：存短 ID、`record["images"]`、`<img src="/i/<id>" width="220">`。
- 最多 `image_search_max` 张（默认 2）；`image_search` 设 `off` 可整条关掉；超时 `image_search_timeout`（默认 6 秒）。
- **故意不放单独的「图」字**：「地图」「图书」「图表」会被误伤，改触发词请用 `image_search_keywords`。
- Bing 改版 / 被挡 / 图全失效 → 静默当没搜到，**只是没图，不影响文字回答**。
- 这是抓第三方页面，不是官方接口；实测取图到缩图每张 0.15~0.4 秒，整条链路约 0.4 秒。
- **先搜后答**：命中触发词时先在调用模型前搜好，把张数写进本轮 system，
  回答里才会说「图在下面」——否则模型会老实回答「不能发图」，页面却在下面硬贴两张。
- **图片链接带签名**：`/i/<id>?t=...`。Opera 转码服务器抓 `<img>` 时不带 Cookie，
  只靠 Cookie 鉴权的话真机上永远是破图。
- **查询会先清洗**：「来几张柴犬的图片」只把「柴犬」交给 Bing，
  整句会被带到推荐位、返回无关装饰图。

### 配图开关（页面上一键关）

对话页底部有一行 `图：开 关`，和「搜：官方 关」并列：

- 点 `关` → 写 Cookie `nwimg=off` → 302 回首页；点 `开` → 写 `nwimg=on`。
- **关掉后**：不补搜 Bing 图，官方回答里的 `image_url` 也一并不收——回答里不会再冒出图片。
- **你贴图让它识别仍然照常**（那是识图，不是配图），只是回答里不带图。
- 没写 Cookie 时跟随配置：`image_search: bing` 即默认开，改 `off` 即默认关。
- 配置里一条配图能力都没有（`image_search=off` 且 `image_result_max=0`）时整行不渲染，不给假按钮。
- 已经在历史里的图片不受影响，关开关只影响之后的新回答。

> 官方联网工具不能与自定义工具同时声明。代码按来源分支，切来源时会自动剔除历史里
> 另一条链路的工具块，不需要手工清会话。

---

## 四、会话存在哪（重点）

**会话完全由服务端维护**：一个会话一个 `data/chat/<md5>.jsonl` 文件，一行一条记录，只追加、不重写。

- **会话名**（显示用）= 首条用户消息的前 **3 个字符**；**文件名** = `MD5(这 3 个字符)` + `-` + 创建时间戳 + `.jsonl`
  （时间戳用来防止同名会话互相覆盖）。
- 第一行是 meta（name / created），之后是消息记录。
- 存的是**发给/收自模型的原始消息**，含工具调用的 `tool_use` / `tool_result` 块——
  下一轮把**完整上下文原样回放**：保真，且有利于服务端前缀缓存命中。
- 页面底部的「切换 / 新建」：切换进 `/sessions` 列表选一个；新建会把指针清空，
  下一条消息按它的前 3 字开新会话。删除也在列表里。
- 客户端只存一个会话指针 Cookie（`nwsid`）；换浏览器也无所谓，历史在服务端。

> 已知取舍（对应「暂不考虑多用户 / 上下文满」）：上下文不做裁剪，历史一直追加。

---

## 五、暴露到公网（frp）

### 拓扑

```
功能机 Opera Mini ──► Opera 转码服务器（海外）──► frps（你的公网服务器）──► frpc ──► 本机 8000
```

`app.py` 绑 `127.0.0.1` 即可，**不需要**绑 `0.0.0.0`——frpc 和 app 在同一台机器上时，
frpc 通过回环网络转发，更安全。

### frpc 配置

示例见 **`deploy/frpc.toml.example`**。frp 0.52 及以上用 TOML：

```toml
serverAddr = "你的 frps 地址"
serverPort = 7000
auth.token = "你的 frp token"

[[proxies]]
name = "nokiaweb"
type = "tcp"
localIP = "127.0.0.1"
localPort = 8000
remotePort = 18000
```

启动后访问 `http://你的frps地址:18000/` 即可。

frp 0.51 及更早版本用 INI 格式，文件里也附了对照写法。

### 三点提醒

1. **frp 的 TCP 转发是明文的**。路人看不到你的 `api_key`（那是服务端到 DeepSeek
   的连接），但访问口令会明文过网。要加密就给 frps 配 `vhostHTTPSPort` 并挂证书，
   改用 `type = "http"` 走 HTTPS。
2. **Opera 的转码服务器在海外**，所以你的服务最好也能被海外访问到。
   如果 frps 在境内且只对国内开放，真机可能连不上——这是穿透链路的问题，与本程序无关。
3. **务必先在本地验证通再开穿透**：`python tools/selftest.py http://127.0.0.1:8000/`

### 长期运行（Linux）

用 `deploy/nokiaweb.service`：

```bash
sudo cp deploy/nokiaweb.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nokiaweb
sudo systemctl status nokiaweb
journalctl -u nokiaweb -f          # 看日志
```

### 长期运行（Windows 看门狗）

`deploy/watchdog.ps1`：每分钟检查 3585 端口，没进程在听就自动拉起服务；
服务的 stderr/stdout 追加落到 `data\service.log`（崩溃能留下 traceback，
不再随隐藏控制台消失）。日志防膨胀：watchdog 超 1MB、service 超 5MB 各滚动一份 `.old`。

安装（目标机跑一次，幂等）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\watchdog.install.ps1
```

注册出来的计划任务 `NokiaWebWatchdog`：每 1 分钟 + 系统启动时触发，
优先以 S4U 方式按当前用户运行（免存密码、不登录桌面也能起服务）；
无管理员权限时自动降级为"仅登录后有效"的普通任务（开机自启退回 Startup 快捷方式）。
`deploy/autostart.vbs` 也已改为登录时调用看门狗，让服务在登录后即刻就绪。

边界：看门狗只管"进程死了"。端口在听但服务假死，它查不出也不会杀
（http.server 处理慢请求时并发探测会造成误杀）。手工立即拉起：直接跑一遍
`watchdog.ps1` 即可。`data\watchdog.log` 记录它每次的动作（拉起/端口被占/滚动日志）。

---

## 六、安全（必读）

### 1. 暴露公网前，一定要设 `access_code`

在 `data/config.json` 里把 `access_code` 填成一段口令（建议 8 位以上），
访问者必须输对口令才能使用。

**不设口令的风险**：任何人都能打开站点。此时如果 `api_key` 还是空的，
他会看到 Key 输入页并**可以填入自己的 Key**（覆盖你的）；如果你已经填了 Key，
他就能直接拿你的额度去问问题。

> 注意：本程序**不**根据来源 IP 判断「是不是本机」，因为在 frp / 反向代理后面，
> 客户端 IP 一律显示为 frpc 的地址，那种判断只会给人虚假的安全感。
> 真正的闸门是 `access_code`，请务必设上。

### 2. `data/config.json` 含明文 Key

只存在本机，**不要**提交到版本库、不要打包进发布包（构建脚本已自动排除）。

### 3. 页面的隐私边界

用户输入的任何内容都会先经过 Opera 的转码服务器。这是 Opera Mini 的工作方式，
任何网站都无法规避。**不要在这个页面上输入敏感信息。**

---

## 七、验证与自测

```bash
# 端到端自测（不发消息，不消耗额度）
python tools/selftest.py http://127.0.0.1:8000/

# 带口令的实例
python tools/selftest.py http://127.0.0.1:8000/ --code 你的口令

# 真的发一条消息，验证接口链路
python tools/selftest.py http://127.0.0.1:8000/ --send
```

自测覆盖：首页可达、页面体积、口令闸门、Key 页、发消息往返、**会话是否保持**、
图片链接入口、不存在的图片 404、「新对话」是否清空、未知路径 404。
有失败项返回码为 1，可以直接当 CI 门禁。

```bash
# 离线单测：官方/自定义搜索分支、图片块、历史清理、URL 校验
python -m unittest tests.test_features -v

# 兼容性审计：检查页面是否用了 Opera Mini 不支持的特性
python tools/operamini_probe.py http://127.0.0.1:8000/
```

正常情况下输出 `结论：违规 0`。

---

## 八、排错

| 现象 | 原因与处理 |
|---|---|
| 打开首页一直显示 Key 输入页 | `data/config.json` 里 `api_key` 为空。也可能是环境变量没传对 |
| 发消息报 `接口返回 401` | Key 无效或过期，去 DeepSeek 控制台重新签发 |
| 发消息报「网络不可达 / 10061」 | 本机代理软件没在运行。把 `config.json` 的 `proxy` 留空即可（DeepSeek 可直连） |
| 发消息报「等待超过 25 秒」 | 问题太长或网络太慢。把 `timeout` 调到 28、把 `max_tokens` 调小 |
| 每次进来历史都没了 | 会话指针 Cookie（`nwsid`）没保住：无痕模式或清了 Cookie。历史在服务端，去 `/sessions` 里换回来即可 |
| 页面上出现 `**` `#` 之类的符号 | 说明模型没遵守纯文本约束，去 `system_prompt` 里再强调一次 |
| 真机上排版错乱 | 跑一次 `operamini_probe.py`，按提示修 CSS |
| 端口被占用 | 换端口：`python src/app.py --port 8080` |

---

## 九、目录说明

```
.
├─ README.md                  ← 本文件
├─ src\
│  ├─ app.py                  单文件服务，全部逻辑都在这里
│  ├─ templates\              auth.html / chat.html / key.html / sessions.html（{{占位符}} 替换）
│  └─ static\style.css        样式源文件，运行时内联进 HTML
├─ tools\
│  ├─ selftest.py             端到端自测（可当 CI 门禁）
│  ├─ operamini_probe.py      兼容性审计
│  └─ quick_tunnel.py         备选公网方案：Cloudflare 免账号临时隧道
├─ docs\                      设计与接口说明
├─ deploy\
│  ├─ start.bat               Windows 双击启动（GBK 编码，改存成 UTF-8 会乱码）
│  ├─ start.sh                Linux 启动
│  ├─ nokiaweb.service        systemd 单元模板
│  └─ frpc.toml.example       frp 客户端配置示例
└─ data\                      运行时生成：config.json（含 Key，别外传）、chat/*.jsonl（会话）
```

---

## 十、改造前先读这些红线

本程序能在这台老设备上跑，靠的是刻意放弃了很多现代 web 能力。**改动前请确认不越界**：

1. **禁止任何 JavaScript**。Mini 上 JS 只有约 2 秒预算且快照冻结后失效。
2. **禁止** `border-radius` / 渐变 / `box-shadow` / `transition` / `animation` /
   `line-height` / `position: fixed` / 内部滚动容器 / web 字体 / 图标字体 / 装饰性图片。
   用户附图是唯一的 `<img>`，宽度固定 220px，走 `/i/<id>` 短链接，不把原图 URL 写进页面。
3. 页面宽度按 **240px** 设计；超过屏宽 2 倍会触发缩略模式。
4. CSS 必须**内联进 HTML**；单页体积预算 **< 15KB**。
5. 模型返回的 Markdown **必须在服务端转纯文本**，代理端不渲染。
6. 交互一律走**纯表单 POST + 整页刷新（PRG）**，不用 XHR 局部更新。
7. 会话 jsonl 一律**只追加、不重写**；会话名 = 首条消息前 3 个字符，文件名 = `MD5 + 创建时间戳`。
   Cookie 只放小东西（会话指针 / 口令标记 / 搜索源），单条上限仍 **4KB**。

改完记得跑 `selftest.py` 与 `operamini_probe.py`。
