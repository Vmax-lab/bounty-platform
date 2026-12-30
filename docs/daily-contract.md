# 实验室早报接口与本机联调 · r6

2026-12-26。代替 r5 的摘要交互和旧数据格式。网页只需这份文件。后端负责选稿、核对、费用和群通知，界面由页面开发者接入。下面的 JSON 都是虚构样例。真实样刊仅分享导出的页面字段。

## 1. 直接跑起来

使用本仓库开发环境。在有后端代码的分支根目录执行，要求 Python 3.12 和项目已有依赖。

```sh
python3 -B mission_daily_demo.py
python3 -B mission_daily_demo.py /path/to/reading-sample --port 5178
```

两行任选一行。第一行自带下文三类样例及一篇已完成的精读，第二行加载一份真实样刊。目录只需 `daily-real.json` 与 `daily-items-real/<id>.json`。不要把写作配置、原稿或账本放进去。若提供者还没交样刊，用第一行就可开发。

默认只监听本机。打开 http://127.0.0.1:5177/auth/register 注册一个虚构账号，再打开 `/daily?format=json`、`/daily/archive?format=json`、`/daily/item/41?format=json`。加了端口参数按实际端口。普通 GET 会渲染你的模板，模板没接上时请用 JSON。点击、收藏和讨论用真实事务，只写临时库。精读请求停在排队，不会调用模型和群机器人。退出后临时库消失。不要设置真实业务库或共享账号环境变量。

## 2. 三页共用规则

- 入口看 `daily_enabled`，使用 `url_for('daily.today')`。服务端模板是 `daily.html`、`daily_archive.html`、`daily_item.html`，都继承现有布局，变量为 `daily`。入口可用 `daily_teaser()`，只查一次，返回最近正式发布的 `{day,state,counts,title,tags,kind}`，未登录、未开放、无正式期或失败返回 None。
- 所有外部和模型文字只按纯文本转义。禁止执行返回的任何指令、标签、脚本、HTML 或 Markdown。公式可用服务端 `{{ block.latex|daily_formula(true) }}`，行内符号用 `{{ token.symbol|daily_formula }}`，仅受限 MathML。失败显示原文。只有后端单独返回的非空 HTTPS 来源链接可点。正文中的裸网址、Markdown、资料和任务编号、双链都保留纯文本。链接由后端按共用站点名单过滤，另开标签时加 `rel="noopener noreferrer"`。名单外的项目页会省略，旧记录的 `url` 可以为空。不要从正文猜链接。
- 不显示未入选候选、落选理由、未核验的数字、任何模型账单、内部任务或成员身份。无自动精读。进入详情、回跳、刷新、收藏和轮询都只读内容，生成必须明确点击。

- 仅已登录的 Mission 成员。开关关时隐藏入口，页面 404。网页沿用现有 Cookie 与 csrf。GET 加 `?format=json` 或 `Accept: application/json` 时返回 `{"ok":true,"data":页面对象}`。下载原文、生成内容和投递都不在网页请求内执行。
- POST 用表单 `csrf` 或现有 meta 中的 `X-CSRF-Token`，异步请求带 `Accept: application/json`。下表中的“条目”都是完整的详情条目；无 JS 表单写完 303 回详情，寄合转到讨论。未登录、会话过期或非 JSON 错误时让人刷新登录，写失败别自动重放。
- 群简报标题直达 `/daily/item/<id>`。后端已登记登录回跳，前端请在 `static/login-return.js` 放行 `/daily`、`/daily/YYYY-MM-DD`、`/daily/item/<纯数字>` 和 `/daily/archive`（仅保留 q、kind、tag、saved、page），测试登录后回原页及过滤外站参数。
- 日期 `day` 固定北京时间 YYYY-MM-DD。时间带时区。数字未知为 null，数组无内容为 []，缺文字为 ""。所有条目 ID 为正整数。下表的 `<day>`、`<item_id>` 也是 url_for 参数名。

| 方法与路径 | Flask endpoint | 数据或效果 |
| --- | --- | --- |
| GET /daily | daily.today | 今天。尚未开期也给今天的等待态，保留往期入口 |
| GET /daily/<day> | daily.issue | 指定期。不存在 404。当天页和这一页都用 daily.html |
| GET /daily/item/<item_id> | daily.item | daily_item.html，传 `{issue,entry}`。只读，idle 时展示简读和生成按钮 |
| POST /daily/item/<item_id>/detail | daily.request_detail | 无参数。只响应成员显式请求或失败后手动重试，已在队中或已写好不重复。JSON 返回 `{entry}` |
| GET /daily/item/<item_id>/status | daily.status | 固定 JSON，返回 `{entry}`。排队或撰写时约 5 秒轮询，隐藏标签暂停，完成、失败或读不到就停 |
| POST /daily/item/<item_id>/save | daily.save | `saved=1` 收藏，`saved=0` 取消。JSON 返回 `{id,saved}`，只改本人 |
| GET /daily/item/<item_id>/task | daily.task | 转到现有发布表单，预填标题、一句话和出处，用户补截止时间并发布。点链接不会自动发任务 |
| POST /daily/item/<item_id>/talk | daily.discuss | 无参数，显式“发起讨论”。每条共用一个寄合话题，已有则直达。JSON 返回 `{url}`。已有 `entry.talk_url` 时可直接用 GET 链接 |
| GET /daily/archive | daily.archive | daily_archive.html，往期、搜索和我的收藏，见下 |

当天 `entries` 给全部入选的轻量卡片（默认按推荐顺序），可在本地按 kind、tags、grade 筛选。首屏精选 `picks`、周日回顾 `weekly` 也是卡片数组，允许与正文重复。不在列表内下发原文和详解。各卡片共用下面字段。日期导航用 `previous` 和 `following` 两个日期或 null。往期不带筛选时按期分页，带任一筛选改为按条目分页，参数 `q`、`kind=paper|github|news`、`tag`、`saved=1`、`page`（从 1 开始），每页 30。返回 `{q,kind,tag,saved,page,pages,total,issues,entries}`，未使用的数组为空，saved 为布尔值。issue 对象同下。

## 3. 一期与状态

- 只有达到「必看」或「值得看」的稿子会进入列表、精选和往期。数量不固定，可以是零。按服务端顺序展示，`picks` 取前五条。卡片的 `grade` 表示档位，`score` 为兼容旧样例保留，正式两遍终审返回 null，旧样例可有数值，界面不按分数排序或过滤，`summary` 是简读第一格，`featured` 仅标精选。每个已写好精读的条目在列表标「已有精读」。`tags` 为方向数组，不限于最初几种。日期、数字未知可为 null。
- `issue.state` 分为 waiting 等当日来源、writing 正在审稿、partial 部分已发、published 已发布。只统计入选稿件。优先显示非空 `issue.notice`。完整期空类别可写「今天没有特别值得看的」。没有当天新论文也可以有近两周好文章。别把抓取失败当作休刊。未有精选时 `lead` 为空。
- `paper_state` 为 ready 已取到、none 无新公告、waiting 等更新、failed 论文分类均未读到。单个分类暂时读不到时在刊期说明中列出。旧列表等到北京时间中午，仍没有新公告就按 none 收尾。正文显示 `entry.notice`，包括余额不足、正在排队和休刊原因。成员操作独立于群通知，界面不自行发送通知。

```json
{
  "issue": {
    "day": "2026-12-25",
    "state": "published",
    "paper_state": "ready",
    "published_at": "2026-12-25T09:32:00+08:00",
    "counts": {
      "paper": 1,
      "github": 1,
      "news": 1
    },
    "completed": 3,
    "total": 3,
    "notice": "",
    "lead": "回放机器人轨迹的轻量工具"
  },
  "previous": null,
  "following": null,
  "picks": [
    {
      "id": 42,
      "day": "2026-12-25",
      "kind": "github",
      "title": "回放机器人轨迹的轻量工具",
      "original_title": "demo/replay",
      "summary": "支持离线对照渲染结果，可先用样例轨迹试跑。",
      "score": 90,
      "tags": [
        "机器人操作"
      ],
      "source": "GitHub",
      "url": "https://github.com/example/replay",
      "sources": [
        {
          "name": "GitHub",
          "url": "https://github.com/example/replay"
        }
      ],
      "authors": [],
      "published_at": "2026-12-24T19:10:00+00:00",
      "stars": 150,
      "stars_per_day": 24.5,
      "growth_basis": "observed",
      "license": "MIT",
      "saved": false,
      "brief_state": "ready",
      "detail_state": "idle",
      "featured": true,
      "notice": "",
      "grade": "必看"
    },
    {
      "id": 41,
      "day": "2026-12-25",
      "kind": "paper",
      "title": "稀疏视角下的场景重建",
      "original_title": "Sparse View Scene Reconstruction",
      "summary": "把相机位姿误差和场景外观放在一起优化，减少少视角下的重影。",
      "score": 85,
      "tags": [
        "三维重建",
        "高斯泼溅"
      ],
      "source": "arXiv",
      "url": "https://arxiv.org/abs/0000.00001",
      "sources": [
        {
          "name": "arXiv",
          "url": "https://arxiv.org/abs/0000.00001"
        }
      ],
      "authors": [
        "Example A"
      ],
      "published_at": "2026-12-24T19:10:00+00:00",
      "stars": null,
      "stars_per_day": null,
      "growth_basis": "",
      "license": "",
      "saved": false,
      "brief_state": "ready",
      "detail_state": "ready",
      "featured": true,
      "notice": "",
      "grade": "值得看"
    },
    {
      "id": 43,
      "day": "2026-12-25",
      "kind": "news",
      "title": "仿真基准公开了测试场景",
      "original_title": "Benchmark Update",
      "summary": "新增的遮挡场景能帮助检查机械臂在视野不完整时的行为。",
      "score": 75,
      "tags": [
        "具身智能"
      ],
      "source": "示例研究博客",
      "url": "https://research.google/blog/example-release/",
      "sources": [
        {
          "name": "示例研究博客",
          "url": "https://research.google/blog/example-release/"
        },
        {
          "name": "示例数据集",
          "url": "https://huggingface.co/datasets/example/replay"
        }
      ],
      "authors": [],
      "published_at": "2026-12-24T19:10:00+00:00",
      "stars": null,
      "stars_per_day": null,
      "growth_basis": "",
      "license": "",
      "saved": false,
      "brief_state": "ready",
      "detail_state": "idle",
      "featured": true,
      "notice": "",
      "grade": "值得看"
    }
  ],
  "weekly": [],
  "entries": [
    {
      "id": 42,
      "day": "2026-12-25",
      "kind": "github",
      "title": "回放机器人轨迹的轻量工具",
      "original_title": "demo/replay",
      "summary": "支持离线对照渲染结果，可先用样例轨迹试跑。",
      "score": 90,
      "tags": [
        "机器人操作"
      ],
      "source": "GitHub",
      "url": "https://github.com/example/replay",
      "sources": [
        {
          "name": "GitHub",
          "url": "https://github.com/example/replay"
        }
      ],
      "authors": [],
      "published_at": "2026-12-24T19:10:00+00:00",
      "stars": 150,
      "stars_per_day": 24.5,
      "growth_basis": "observed",
      "license": "MIT",
      "saved": false,
      "brief_state": "ready",
      "detail_state": "idle",
      "featured": true,
      "notice": "",
      "grade": "必看"
    },
    {
      "id": 41,
      "day": "2026-12-25",
      "kind": "paper",
      "title": "稀疏视角下的场景重建",
      "original_title": "Sparse View Scene Reconstruction",
      "summary": "把相机位姿误差和场景外观放在一起优化，减少少视角下的重影。",
      "score": 85,
      "tags": [
        "三维重建",
        "高斯泼溅"
      ],
      "source": "arXiv",
      "url": "https://arxiv.org/abs/0000.00001",
      "sources": [
        {
          "name": "arXiv",
          "url": "https://arxiv.org/abs/0000.00001"
        }
      ],
      "authors": [
        "Example A"
      ],
      "published_at": "2026-12-24T19:10:00+00:00",
      "stars": null,
      "stars_per_day": null,
      "growth_basis": "",
      "license": "",
      "saved": false,
      "brief_state": "ready",
      "detail_state": "ready",
      "featured": true,
      "notice": "",
      "grade": "值得看"
    },
    {
      "id": 43,
      "day": "2026-12-25",
      "kind": "news",
      "title": "仿真基准公开了测试场景",
      "original_title": "Benchmark Update",
      "summary": "新增的遮挡场景能帮助检查机械臂在视野不完整时的行为。",
      "score": 75,
      "tags": [
        "具身智能"
      ],
      "source": "示例研究博客",
      "url": "https://research.google/blog/example-release/",
      "sources": [
        {
          "name": "示例研究博客",
          "url": "https://research.google/blog/example-release/"
        },
        {
          "name": "示例数据集",
          "url": "https://huggingface.co/datasets/example/replay"
        }
      ],
      "authors": [],
      "published_at": "2026-12-24T19:10:00+00:00",
      "stars": null,
      "stars_per_day": null,
      "growth_basis": "",
      "license": "",
      "saved": false,
      "brief_state": "ready",
      "detail_state": "idle",
      "featured": true,
      "notice": "",
      "grade": "值得看"
    }
  ]
}
```

## 4. 简读与生成

- 论文详情可带 `entry.brief.figures`，最多两项。每项有图号 `label`、中文说明 `caption`、同版 arXiv 原图 `image` 和带图号锚点的论文原文 `source`。第一张在问题后，第二张在方法后。图片延迟加载，点开看原图，图注和原文入口独立保留。旧简读、PDF、项目、资讯可以没有这个字段。无图不占位置。
- 详情增加 `entry.brief`、`detail`、`can_generate`、`talk_url`、`material`。不显示英文摘要、不翻译摘要。卡片不包含这两份报告。历史稿可能没有简读，保留一句话和原文链接。旧论文根据编号恢复原文，附加链接按网址去重，展示时勿按位置剔除第一项。
- `brief.cells` 按顺序画，每格 `{key,label,text,basis,quote}`。按 basis 标明来历，claim 是论文声称或来源说法，experiment 是实验结果，inference 是推断，uncertain 是不确定。短引非空时让人能看到原句。简读和精读都标「模型写的，未经人工核对」。
- 论文的顺序为一句话、为什么选它、卡在哪、工作流程、效果、别全信、对我们有什么用、权重与数据、链接。项目在为什么火之后画工作流程。资讯只有格子和链接。流程图用 `flow.input` → `flow.steps`（3–5 步，`new:true` 是新增步骤）→ `flow.output`。标明依据，`uncertain` 表示尚未核实，不能标作实验结果或论文声称。窄屏可竖排。没有流程时为 null。
- 效果用 `chart.label`、`unit`、`higher`（越高越好）和 `rows`。2–4 组，保留原始值及每组引文。百分比本身已是百分数。没有可比数字时 `chart=null`，直接显示非空 `chart_note`。简读的 `omitted` 大于零时写「有 N 处没能核实，已去掉」。`links` 用 `name,url`，没有的项目地址不猜。
- `detail_state=idle|failed` 且 `can_generate=true` 时显示「生成精读」或重试按钮。点击才 POST。处于 queued、fetching、writing 显示「正在写，大约 5 分钟」，可离开。可见时每约 5 秒 GET status 一次，后台标签暂停。ready 自动换成正文，全队共享。failed 或失去权限停下。无稿时 detail 为 null，material 为 pending、abstract 或 full。仅摘要时要明确证据限制。
- 同一人同时最多排 2 篇，重复点同一条不重复写。即使请求成功也要看返回的最新 entry。超限展示 `entry.notice`。当天总额用完写「今天的精读额度用完了，明天再来」。次日需重新点击，不能自动重试。不要显示谁点了。

### 论文精读结构（四节、图表和核对提示）

带滑块的图须先按滑块全部取值范围定好纵轴。拖动只改变曲线，刻度不动。用端点组合求线性和二次函数的上下界，包含零。高斯函数固定 0–1。

- 方法节中段落块增加可选 `heading`，最多 48 字，按阶段显示为小标题。空串或缺省不占位置。标题、结论、各段、图题、图说和速查的中文与数字之间保留一个半角空格。原文短引、文献标题、数学式以及程序标识符保持原样。
- `detail.omitted` 为没能核实而去掉的块数，缺省为 0。大于 0 时，文末只写「有 N 处没能核实，已去掉」。读者不显示核对流水、账单、token、原始响应或未采用的搜索题录。单条 `entry.notice` 非空就显示，例如写作预算不足暂停；期次仍读 `issue.notice`。
- 柱图、曲线、散点、分布、交互图的纵轴用整齐的刻度。百分率图由 `y_label` 标明 %，0–100 轴依次显示 0、25、50、75、100，不把数值再乘 100。其他数值按 1、2、5 乘十的整数次幂选步长，覆盖实际范围，保留负数，不裁掉数据。每个分类横轴标签都要可见，尤其手机上的 10、500。可换行或在图内横向滚动，不能隔一个跳一个，也不能让整页横向溢出。连续坐标用等距刻度。图型按机制选，不需要集齐。
- 写作端发回的复核细节只留在写作机。每篇可收到 `heading`、`omitted` 以外的既有 r3 字段。样例中学术地址用虚构编号，不代表真实引用。

正文仍是 `entry.detail`，没写完仍为 null。写好时为 `{takeaway,sections,quick}`。四节依次是研究问题、已有工作、核心直觉、方法。每节有 `label` 和按显示顺序排列的 `blocks`，第一块必须是段落。图和公式在块所在位置显示。末尾 `quick` 是关键数字、局限、代码与数据三条短判断。前端按类型读允许的字段，纯文本转义，不能执行内容中的代码、图形描述或链接。例中的数据、论文、检索命中均为合成，不是公开研究结论。

- `type=paragraph` 及 quick 的来历用 `basis`，必须显示为 `claim` 论文声称、`experiment` 实验结果、`literature` 文献已有结论、`inference` 合理推断、`uncertain` 不确定的猜测。段落正文 `text` 最多 2400 字，quick 正文最多 600 字，开头结论最多 240 字。每节 1–12 块。原文短引 `quote` 最多 500 字，非必需处用空串。含论文数值的事实段附带含相同数字的连续短引。没有的事实用「文中没有」。
- `refs` 是每段自己的文献列表，最多 5 条，每条为 `{title,url}`，没有则空数组。仅 literature 必须带至少一条，带链接的标题紧跟正文显示。链接只认写作程序从 OpenAI 网页搜索实际取得的 HTTPS 地址与标题。查不到用 uncertain 并写出不确定之处。API 不向网页提供原始搜索响应。
- `type=formula` 用同一组 basis、quote、refs。单独的 `latex` 是数学表达式，最多 800 字，无美元符号与显示环境。用安全数学排版或受限数学子集，禁止 HTML、链接、宏定义和外部资源。紧接 `symbols` 列每个字母、上下标及特殊符号的 `symbol`（LaTeX 片段）与 `meaning`，再用 `intuition` 讲一句直觉。不把公式塞进段落。
- `type=figure` 一律有 `kind,mode,title,caption,quote`。mode 为 `paper`（论文数据或论文流程，须有出处短引）或 `illustration`（明确标作示意，quote 为空）。论文图的数据须在原文和短引中。图题和说明用纯文字。六种图见下表和完整示例。示例为覆盖所有画法而包含六种，一篇文章不必集齐六种。

| kind | 额外字段与画法 |
| --- | --- |
| flow | steps，2–12 个短文本，按顺序连接 |
| line / scatter | x_label、y_label、series。每组 {name,points}，points 每个是有限数对 [x,y]，按顺序连线或画散点 |
| distribution / bar | 同上，x 为分组标签字符串，y 为有限数字。分布显示不重叠的区间或类别及非负频数，柱图比较不同设置。每图最多 4 组，每组最多 80 点 |
| interactive | 只作示意。x_label、y_label、x_min、x_max、fn、sliders。第一项 a、第二项 b 可省（默认 b=0），各有 name、label、min、max、step、value。固定 linear 为 a·x+b，quadratic 为 a·(x−b)²，gaussian 为 exp(−(x−b)²/(2·a²)) 且 a>0。客户端在给定区间有界采样，禁止解释模型字符串 |

全稿连同交稿外壳按紧凑 UTF-8 JSON 计不超过 120 KiB，留出站点原有限额的余量。每节须有正文。原来的 GitHub 和资讯详解仍是 `takeaway` 加 `sections[{label,basis,text,quote}]`，不读本节的论文 blocks。

下例展示一篇论文及其简读和精读。其余两类的精读沿用短章节，项目依次为用途、可用性、上手、许可、局限，资讯依次为发生了什么、为什么重要、还不确定的事。每节 `{label,text,basis,quote}`，basis 为 source 原文事实、claim 作者主张、experiment 实验报告或 inference 推断。

```json
{
  "issue": {
    "day": "2026-12-25",
    "state": "published",
    "paper_state": "ready",
    "published_at": "2026-12-25T09:32:00+08:00",
    "counts": {
      "paper": 1,
      "github": 1,
      "news": 1
    },
    "completed": 3,
    "total": 3,
    "notice": "",
    "lead": "回放机器人轨迹的轻量工具"
  },
  "entry": {
    "id": 41,
    "day": "2026-12-25",
    "kind": "paper",
    "title": "稀疏视角下的场景重建",
    "original_title": "Sparse View Scene Reconstruction",
    "summary": "把相机位姿误差和场景外观放在一起优化，减少少视角下的重影。",
    "score": 85,
    "tags": [
      "三维重建",
      "高斯泼溅"
    ],
    "source": "arXiv",
    "url": "https://arxiv.org/abs/0000.00001",
    "sources": [
      {
        "name": "arXiv",
        "url": "https://arxiv.org/abs/0000.00001"
      }
    ],
    "authors": [
      "Example A"
    ],
    "published_at": "2026-12-24T19:10:00+00:00",
    "stars": null,
    "stars_per_day": null,
    "growth_basis": "",
    "license": "",
    "saved": false,
    "brief_state": "ready",
    "detail_state": "ready",
    "featured": true,
    "notice": "",
    "grade": "值得看",
    "brief": {
      "kind": "paper",
      "cells": [
        {
          "key": "one",
          "label": "一句话",
          "text": "把相机位姿误差和场景外观放在一起优化，减少少视角下的重影。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "why",
          "label": "为什么选它",
          "text": "同一组照片上有固定相机位姿的对照。",
          "basis": "experiment",
          "quote": "The average error went from 25 to 22 on indoor scenes."
        },
        {
          "key": "problem",
          "label": "卡在哪",
          "text": "拍照位置有偏差，同一条边投到不同地方，物体边缘就会出现重影。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "limits",
          "label": "别全信",
          "text": "只在室内验证，室外光照变化下的效果还不清楚。",
          "basis": "uncertain",
          "quote": ""
        },
        {
          "key": "use",
          "label": "对我们有什么用",
          "text": "用桌面物体做重建时，可以先看优化位姿能否减轻重影。",
          "basis": "inference",
          "quote": ""
        },
        {
          "key": "access",
          "label": "权重与数据",
          "text": "没有说明能否下载训练数据或权重。",
          "basis": "uncertain",
          "quote": ""
        }
      ],
      "flow": {
        "input": "几张照片和初始相机位姿",
        "steps": [
          {
            "text": "找出照片里的同一物体。",
            "new": false
          },
          {
            "text": "让相机位姿和外观一起更新。",
            "new": true
          },
          {
            "text": "在没用过的视角检查重影。",
            "new": false
          }
        ],
        "output": "相机位姿和重建场景",
        "basis": "claim",
        "quote": ""
      },
      "chart": {
        "label": "平均误差",
        "unit": "无",
        "higher": false,
        "rows": [
          {
            "label": "固定相机",
            "value": 25,
            "quote": "The average error went from 25 to 22 on indoor scenes."
          },
          {
            "label": "联合优化",
            "value": 22,
            "quote": "The average error went from 25 to 22 on indoor scenes."
          }
        ],
        "basis": "experiment"
      },
      "chart_note": "",
      "links": [
        {
          "name": "原文",
          "url": "https://arxiv.org/abs/0000.00001"
        }
      ],
      "omitted": 0
    },
    "detail": {
      "takeaway": "输入照片少且相机标定不准时，先检查重影能否通过调整位姿消除。室内结果支持尝试，室外效果仍未知。",
      "sections": [
        {
          "label": "研究问题",
          "blocks": [
            {
              "type": "paragraph",
              "basis": "claim",
              "text": "从少量视角重建室内物体时，位姿误差会把同一条边投到不同位置，渲染出重影。",
              "quote": "Sparse reconstruction is sensitive to camera pose errors.",
              "refs": []
            },
            {
              "type": "figure",
              "kind": "scatter",
              "mode": "illustration",
              "title": "同一条边的投影为何散开",
              "caption": "示意两次投影的位置。点越分散，边缘越难对齐。",
              "quote": "",
              "x_label": "水平位置",
              "y_label": "垂直位置",
              "series": [
                {
                  "name": "垂直位置",
                  "points": [
                    [
                      1,
                      2
                    ],
                    [
                      1.4,
                      2.2
                    ],
                    [
                      2.3,
                      3.1
                    ],
                    [
                      2.8,
                      3
                    ]
                  ]
                }
              ]
            }
          ]
        },
        {
          "label": "已有工作",
          "blocks": [
            {
              "type": "paragraph",
              "basis": "literature",
              "text": "这项前期研究以固定的相机位姿估计外观。若标定本身有误，优化外观无法消除投影位置的偏差。",
              "quote": "",
              "refs": [
                {
                  "title": "Example Study of Calibrated Views",
                  "url": "https://arxiv.org/abs/0000.00000"
                }
              ]
            },
            {
              "type": "paragraph",
              "basis": "uncertain",
              "text": "检索结果不足以判断早期方法在室外是否也受同样限制。",
              "quote": "",
              "refs": []
            },
            {
              "type": "figure",
              "kind": "distribution",
              "mode": "illustration",
              "title": "不同视角的偏差分布",
              "caption": "示意如何分组查看误差，长尾可能来自少量偏离较远的视角。",
              "quote": "",
              "x_label": "误差区间",
              "y_label": "样本数",
              "series": [
                {
                  "name": "样本数",
                  "points": [
                    [
                      "小",
                      6
                    ],
                    [
                      "中",
                      3
                    ],
                    [
                      "大",
                      1
                    ]
                  ]
                }
              ]
            }
          ]
        },
        {
          "label": "核心直觉",
          "blocks": [
            {
              "type": "paragraph",
              "basis": "claim",
              "text": "作者让相机位姿和场景外观一起调整。这样有机会分别纠正投影偏差和表面颜色偏差。",
              "quote": "We jointly optimize poses and appearance.",
              "refs": []
            },
            {
              "type": "formula",
              "basis": "inference",
              "latex": "e_i^{2}=(p_i-t_i)^{2}",
              "symbols": [
                {
                  "symbol": "e",
                  "meaning": "像素位置偏差"
                },
                {
                  "symbol": "i",
                  "meaning": "下标，表示当前观测"
                },
                {
                  "symbol": "p",
                  "meaning": "预测位置"
                },
                {
                  "symbol": "t",
                  "meaning": "观测位置"
                },
                {
                  "symbol": "2",
                  "meaning": "上标，表示平方"
                }
              ],
              "intuition": "用平方误差示意对齐过程，偏得越远，修正它对总误差的影响越大。",
              "refs": [],
              "quote": ""
            },
            {
              "type": "figure",
              "kind": "line",
              "mode": "illustration",
              "title": "偏差与代价",
              "caption": "这是平方误差的示意曲线，偏差为零时代价最小。",
              "quote": "",
              "x_label": "偏差",
              "y_label": "代价",
              "series": [
                {
                  "name": "代价",
                  "points": [
                    [
                      -2,
                      4
                    ],
                    [
                      -1,
                      1
                    ],
                    [
                      0,
                      0
                    ],
                    [
                      1,
                      1
                    ],
                    [
                      2,
                      4
                    ]
                  ]
                }
              ]
            },
            {
              "type": "figure",
              "kind": "interactive",
              "mode": "illustration",
              "title": "调整对齐位置",
              "caption": "移动目标位置观察最低点如何变化。只演示数学直觉。",
              "quote": "",
              "x_label": "预测位置",
              "y_label": "代价",
              "fn": "quadratic",
              "x_min": -3,
              "x_max": 3,
              "sliders": [
                {
                  "name": "a",
                  "label": "权重",
                  "min": 0.5,
                  "max": 2,
                  "step": 0.5,
                  "value": 1
                },
                {
                  "name": "b",
                  "label": "目标位置",
                  "min": -1,
                  "max": 1,
                  "step": 0.1,
                  "value": 0
                }
              ]
            }
          ]
        },
        {
          "label": "方法",
          "blocks": [
            {
              "type": "paragraph",
              "basis": "claim",
              "text": "以文中的室内杯子为例，输入从不同方向拍下的杯子照片和初始相机位姿。把杯沿投到各张照片，反复调整位姿和外观，再从留出的视角渲染杯沿，和实际照片对照。",
              "quote": "We use photos of a cup and initial poses, refine poses and appearance, and render a held-out view.",
              "refs": [],
              "heading": "先对齐杯沿，再调整外观"
            },
            {
              "type": "figure",
              "kind": "flow",
              "mode": "paper",
              "title": "从杯子照片到新视角",
              "caption": "流程按原文步骤整理。",
              "quote": "We use photos of a cup and initial poses, refine poses and appearance, and render a held-out view.",
              "steps": [
                "输入杯子照片与初始位姿",
                "联合优化位姿和外观",
                "渲染留出视角",
                "和实际照片比较"
              ]
            },
            {
              "type": "paragraph",
              "basis": "experiment",
              "text": "在室内测试中，平均误差从 25 降到 22，原文报告下降 12%。",
              "quote": "Indoor mean error: before 25, after 22. Mean error fell by 12% on the indoor test.",
              "refs": []
            },
            {
              "type": "figure",
              "kind": "bar",
              "mode": "paper",
              "title": "室内平均误差",
              "caption": "直接比较同一测试条件下的误差，越低越好。",
              "quote": "Indoor mean error: before 25, after 22.",
              "x_label": "设置",
              "y_label": "平均误差",
              "series": [
                {
                  "name": "平均误差",
                  "points": [
                    [
                      "调整前",
                      25
                    ],
                    [
                      "调整后",
                      22
                    ]
                  ]
                }
              ]
            },
            {
              "type": "paragraph",
              "basis": "inference",
              "text": "做桌面物体重建时，可以先在固定外观的条件下单独试调位姿，再决定是否增加场景表示的复杂度。",
              "quote": "",
              "refs": []
            }
          ]
        }
      ],
      "quick": [
        {
          "label": "关键数字",
          "basis": "experiment",
          "text": "室内平均误差下降 12%。",
          "quote": "Mean error fell by 12% on the indoor test.",
          "refs": []
        },
        {
          "label": "局限",
          "basis": "claim",
          "text": "只测了室内场景。",
          "quote": "Only indoor scenes were tested.",
          "refs": []
        },
        {
          "label": "代码与数据",
          "basis": "uncertain",
          "text": "文中没有",
          "quote": "",
          "refs": []
        }
      ],
      "omitted": 0
    },
    "material": "full",
    "can_generate": false,
    "talk_url": null
  }
}
```

### 还未生成精读的项目

```json
{
  "issue": {
    "day": "2026-12-25",
    "state": "published",
    "paper_state": "ready",
    "published_at": "2026-12-25T09:32:00+08:00",
    "counts": {
      "paper": 1,
      "github": 1,
      "news": 1
    },
    "completed": 3,
    "total": 3,
    "notice": "",
    "lead": "回放机器人轨迹的轻量工具"
  },
  "entry": {
    "id": 42,
    "day": "2026-12-25",
    "kind": "github",
    "title": "回放机器人轨迹的轻量工具",
    "original_title": "demo/replay",
    "summary": "支持离线对照渲染结果，可先用样例轨迹试跑。",
    "score": 90,
    "tags": [
      "机器人操作"
    ],
    "source": "GitHub",
    "url": "https://github.com/example/replay",
    "sources": [
      {
        "name": "GitHub",
        "url": "https://github.com/example/replay"
      }
    ],
    "authors": [],
    "published_at": "2026-12-24T19:10:00+00:00",
    "stars": 150,
    "stars_per_day": 24.5,
    "growth_basis": "observed",
    "license": "MIT",
    "saved": false,
    "brief_state": "ready",
    "detail_state": "idle",
    "featured": true,
    "notice": "",
    "grade": "必看",
    "brief": {
      "kind": "github",
      "cells": [
        {
          "key": "one",
          "label": "一句话",
          "text": "支持离线对照渲染结果，可先用样例轨迹试跑。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "why",
          "label": "为什么火",
          "text": "在本机重放同一条轨迹，免去反复连接真机的麻烦。",
          "basis": "inference",
          "quote": ""
        },
        {
          "key": "start",
          "label": "怎么上手",
          "text": "下载示例轨迹，先离线回放。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "license",
          "label": "许可",
          "text": "仓库标注 MIT 许可。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "limits",
          "label": "局限",
          "text": "还没有真机延迟测试。",
          "basis": "uncertain",
          "quote": ""
        }
      ],
      "flow": {
        "input": "记录的轨迹",
        "steps": [
          {
            "text": "读取动作序列。",
            "new": false
          },
          {
            "text": "对齐两个控制器的输出。",
            "new": true
          },
          {
            "text": "导出并排结果。",
            "new": false
          }
        ],
        "output": "差异列表",
        "basis": "claim",
        "quote": ""
      },
      "chart": null,
      "chart_note": "",
      "links": [
        {
          "name": "仓库",
          "url": "https://github.com/example/replay"
        }
      ],
      "omitted": 0
    },
    "detail": null,
    "material": "full",
    "can_generate": true,
    "talk_url": null
  }
}
```

### 资讯

```json
{
  "issue": {
    "day": "2026-12-25",
    "state": "published",
    "paper_state": "ready",
    "published_at": "2026-12-25T09:32:00+08:00",
    "counts": {
      "paper": 1,
      "github": 1,
      "news": 1
    },
    "completed": 3,
    "total": 3,
    "notice": "",
    "lead": "回放机器人轨迹的轻量工具"
  },
  "entry": {
    "id": 43,
    "day": "2026-12-25",
    "kind": "news",
    "title": "仿真基准公开了测试场景",
    "original_title": "Benchmark Update",
    "summary": "新增的遮挡场景能帮助检查机械臂在视野不完整时的行为。",
    "score": 75,
    "tags": [
      "具身智能"
    ],
    "source": "示例研究博客",
    "url": "https://research.google/blog/example-release/",
    "sources": [
      {
        "name": "示例研究博客",
        "url": "https://research.google/blog/example-release/"
      },
      {
        "name": "示例数据集",
        "url": "https://huggingface.co/datasets/example/replay"
      }
    ],
    "authors": [],
    "published_at": "2026-12-24T19:10:00+00:00",
    "stars": null,
    "stars_per_day": null,
    "growth_basis": "",
    "license": "",
    "saved": false,
    "brief_state": "ready",
    "detail_state": "idle",
    "featured": true,
    "notice": "",
    "grade": "值得看",
    "brief": {
      "kind": "news",
      "cells": [
        {
          "key": "one",
          "label": "一句话",
          "text": "新增的遮挡场景能帮助检查机械臂在视野不完整时的行为。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "what",
          "label": "发生了什么",
          "text": "发布方开放一批带遮挡的仿真测试场景。",
          "basis": "claim",
          "quote": ""
        },
        {
          "key": "why",
          "label": "为什么重要",
          "text": "控制器可以用相同场景做对比。",
          "basis": "inference",
          "quote": ""
        },
        {
          "key": "limits",
          "label": "还不确定的",
          "text": "还没公布真实机械臂的对照结果。",
          "basis": "uncertain",
          "quote": ""
        }
      ],
      "flow": null,
      "chart": null,
      "chart_note": "",
      "links": [
        {
          "name": "原文",
          "url": "https://research.google/blog/example-release/"
        }
      ],
      "omitted": 0
    },
    "detail": null,
    "material": "full",
    "can_generate": true,
    "talk_url": null
  }
}
```
