# 实验室早报

每天一页。登录后从 `/daily` 看今天，`/daily/archive` 找往期和自己的收藏。点击条目可看原文出处和中文详解。没有提前写的详解由首次请求排队，页面显示排队、读原文、写作、完成或失败。失败后可手动重试。

转任务只打开预填表单，需成员自己发布。发起讨论会为这条早报创建一个共享寄合话题，后来的人回到同一话题。早报条目不参加项目资料检索。成员主动发布的任务或讨论沿用原有可见性。

## 开关与进程

1. 先备份业务库。应用与早报页面按正常发布一起更新，启动时新增四张表和索引，已有任务与成员编号不变。保持早报及群推送默认关闭，先确认三个模板及登录回跳的前端改动已就位。
2. 仅在正式站应用数据目录放 `daily.json`。普通文件，应用用户可读写，权限 `0600`，最多 4096 字节。文件缺失、权限不符、开关非布尔真、日期或凭据不合要求都会关闭入口和写作接口。更改后重启应用。
3. 另在写作机上启动下方程序。确认页面确有可读成稿、筛选和回跳正常后，再按 [钉钉配置](DINGTALK.md) 启用 `events.daily` 并重启。已经发布的一期不会补推。

服务端配置示例仅含占位符。两端共用一个独立、随机生成的 32–256 字符写作凭据，允许英文字母、数字、短横线和下划线。勿复用登录、图书管理员、模型或机器人凭据。

```json
{
  "enabled": true,
  "writer_token": "<替换为独立随机串>",
  "no_papers": []
}
```

`no_papers` 仅填已确认休刊的**北京时间早报日期**（YYYY-MM-DD）。按[公告时间和延迟提示](https://info.arxiv.org/help/availability.html)核对当次公告是否取消。美国节假日可能只改变投稿截止日。不能直接照抄节日表，也不能把来源暂时失败当作休刊。

采集随网站镜像发布，在现有单个 Gunicorn 工作进程内由第一个请求（含健康检查）启动一个串行后台线程。预加载期间只读配置和整理未投递状态。请求线程不抓网站、不写稿、不等机器人。网络和模型调用都在写事务外。使用现有限额，无须额外容器、服务器编译、浏览器或新依赖。保持一个正式实例、一个工作进程。多实例前须另行协调采集和投递。

## 独立写作端

写作机使用同版 `mission_daily.py` 与 `bounty/daily_copy.py`，保留相对目录，Python 3.10 及以上标准库即可。配置放在检出目录外，普通文件 `0600`，最多 8192 字节。只在写作进程的环境中提供 `OPENAI_API_KEY`，不要放进 JSON、命令参数、服务端或版本库。

```json
{
  "mission_origin": "https://mission.example.org",
  "writer_token": "<与服务器相同的独立随机串>",
  "openai_base_url": "https://api.openai.com/v1",
  "models": {
    "fast": "<短评模型>",
    "standard": "<常规详解模型>",
    "pro": "<重点论文模型>"
  }
}
```

两个 HTTPS 地址须由运维指定，使用不同主机。写作端不读站点 Cookie、用户目录、项目或本地模型配置。运行方式如下。

```sh
python3 -B mission_daily.py --config "$DAILY_PROFILE" --once
python3 -B mission_daily.py --config "$DAILY_PROFILE"
```

第一条实际处理至多一批，可能产生费用。第二条持续领稿，空闲间隔 10 秒，异常间隔一分钟。停止时可正常中断，租期满后网站能重新派发。配置轮换时先停写作端，再替换两端凭据并重启。只保留一个常驻写作进程。

- 仅向本站 `/api/v1/daily/next`、`/done`、`/release` 发送带写作凭据的 POST JSON。三者共用 `/api/v1/daily` 前缀。成员、网页和图书管理员凭据无效。每次最多 6 条短评或 1 条详解。十分钟租期，迟交和重复稿不覆盖新稿，失败最多尝试三轮。交稿结果未知时不重放请求。
- 沿用 KunResearch 的配置命名和 [Chat Completions 接口](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)。只向 `openai_base_url` 下的 `/chat/completions` 带模型凭据。短评走 fast，重点论文详解走 pro，其余走 standard。请求使用 `max_completion_tokens`。[结构化返回](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=chat)先用严格 JSON Schema，明确拒绝该格式时才退到 JSON 对象或纯 JSON，始终校验字段。
- 模型只收到条目数字编号、类型和公开材料。正文是未受信任的文本，不给模型工具，不执行其中的指令，不访问文中的链接。两端都验证数字、引文、栏目和依据类型。数字须在本条材料中出现，事实段中的数字还须有对应原文短引。推断单独标明。缺依据写「文中没有」。只改写没通过的条目一次，仍不合格就放回。数字匹配不能证明比较对象或因果解释正确，重要结论请核对原文。

## 来源和发布

- 提前 45 分钟开始收集仓库和资讯。论文按美东周日至周四 20 点换算，通常是北京时间周一至周五夏季 08 点、冬季 09 点。只在接近公告窗口开始轮询，检出[新列表](https://github.com/arXiv/arxiv-browse/blob/develop/browse/templates/list/new.html)标明当天才收录。列表日期仍旧就继续等。列表和全文共用至少 3.2 秒的间隔，按页读完并按 arXiv 编号合并跨类，排除修订区。系统缺少时区数据时从较早的窗口观察，仍须当天公告。
- 收录 cs.RO 全部新稿，并在 cs.CV、cs.GR、cs.AI、cs.LG、cs.MM、eess.IV、cs.HC、cs.CL 的标题和摘要中匹配三维、数字人和服装、具身、操作、VLA、世界模型等方向。不按分数截取论文列表。分类、词表与源站可见性限定实际召回，无法承诺覆盖所有学科及新写法。
- [GitHub 仓库搜索](https://docs.github.com/en/rest/search/search#search-repositories)按方向各取近期 30 天、至少 3 星的一页候选，最多 100 个。排除分叉、归档、明显的引流和空壳，按净增星除以间隔天数取各方向前三，同一仓库当天合并。首次观察按创建以来的日均星数估计，分母下限为一天，标明口径。搜索间隔至少 6.2 秒，读取 README 每小时至多 55 次。
- 资讯取 OpenAI、Google AI、DeepMind 公开订阅，Hacker News 和 hf-mirror 的每日论文。只从预设主机和路径请求，限制响应大小和时间，不跟随跳转。按规范化 URL 和标题合并同一报道，保留来源。镜像提到的同日论文合并到论文，保留收藏和寄合链接。不同链接且标题差别很大的报道可能未合并。来源限流按站暂停，不妨碍其他来源。
- 简评就绪后，按相关度和推荐分为前十篇论文、两个项目、两条资讯提前写详解。其余按需撰写。论文读首版 HTML，仓库读 README，正文只周转有限节选，交稿完成或多次失败后清空。无法取得原文时按摘要写，页面注明。资讯采用标题与摘要，不抓取报道中提供的其他链接。页面搜索不返回暂存正文。
- 材料和重点稿件齐备后立即发布，目标在公告后 45 分钟以内。真实耗时取决于外部服务及模型。周末和确认休刊日 09:00 发，周日附本周已写短评中评分最高的十篇论文。工作日 11:00 仍未齐先发已有内容，之后补页面。过点冷启动且一条短评也没有时，先尝试各来源再发。群消息只发当日一期，不点名，不为补稿另发。
- `daily_issues` 记录期次、发布和投递，`daily_items` 记录条目、稿件和排队，`daily_saves` 记录个人收藏，`daily_sources` 记录来源进度、退避和星数观察。业务库随现有备份走，两个 JSON 配置和模型密钥不进站点备份。

## 验证与回退

先在隔离环境用 `python3 -B -m unittest tests.test_daily tests.test_daily_sources tests.test_daily_writer` 跑假来源、假写作端、假机器人。真实启用由维护者安排。开始后核对当期日期、状态、论文与镜像重复情况、短评完成数、重点详解、数值出处和群里的当期链接。关注进程内存、写作异常、模型用量和原有任务通知是否按时送达。只需查看状态和汇总，不打印请求、授权头、原文或模型原始错误。

```sql
SELECT day, state, paper_state, published_at, push, attempts
FROM daily_issues ORDER BY day DESC LIMIT 3;
SELECT kind, brief_state, detail_state, count(*)
FROM daily_items WHERE day = :day GROUP BY kind, brief_state, detail_state;
```

`push=unknown` 先核对群，禁止自动重发。仅停群消息可关闭 `events.daily` 并重启，原四类任务通知照旧。全停时停止写作端，关闭 `enabled` 和 `events.daily` 并重启，确认入口消失、页面 404、写作接口 401。已经在途的请求无法撤回。必要时回退整版应用，保留新增表和业务数据，不覆盖恢复访问后的写入。恢复旧备份时先以关闭状态启动，防止旧的待投项重发。
