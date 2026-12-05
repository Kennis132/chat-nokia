# chat-nokia

一个**零 JavaScript** 的极简 AI 对话页，专为功能机与代理型浏览器（Nokia 220 4G +
Opera Mini 4.4.34）设计。默认人格是天童爱丽丝（RPG 口吻），靠 Cloudflare 临时隧道
或 frp 之类的内网穿透暴露到公网即可使用。

仓库：<https://github.com/Kennis132/chat-nokia>（`data/` 与 `dist/` 不入库）

- 核心只用 Python 3 标准库；**搜索结果配图**要缩图，需 `pip install Pillow`（可选，缺失只退化不出图）
- 文字补图主源用 `ddgs`（`pip install ddgs`，免费免 Key）；缺失时自动退回 og/Bing，不影响服务
- 会话存在**服务端** `data/chat/*.jsonl`，一个会话一个文件，完整上下文（含工具调用）
- 单页体积 1.4 ~ 1.9KB，图片只有用户附图和搜索结果配图，无脚本、无 web 字体

> 本文件同时是发布包的 `README.md`。

---

## 一、最低要求

| 项 | 要求 |
|---|---|
| Python | 3.10 或更高（用到 `X | None` 类型语法） |
| 依赖 | 核心无。缩图需 Pillow、图搜主源需 ddgs（均可选，缺失自动降级） |
| 系统 | Windows / Linux 均可 |
| 出网 | 需要能访问 `api.deepseek.com`（国内可直连，无需代理） |
| DeepSeek API Key | 需要自备，见 <https://platform.deepseek.com> |

---

## 二、跑起来

### Windows

- **前台调试**：双击 **`deploy\start.bat`**（会先清掉同端口的旧进程再启动，能看到实时输出）
- **后台常驻**：双击 **`start-service.bat`**（解绑当前窗口，关掉窗口也不掉；日志进 `data\service.log`）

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

启动后会打印一段状态，看到这样就对了：

```
NokiaWeb 服务已启动
  地址： http://127.0.0.1:8000/
  状态： API Key 已配置（来源：data/config.json）
  会话： 服务端 data/chat/*.jsonl（每个会话一个文件，完整上下文）
  口令： 已启用（首次访问需输入）
  联网： 开（官方服务端搜索）
  配图： 开（最多 2 张，缩到 220 px）
  识图： 默认原生多模态（页面可切到 glm-4.6v-flash 模型桥）
  补图： 通用搜索优先（来源页 og:image，pixiv 图床走 i.pixiv.re）→ 0 张才用图搜
  人设： 720 字（system_prompt 已加载）
  停止： Ctrl+C
```

> **「人设」那一行的数字就是自检点**：它等于 `data/config.json` 里 `system_prompt`
> 的字数。改完人设重启，数字跟着变才说明真的加载了；还是旧数字就是读错了文件。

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
| `history_limit` | `20` | 回放给模型的历史消息条数上限（`0` = 不限）。超出时保留首轮 `user`（话题锚）+ 最近 N 条 |
| `web_search` | `true` | 联网搜索开关。官方来源由服务端执行，tavily/exa 走客户端工具调用；改 `false` 可省钱省时 |
| `web_search_max_uses` | `2` | tavily/exa 单条回答最多触发几次搜索；官方来源由服务端控制，不使用该值 |
| `image_result_max` | `2` | 搜索结果配图最多几张；`0` 关闭 |
| `image_search` | `official` | 文字提问出图模式：`official`=通用搜索优先 + 图搜兜底、`bing`=Bing 兜底、`off`=关闭 |
| `image_search_max` | `2` | 文字提问最多补几张图 |
| `image_search_timeout` | `6` | 抓 Bing 图片结果的超时（秒，仅兜底路径） |
| `image_query_plan` | `true` | 查询理解层：主模型只把口语改写成英文检索词 + ACG 判定（失败自动退回正则清洗） |
| `image_web_first` | `true` | **通用搜索优先**：先用原词走官方搜索、取来源页 `og:image`；0 张才用 ddgs 图搜兜底。实测图搜对 ACG 只返回官网/攻略站配图 |
| `image_og_pages` | `12` | 通用搜索最多抓几个来源页；6 页常全是反爬/被墙页，10~12 页才够 |
| `image_search_budget` | `10` | 补图整体硬预算（秒），ddgs/og/safebooru 全源共用，保证不超功能机 25 秒 |
| `image_ddgs_backend` | `bing` | ddgs 图搜后端：`bing` / `duckduckgo` / `auto`。本机实测 DuckDuckGo 直连必超时（5 秒白等），`auto` 又会因任一引擎失败整单抛错，**默认必须 bing** |
| `image_ddgs_timeout` | `4` | 单个 ddgs 后端超时（秒），超了立刻降级，不拖住主流程 |
| `image_safebooru_timeout` | `2.5` | safebooru 等待上限（秒）；实测它要 20 秒才响应，只当最后的补充 |
| `image_blocked_hosts` | `[]` | 追加图源黑名单域名；内置已屏蔽壁纸农场/壁纸站/攻略站 |
| `image_search_api` | 见下 | 可选 Parallel Images API（`provider` / `api_key` / `mode` / `timeout` / `max_results`）；`provider=parallel` 且填 Key 才启用，留空自动跳过 |
| `image_og_pages` | `6` | `official` 链路最多抓几个来源页 |
| `image_og_timeout` | `8` | `official` 整段预算（检索+抓页+下图）硬上限，秒 |
| `image_og_search_timeout` | `8` | `official` 那一次官方检索请求的超时（秒） |
| `image_og_min_width` / `image_og_min_height` | `300` / `160` | 配图最小像素；小于它的多是站点图标 |
| `image_og_page_images` | `true` | 来源页没有 `og:image` 时，是否退取正文最大的 `<img>` |
| `image_og_bing_fallback` | `true` | `official` 一张都没拿到时，是否用并行跑完的 Bing 结果兜底 |
| `image_search_keywords` | 见 `src/app.py` | 触发文字配图的关键词列表 |
| `image_thumb_px` | `220` | 缩略图宽度，对齐页面 `<img width="220">` |
| `image_fetch_timeout` | `5` | 下载原图的超时（秒），失败退回 302 原图 |
| `vision_api_url` | 智谱 `paas/v4` | 识图模型 API 地址（OpenAI 兼容） |
| `vision_model` | `glm-4.6v-flash` | 识图桥模型；开 `vision_bridge` 时负责贴图转描述 |
| `vision_api_key` | `""` | 识图模型 Key；留空 = 不启用识图（发布包里必须为空，首次部署手填） |
| `vision_timeout` | `15` | 单次识图调用超时（秒） |
| `vision_max_image_px` | `448` | 送去识图前先缩到这个宽度 |
| `vision_bridge` | `false` | 贴图识图桥默认值：true = 默认走桥；false（默认）= 默认原生。页面「识图」切换条（Cookie）优先于此值 |
| `search_default` | `deepseek` | 默认搜索来源（`search_providers` 里的键）。官方不额外计费，所以默认用它 |
| `search_providers` | 见下 | 多个搜索来源（对象）：键是内部名（也用于网页上的 `?src=` 切换），值为 `type`/`label`/`base_url`/`api_key`/`model`/`timeout_s`/... 内置 `deepseek`（官方，无需搜索 Key）、`tavily`、`exa` |
| `access_code` | `""` | **访问口令。留空 = 不设闸门。暴露公网前必须填！** |
| `proxy` | `""` | 留空 = 强制直连。要代理时填 `http://127.0.0.1:7890` |
| `system_prompt` | 见 `data/config.json` | 当前是天童爱丽丝人设（720 字，RPG 口吻 + 5 条硬规则），改这里即改人格 |

### 贴图与识图（图片链接）

Opera Mini 4.4 没有文件上传，所以「贴图」是**图片链接**，不是从手机相册选图。

- 对话页的「图片链接」填 `http/https` 地址；只贴图不写字时，自动用「描述这张图片。」作为提问。
- **默认：主模型原生识图**——贴图直接构造 Anthropic `image` 块，由 `deepseek-flash`
  自己的多模态能力看图，不额外调用识图模型。
- **识图方式可在页面切换**：对话页底部有「识图：原生 模型桥」切换条（Cookie 记忆，未切换时跟随配置）；「原生」= DeepSeek 原生多模态，「模型桥」= 走下面的识图桥。
- **识图桥（可选，`vision_bridge: true` 开启）**：服务端先把图（缩到 `vision_max_image_px`）
  交给识图模型（`vision_model`，默认智谱 `glm-4.6v-flash`，免费，改
  `vision_api_url`/`vision_model`/`vision_api_key` 三个字段即可换成别家 OpenAI 兼容视觉模型）
  出一段文字描述，描述以 `[用户贴的图片内容] …` 拼进发给主模型的上下文——
  **页面上仍显示原图**；描述只存记录的 `image_desc` 字段，页面上不会重复显示。
  桥开着但识图失败（限流/超时）会自动**退回原生多模态**，不影响回答。
- 官方来源下，图片 + 提问还会触发官方**以图搜图**；tavily/exa 下只做识图。
- 页面通过 `/i/<16位ID>` 显示：服务端缩到 220px 再下发，`?full=1` 才是原图的 302。
- 链接上限 2048 字符；JPEG/PNG/GIF/WebP；原图防盗链或已失效时页面可能显示不出来。

### 文字补图链路（通用搜索引擎直接贴图）

1. **查询改写（带历史锚点）**：`image_query_plan` 开启时，主模型一次调用把口语请求改写成
   `entity`（核心实体）+ `web_query`（主检索词）+ `web_queries`（2~3 条互补词）
   + `acg` + `booru_tags`。多轮追问（「再换一张」「换一个」）会把历史里最近的用户实体
   作为锚点写进 prompt；模型若把动作词直译成 `another different image` 这类丢实体的词，
   闸门直接判废、回退到锚定词。缓存键是「锚点 + 当前句」，不同会话的同一句不会串。
2. **通用搜索优先（`image_web_first`，默认开）**：先用**原词**走官方搜索拿来源页，
   再从页面的 `og:image` / 正文图里取图。
   - 为什么用原词：模型会把专有名词翻错（实测「星塔旅人」→ `Stargazer`，正确的
     `Stella Sora` 反而搜不到），翻译损失只在图搜兜底时才可接受。
   - **pixiv 图床换镜像**：`i.pximg.net` / `i.pixiv.cat` 在本机网络分别 12 / 24 秒超时，
     统一重写到可用的 `i.pixiv.re` 并压成 540px master（原图常 3~10MB）。
     这正是此前「ACG 的来源页 og 恒 0 命中」的真正原因，不是 og 逻辑错。
   - `_page_fetch` 会解 gzip/deflate：部分站点无视 `Accept-Encoding` 直接压，
     旧实现把压缩流当 HTML，永远抽不出 og。
   - 拿到图就直接交付，**不再走图搜**；一张都没有才进入第 3 步兜底。
3. **图搜兜底**：`image_web_first` 关闭或通用搜索 0 张时，才用 ddgs
   （免费免 Key，**显式 `bing` 后端**）+ safebooru（ACG）+ 可选 Parallel；
   各源按自身相关度排名，用 **RRF** 融合。
   ddgs 首次超时/失败会**限时**用原始中文词重试一次；
   全部子调用跑在线程池里，任何一个卡住都不会拖死主流程。
4. **确定性过滤**（机械、可复现，不做模型判定）：
   黑名单站点（壁纸农场 + wallpaperaccess/hdqwalls 等壁纸站 + 攻略站，可用
   `image_blocked_hosts` 追加）→ 站点图标/二维码 → 尺寸过小（<200×140）
   → 标题命中实体的优先（`_relevance_rank`，纯字符串匹配）→ URL 去重
   → 取前 `image_search_max` 张。**水印图库不拉黑**（699pic/freepik 等）：
   通用查询的前几张常全来自这些站，拉黑会直接 0 图。
5. **预算**：`image_search_budget`（默认 10 秒）是整段补图的硬 deadline，
   通用搜索与图搜共用。`_og_wave` 凑够张数就返回，不等拖满 3 秒的慢页；
   `image_og_pages` 默认 12（实测 6 页常全是反爬/被墙页，10~12 页才够）。
   2026-12-05 实测：ACG 请求 6.5 秒出 1~2 张 pixiv 图；非 ACG 走图搜兜底 6.3 秒 2 张。
6. **可选付费图搜（Parallel Images API）**：`image_search_api.provider` 设为 `parallel`
   且填好 `api_key` 才启用；`objective` 用用户原话 + 锚定实体做消歧，`mode=fast`
   约 1 秒、$1/千次（新账号每月有免费额度）。不配置就自动跳过，不消耗额度。

旧的打分质检（`image_qc` / `image_qc_pool` / `image_qc_rounds` /
`image_qc_timeout` / `image_qc_min_score` / `qc_backend`）及其代码已于
2026-12-04 整体删除；旧配置文件里若还留着这些键，会被加载器忽略。

### 上下文与 token

整段历史每轮原样重发，长会话的输入 token 会线性膨胀（实测 18 条消息的会话
单次请求已 2.7 万 token、历史占 97.5%），首 token 延迟跟着涨。两处收敛：

1. `history_limit`（默认 20 条）：超出时保留首轮 `user`（话题锚）+ 最近 N 条，
   并保证裁完的第一条是 `user`。
2. **历史图片降级**：只保留最新一张图的 `image` 块，更早的换成文字占位
   （每张图每轮约 400~800 token；有 `image_desc` 文字描述兜底）。

每次模型调用都会在日志里留一行用量，便于核对优化效果：

```
[用量] plan   in=254  cached=0   out=65
[用量] main   in=241  cached=384 out=78
```

`in` 是**未命中缓存**的输入，`cached` 是 DeepSeek 自动上下文缓存命中的部分
（命中部分价格更低），总输入 = `in + cached`。`plan` 是配图前的查询改写调用。

### 搜索结果配图（官方以图搜图）

官方图片搜索的结果里带 `image_url`，代码会把它抓下来缩成 220px 的小 JPEG 附在回答后面：

- 最多 `image_result_max` 张（默认 2，设 0 关闭）；缩略图宽度 `image_thumb_px`。
- **必须先缩**：原图常见 800~2000px，转码器转不完会在功能机上显示成一个纯色块。
  这里用 Pillow（`src/imgproc.py`）缩到 220px / q85 / 非渐进，透明图铺白底。
- `/send` 不同步下载图片：先入库返回页面，后台单线程预热缩图；`<img>` 首次请求若还没命中缓存，
  会现缩一次（默认 5 秒超时），失败就退回 302 原图。
- 没装 Pillow 时不会报错，只是搜到的图只能直跳原图（很可能显示为色块）。启动日志「配图」一行会写明。
- 官方只在**用户消息带图**时才走图片搜索；纯文字问「搜几张猫的图」不会走这条链路。

### 文字提问出图（官方检索 → 来源页图片，Bing 兜底）

官方图片搜索驱动不了纯文字（`queries` 恒为空数组），所以走自建链路。默认两段：

**第一段（`image_search: official`，默认）**：官方搜索先跑一次纯检索 →
拿来源页 URL → 抓这些页面上的封面图。

- 官方那一次检索**只要结果不要回答**（`max_tokens=300`，不展开），实测 3 秒左右
  能拿回 5 + 15 条带 `url/title/snippet` 的结果页——比 `citations` 全得多（后者只含模型
  真正引用到的页）。
- 抓页取图三层：`og:image`（含 `twitter:image` / `image_src`）→ 正文 `<img>`（按声明宽度排序，
  取验过尺寸里**面积最大**的一张）。
  **为什么必须有第二层**：中文站点大多不写 `og:image`，实测 12 个来源页 og 命中 0 张，
  而同一批页面的正文图能出 4~8 张。
- 尺寸校验（默认 ≥300×160）：`og:image` 允许是站点图标，32×32 放到 240px 屏上就是一张糊点。
- 一批 6 个来源页**并发**抓（总耗时≈最慢那一页），整段时间被 `image_og_timeout`（8 秒）卡死。
- 直接跳过**已知抓不到/不该抓**的页面：知乎、百度百科、贴吧、京东/淘宝、微博、小红书…
  以及 `/category/`、`/tag/`、`/search` 这类列表页（列表页的封面图往往是站点横幅，实测会
  贴出**另一款游戏**的宣传图）。
- 过滤二维码/图标：`favicon` `logo` `sprite` `placeholder` `qr-*` `qrcode` `ewm` `code_wx`…
  （实测踩过：科普中国的正文图里混着 `code_wx.jpg`，比正文图还靠前）。

**第二段（兜底）**：Bing 图片搜索**与第一段同时开跑**，官方拿到图就用官方的，
没拿到直接用 Bing 已经跑完的结果——串行等两条链路会白多花 3 秒。
`image_search: bing` 则只跑 Bing（老行为），`off` 整条关掉。

其余规则不变：

- **是否配图按三层判定**（`wants_images`），本条消息**没贴图**时才补搜：
  1. **否定优先**：出现「别 / 不要 / 不用 / 停止 / 关掉 / 不想…」且后面 6 字内有
     「贴图 / 配图 / 图」，直接判**不配图**。「别贴图」不会被当成要图（曾经会）。
  2. **精确词**：内置 21 个（图片 / 照片 / 壁纸 / 头像 / 插画 / 海报 / 表情包 / 立绘 /
     原图 / 搜图 / 找图 / 贴图 / 来几张 / 配图 / 图集 / 动图 / 摄影 / 重找 / 再找 /
     重新找 / 换一张）。配置里的 `image_search_keywords` 是**追加**，不覆盖内置表。
  3. **「X图」构词**：句子里还剩「图」就算要图，但先把「地图 / 图书 / 图表 / 示意图 /
     流程图 / 思维导图 / 架构图 / 饼图…」等 19 个词整词涂掉，避免「地图怎么画」被误判。
- 结果与官方图搜走同一条渲染路径：存短 ID、`record["images"]`、`<img src="/i/<id>" width="220">`。
  `official` 链路挑图时**已经下载过原图字节**，就地缩好落盘，首屏直接命中，不再排缩图队列。
- 最多 `image_search_max` 张（默认 2）。
- 两条链路都失败 → 静默当没搜到，**只是没图，不影响文字回答**。
- **先搜后答**：命中判定时先在调用模型前搜好，把张数写进本轮 system，
  回答里才会说「图在下面」——否则模型会老实回答「不能发图」，页面却在下面硬贴两张。
- **图片链接带签名**：`/i/<id>?t=...`。Opera 转码服务器抓 `<img>` 时不带 Cookie，
  只靠 Cookie 鉴权的话真机上永远是破图。
- **查询会先清洗**：「来几张柴犬的图片」只把「柴犬」交给搜索，动作词（重找、换一个地方搜、
  贴在回复里）一并去掉；清洗后**没有有效实体**就回退到历史里最近一条含实体的用户消息；
  仍找不到则**这轮不配图**——宁可没图，也不贴无关图。

> **实测（2026-11-29，逐张下载肉眼核验）**
>
> | 问句 | 老方案（Bing 直搜） | 现方案（官方来源页） |
> |---|---|---|
> | 星塔旅人 C108 官方宣传图 | 新闻图 ✅ | 官方 CG，带角标 ✅ |
> | 柴犬 | 真狗图 ✅ | 真狗图 ✅ |
> | 魔王泳装图 | 印度教游行 ❌ | pixiv 上的魔王泳装同人图 ✅ |
> | 星塔旅人 魔王 泳装 立绘 | 一盘肥牛卷 ❌ | 游戏站活动图 + B 站立绘 ✅ |
>
> 代价是延迟：命中时整条 `/send` 约 **7~10 秒**（原来 3~5 秒）。
> 仍然**不保证每次都准**：来源页质量随搜索结果波动，同一条问句两次可能给出不同的图。

### 配图开关（页面上一键关）

对话页底部有一行 `图：开 关`，和「搜：官方 关」并列：

- 点 `关` → 写 Cookie `nwimg=off` → 302 回首页；点 `开` → 写 `nwimg=on`。
- **关掉后**：不补搜 Bing 图，官方回答里的 `image_url` 也一并不收——回答里不会再冒出图片。
- **你贴图让它识别仍然照常**（那是识图，不是配图），只是回答里不带图。
- 没写 Cookie 时跟随配置：`image_search` 不是 `off`（默认 `official`）即默认开，改 `off` 即默认关。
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

## 五、暴露到公网（Cloudflare 隧道 / frp）

### 拓扑

```
# 方案 A：Cloudflare 临时隧道（本机开 cloudflared，不用自有域名）
功能机 Opera Mini ──► Opera 转码服务器 ──► xxx.trycloudflare.com ──► cloudflared ──► 本机 8000

# 方案 B：frp（需要一台公网服务器 + 域名）
功能机 Opera Mini ──► Opera 转码服务器（海外）──► frps（你的公网服务器）──► frpc ──► 本机 8000
```

`app.py` 绑 `127.0.0.1` 即可，**不需要**绑 `0.0.0.0`——cloudflared / frpc 和 app 在同一台机器上时，
它们都通过回环网络转发，更安全。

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

### Cloudflare 临时隧道（最省事，先用这个）

双击 **`tunnel.bat`**，或：

```bash
python tools/quick_tunnel.py --detach     # 后台常驻，拿到域名即返回
python tools/quick_tunnel.py --stop       # 停掉
python tools/quick_tunnel.py --port 8000  # 前台跑（Ctrl+C 停，窗口一关就断）
```

不需要账号、不需要域名，几十秒后拿到 `https://xxx-yyy-zzz.trycloudflare.com`，
脚本会写进 `data/tunnel_url.txt` 并复制到剪贴板。

- **`--detach` 用 WMI 创建进程**（父进程变成 `WmiPrvSE.exe`），关掉窗口、命令结束都带不走它。
  **不要只用 `DETACHED_PROCESS`**：实测在这台机器上，那样起的进程会随着发起命令结束
  一起消失——隧道开着几十秒就没了，日志里只留一行「隧道已停止」。
- `--detach` **会先确认公网真的通了才报成功**：等域名 → 探 metrics 端口 → 直连边缘 IP 取一次
  `HTTP/1.1 200`。起不来就换个新隧道重试（最多 3 次）——免费隧道起不来多半是
  DNS SRV 解析抖了一下，重开就好（实测第一次死、第二次 3 秒通）。
- **metrics 端口固定 20301**（本项目专属，可用 `--metrics-port` 改）。它是认「上次留下的
  cloudflared 孤儿」的唯一可靠凭据——pidfile 会丢，端口不会。历史端口 20299 已让给
  news-nokia，**默认只在日志里提示、不杀它**（要连它一起清就加 `--reap-legacy`）。
- 前置：本地服务已经在跑，否则隧道能开但访问是 502。
- **免费隧道没有在线时长保证**：实测约 22 分钟静默失联，日志里没有 error，
  只有一行「隧道已停止」。手机突然打不开时，先看 `cloudflared.exe` 还在不在。
- **地址每次重开都变**（free 版不给固定域名），手机书签要跟着改。
- 本机 DNS 对新子域有负缓存：`curl` 可能直接返回 `000`，但边缘其实是通的。
  要判定就用 `--detach` 那种「直连边缘 IP」的验法，别信本机 `curl`。

### 长期运行（Linux）

用 `deploy/nokiaweb.service`：

```bash
sudo cp deploy/nokiaweb.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nokiaweb
sudo systemctl status nokiaweb
journalctl -u nokiaweb -f          # 看日志
```

### 长期运行（Windows，推荐）

双击 **`start-service.bat`**，或者命令行：

```bash
python tools/run_service.py --host 127.0.0.1 --port 8000 --detach   # 后台常驻，立刻返回
python tools/run_service.py --stop                                  # 停掉常驻进程
tail -f data/service.log                                           # 看日志（Git Bash）
```

`--detach` 用 `DETACHED_PROCESS` 拉起子进程（纯标准库，不需要管理员、不写计划任务）。
子进程没有控制台，**父进程退出也不会带走它**；输出靠进程内 `dup2` 落到
`data/service.log`——因为脱离控制台的进程拿不到 shell 的 `>>` 重定向。

- PID 记在 `data/service.pid`，日志开头也会打一行 PID。
- 端口已被占用时**拒绝启动**（退出码 3），不会静默双开抢同一份 `data/`。
  探活用的是普通 socket：Windows 上 `ThreadingHTTPServer` 带 `SO_REUSEADDR`，
  它的语义是「抢占」，两个进程能绑同一端口。
- 开机自启：把 `start-service.bat` 的快捷方式丢进 `shell:startup` 即可。

**看门狗（服务静默掉线自动恢复）**

2026-12-04 服务两次无声消失：日志最后一条还是正常的 200，没有 traceback，
WMI 常驻也挡不住（只能防「随命令被带走」，防不了被系统/安全软件回收）。

```bash
python tools/watchdog.py --detach      # 常驻，每 60 秒 HTTP 探活一次
python tools/watchdog.py --once        # 只查一次，不通就拉起，适合手工排查
python tools/watchdog.py --stop        # 停看门狗
tail -f data/watchdog.log
```

- 判据是 **HTTP 探活**（2xx/3xx），不是进程是否存在——进程活着但端口不响应
  同样是故障，这正是「手机一直加载」的形态。
- 连失两次才重启，重启前再确认一次，避免抖动导致双开。
- **注意**：看门狗开着时，`run_service.py --stop` 停掉的服务约 2 分钟后会被拉回来；
  要彻底停，先 `watchdog.py --stop`。

> **`deploy/watchdog.ps1` 是原作者遗留脚本，别直接装**。里面的路径
> （`C:\Users\user\.openclaw\...`、Python 313-32）和端口（3585）都是他机器的，
> 拿到本机跑会指向不存在的目录。要用就先改 `$base` / `$py` / `$port` 三个变量，
> 并注意它会以 `--host 0.0.0.0` 启动（对外监听，与本文档默认的 `127.0.0.1` 不同）。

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
| 打开首页一直显示 Key 输入页 | `data/config.json` 里 `api_key` 为空。也可能是环境变量没传对 |
| 发消息报 `接口返回 401` | Key 无效或过期，去 DeepSeek 控制台重新签发 |
| 发消息报「网络不可达 / 10061」 | 本机代理软件没在运行。把 `config.json` 的 `proxy` 留空即可（DeepSeek 可直连） |
| 发消息报「等待超过 25 秒」 | 问题太长或网络太慢。把 `timeout` 调到 28、把 `max_tokens` 调小 |
| 每次进来历史都没了 | 会话指针 Cookie（`nwsid`）没保住：无痕模式或清了 Cookie。历史在服务端，去 `/sessions` 里换回来即可 |
| 页面上出现 `**` `#` 之类的符号 | 说明模型没遵守纯文本约束，去 `system_prompt` 里再强调一次 |
| 真机上排版错乱 | 跑一次 `operamini_probe.py`，按提示修 CSS |
| 端口被占用 | 换端口：`python src/app.py --port 8080` |
| 关掉窗口后服务就没了 | 那是前台启动。改用 `start-service.bat`，或 `run_service.py --detach` |
| 提示「已在监听，先停掉它再启动」 | 已有实例在跑。`python tools/run_service.py --stop`，或按 `data\service.pid` 结束 |
| 常驻模式下看不到输出 | 输出全在 `data\service.log`，不再进终端 |

---

## 九、目录说明

```
.
├─ README.md                  ← 本文件
├─ start.bat                  一键前台启动（先清同端口旧进程，再起服务）
├─ start-service.bat          一键后台常驻启动（关掉窗口也不掉）
├─ tunnel.bat                 Cloudflare Quick Tunnel 公网隧道（免账号免域名）
├─ src\
│  ├─ app.py                  单文件服务，全部逻辑都在这里
│  ├─ imgproc.py              Pillow 缩图（可选依赖，缺失自动降级）
│  ├─ templates\              auth.html / chat.html / key.html / sessions.html（{{占位符}} 替换）
│  └─ static\style.css        样式源文件，运行时内联进 HTML
├─ tools\
│  ├─ run_service.py          后台常驻运行 / 停止（脱离窗口）
│  ├─ selftest.py             端到端自测（可当 CI 门禁）
│  ├─ operamini_probe.py      兼容性审计
│  ├─ quick_tunnel.py         备选公网方案：Cloudflare 免账号临时隧道
│  ├─ build_package.py        打发布包（自动排除 data/、扫凭据）
│  └─ session_cleanup.py      清理会话文件
├─ tests\test_features.py     离线单测（不联网、不花钱）
├─ docs\                      设计与变更记录
├─ deploy\
│  ├─ start.bat               Windows 前台调试启动（GBK 编码，改存成 UTF-8 会乱码）
│  ├─ start.sh                Linux 启动
│  ├─ nokiaweb.service        systemd 单元模板
│  ├─ frpc.toml.example       frp 客户端配置示例
│  └─ watchdog.ps1            原作者遗留看门狗（路径/端口写死，用前必改）
└─ data\                      运行时生成：config.json（含 Key，别外传）、chat/*.jsonl（会话）、
                              images\（配图缓存）、service.log、service.pid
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
   Cookie 只放小东西（会话指针 / 口令标记 / 搜索源 / 配图开关），单条上限仍 **4KB**。

改完记得跑 `selftest.py` 与 `operamini_probe.py`。
