# 早报页面：给前端的接口约定（r5）

页面只需要下面这些。例子都是虚构数据。论文详解的结构在 12-26 改过，现有的 `templates/daily_item.html` 还是旧结构，要按第 2 节重做。

## 1. 前端现在可以接

**r5 要改的交互**

- `entry.summary` 仍是一句话。仅详情条目（含 status、detail 的返回）增加 `entry.abstract_zh`、`entry.abstract`、`entry.can_generate`。中文摘要先展示，论文用可折叠的英文原摘要，GitHub 和资讯用中文简介。非论文的 `abstract` 和暂无摘要为 `""`。全部纯文本，原文保持原样。正文没好时 `entry.detail=null`。
- 打开页面、刷新、轮询、收藏和登录回跳都不能自动发起生成。仅成员主动点「生成精读」才 POST。`detail_state=idle|failed` 且 `can_generate=true` 时提供生成或重试。`queued|fetching|writing` 显示「正在写，大约 5 分钟」，约 5 秒 GET 一次状态，后台标签暂停，完成自动换成正文。`ready` 是全员可读的同一份结果。当天页和往期按 `detail_state=ready` 标「已有精读」，`featured` 仅表示推荐。
- 仍由后端在同一事务中决定能否加入。每人同时最多 2 篇（排队、读原文和撰写合计）。重试或其他人同时点同一篇不重复排。超限时保持原状态，返回当前 `{entry}`，展示 `entry.notice`，不要自动重试。当天总额用完显示「今天的精读额度用完了，明天再来」，次日需手动点，不跨日续排。正在写或已写好的记录正常显示。不得显示谁点了、额度账单或其他成员的信息。
- 成员看到的原文只含公开的论文摘要，GitHub 和资讯不转贴全文。详情仍保留收藏、讨论、转成任务和原文链接。

新增模板全局函数 `daily_teaser()`，每次请求按需查一次最近已发布的早报（含部分发布），返回 `{day,state,counts,title,tags,kind}`。无已发期次、功能关闭、未登录或查询失败返回 None。没有精选时 title、kind 为空串，tags 为空数组。新增 `issue.lead` 是本期精选第一条标题，没有则空串。除论文精读外，原字段不变。

本次由后端合入已交界面并接通可用的详情，前端继续负责 `templates/daily.html`、`templates/daily_item.html`、`templates/daily_archive.html`、导航入口、静态资源、界面测试。入口用 `{% if daily_enabled %}` 和 `url_for('daily.today')`。三页都继承站点模板，后端只传一个页面对象 **`daily`**，可用 `daily.issue.day`、`daily.entries`、`daily.entry`。不要把外部或模型文字传给 safe、Markdown、innerHTML。原文链接仅用后端给出的 HTTPS URL，建议 `rel="noopener noreferrer"`。

- 仅已登录的 Mission 成员。开关关时隐藏入口，页面 404。网页沿用现有 Cookie 与 csrf。GET 加 `?format=json` 或 `Accept: application/json` 时返回 `{"ok":true,"data":页面对象}`。下载原文、生成内容和投递都不在网页请求内执行。
- POST 用表单 `csrf` 或现有 meta 中的 `X-CSRF-Token`，异步请求带 `Accept: application/json`。下表中的“条目”都是完整的详情条目；无 JS 表单写完 303 回详情，寄合转到讨论。未登录、会话过期或非 JSON 错误时让人刷新登录，写失败别自动重放。
- 群简报标题直达 `/daily/item/<id>`。后端已登记登录回跳，前端请在 `static/login-return.js` 放行 `/daily`、`/daily/YYYY-MM-DD`、`/daily/item/<纯数字>` 和 `/daily/archive`（仅保留 q、kind、tag、saved、page），测试登录后回原页及过滤外站参数。
- 日期 `day` 固定北京时间 YYYY-MM-DD。时间带时区。数字未知为 null，数组无内容为 []，缺文字为 ""。所有条目 ID 为正整数。下表的 `<day>`、`<item_id>` 也是 url_for 参数名。

| 方法与路径 | Flask endpoint | 数据或效果 |
| --- | --- | --- |
| GET /daily | daily.today | 今天。尚未开期也给今天的等待态，保留往期入口 |
| GET /daily/<day> | daily.issue | 指定期。不存在 404。当天页和这一页都用 daily.html |
| GET /daily/item/<item_id> | daily.item | daily_item.html，传 `{issue,entry}`。只读，idle 时展示摘要和生成按钮 |
| POST /daily/item/<item_id>/detail | daily.request_detail | 无参数。只响应成员显式请求或失败后手动重试，已在队中或已写好不重复。JSON 返回 `{entry}` |
| GET /daily/item/<item_id>/status | daily.status | 固定 JSON，返回 `{entry}`。排队或撰写时约 5 秒轮询，隐藏标签暂停，完成、失败或读不到就停 |
| POST /daily/item/<item_id>/save | daily.save | `saved=1` 收藏，`saved=0` 取消。JSON 返回 `{id,saved}`，只改本人 |
| GET /daily/item/<item_id>/task | daily.task | 转到现有发布表单，预填标题、摘要和出处，用户补截止时间并发布。点链接不会自动发任务 |
| POST /daily/item/<item_id>/talk | daily.discuss | 无参数，显式“发起讨论”。每条共用一个寄合话题，已有则直达。JSON 返回 `{url}`。已有 `entry.talk_url` 时可直接用 GET 链接 |
| GET /daily/archive | daily.archive | daily_archive.html，往期、搜索和我的收藏，见下 |

当天 `entries` 给全部轻量卡片（默认按推荐顺序），可在本地按 kind、tags、score 筛选。首屏精选 `picks`、周日回顾 `weekly` 也是卡片数组，允许与正文重复。不在列表内下发原文和详解。各卡片共用下面字段。日期导航用 `previous` 和 `following` 两个日期或 null。往期不带筛选时按期分页，带任一筛选改为按条目分页，参数 `q`、`kind=paper|github|news`、`tag`、`saved=1`、`page`（从 1 开始），每页 30。返回 `{q,kind,tag,saved,page,pages,total,issues,entries}`，未使用的数组为空，saved 为布尔值。issue 对象同下。

## 2. 完整页面样例

以下第一段直接可作 `daily.html` 的 daily 变量。示意一篇已排队但未选为重点的论文。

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
  "previous": "2026-12-24",
  "following": null,
  "picks": [
    {
      "id": 42,
      "day": "2026-12-25",
      "kind": "github",
      "title": "回放机器人轨迹的轻量工具",
      "original_title": "demo/replay",
      "summary": "支持离线对照渲染结果，可先用样例轨迹试跑。",
      "score": 92,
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
      "saved": true,
      "brief_state": "ready",
      "detail_state": "ready",
      "featured": true,
      "notice": ""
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
      "score": 92,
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
      "saved": true,
      "brief_state": "ready",
      "detail_state": "ready",
      "featured": true,
      "notice": ""
    },
    {
      "id": 41,
      "day": "2026-12-25",
      "kind": "paper",
      "title": "稀疏视角下的场景重建",
      "original_title": "Sparse View Scene Reconstruction",
      "summary": "把相机位姿误差和场景外观放在一起优化，减少少视角下的重影。",
      "score": 83,
      "tags": [
        "三维重建",
        "高斯泼溅"
      ],
      "source": "arXiv",
      "url": "https://example.org/abs/2612.00001",
      "sources": [
        {
          "name": "arXiv",
          "url": "https://example.org/abs/2612.00001"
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
      "detail_state": "queued",
      "featured": false,
      "notice": ""
    },
    {
      "id": 43,
      "day": "2026-12-25",
      "kind": "news",
      "title": "仿真基准公开了测试场景",
      "original_title": "Benchmark Update",
      "summary": "新增的遮挡场景能帮助检查机械臂在视野不完整时的行为。",
      "score": 71,
      "tags": [
        "具身智能"
      ],
      "source": "示例研究博客",
      "url": "https://example.org/post",
      "sources": [
        {
          "name": "示例研究博客",
          "url": "https://example.org/post"
        },
        {
          "name": "Hacker News",
          "url": "https://news.ycombinator.com/item?id=123"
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
      "featured": false,
      "notice": ""
    }
  ]
}
```

### 论文精读结构 r4（四节、图表和核对提示）

**请前端按 12-26 试读的结果补齐以下处理。**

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

同一条论文撰写完成后的详情样例，直接作 `daily_item.html` 的 daily 变量。详情比卡片多 `abstract_zh`、`abstract`、`can_generate`、`detail`（没写完为 null）、`material`（`pending|abstract|full`，只有摘要要明确提示）、`talk_url`（首次讨论前 null）。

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
    "abstract_zh": "稀疏视角重建容易受相机位姿误差影响。我们联合优化位姿和外观。",
    "abstract": "Sparse reconstruction is sensitive to camera pose errors. We jointly optimize poses and appearance.",
    "can_generate": false,
    "score": 83,
    "tags": [
      "三维重建",
      "高斯泼溅"
    ],
    "source": "arXiv",
    "url": "https://example.org/abs/2612.00001",
    "sources": [
      {
        "name": "arXiv",
        "url": "https://example.org/abs/2612.00001"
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
    "featured": false,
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
    "talk_url": null,
    "notice": ""
  }
}
```

- `issue.state` 为 `waiting`、`writing`、`partial`、`published`。依次表示等当日来源、写作中、已发仍在补、已发布。发布指站内，群推送另记。完成数只算一句话已出的条目。来源缺失和未完成的原因见 `notice`。
- `paper_state` 为 `waiting`、`ready`、`none`、`failed`。没看到更新或访问失败不能显示成今天没有论文。周六、周日或确认休刊为 none，周日 weekly 从本周已收录的论文选出。
- `kind` 只有 `paper|github|news`。score 为 0–100 整数，待评分为 null。标题优先中文，没写完时用原题。GitHub 的 `growth_basis=observed` 是两次采集的日均涨星，`since_creation` 表示新发现项目自创建起日均值，单独标明。未知不显示。
- `brief_state` 为 `queued|writing|ready|failed`。详解 `detail_state` 为 `idle|queued|fetching|writing|ready|failed`，分别是尚未请求、已排队、读原文、写详解、写好、失败。不要编造百分比。得分、作者、来源、数字等缺失时不补猜测。
- 非论文条目的 `basis` 为 `source` 原文事实、`claim` 作者说法、`experiment` 实验报告、`inference` 模型推断。每段独立标注。quote 是可选显示的短原文依据，非整篇原文。所有正文均为纯文本。

