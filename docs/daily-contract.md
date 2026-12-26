# 早报页面：给前端的接口约定

页面只需要下面这些。例子都是虚构数据。

## 1. 前端现在可以接

后端负责 Python、数据库、接口测试、说明。前端负责 `templates/daily.html`、`templates/daily_item.html`、`templates/daily_archive.html`、导航入口、静态资源、界面测试。入口用 `{% if daily_enabled %}` 和 `url_for('daily.today')`。三页都继承站点模板，后端只传一个页面对象 **`daily`**，可用 `daily.issue.day`、`daily.entries`、`daily.entry`。不要把外部或模型文字传给 safe、Markdown、innerHTML。原文链接仅用后端给出的 HTTPS URL，建议 `rel="noopener noreferrer"`。

- 仅已登录的 Mission 成员。开关关时隐藏入口，页面 404。网页沿用现有 Cookie 与 csrf。GET 加 `?format=json` 或 `Accept: application/json` 时返回 `{"ok":true,"data":页面对象}`。下载原文、生成内容和投递都不在网页请求内执行。
- POST 用表单 `csrf` 或现有 meta 中的 `X-CSRF-Token`，异步请求带 `Accept: application/json`。下表中的“条目”都是完整的详情条目；无 JS 表单写完 303 回详情，寄合转到讨论。未登录、会话过期或非 JSON 错误时让人刷新登录，写失败别自动重放。
- 日期 `day` 固定北京时间 YYYY-MM-DD。时间带时区。数字未知为 null，数组无内容为 []，缺文字为 ""。所有条目 ID 为正整数。下表的 `<day>`、`<item_id>` 也是 url_for 参数名。

| 方法与路径 | Flask endpoint | 数据或效果 |
| --- | --- | --- |
| GET /daily | daily.today | 今天。尚未开期也给今天的等待态，保留往期入口 |
| GET /daily/<day> | daily.issue | 指定期。不存在 404。当天页和这一页都用 daily.html |
| GET /daily/item/<item_id> | daily.item | daily_item.html，传 `{issue,entry}`。如果详解 idle，页面打开后 POST 下行一次。GET 本身不写数据 |
| POST /daily/item/<item_id>/detail | daily.request_detail | 无参数。首次请求或失败后手动重试，已在队中或已写好不重复。JSON 返回 `{entry}` |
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
    "notice": ""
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
      "featured": true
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
      "featured": true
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
      "featured": false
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
      "featured": false
    }
  ]
}
```

同一条论文撰写完成后的详情样例，直接作 `daily_item.html` 的 daily 变量。详情比卡片多 `detail`（没写完为 null）、`material`（`pending|abstract|full`，只有摘要要明确提示）、`talk_url`（首次讨论前 null）。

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
    "notice": ""
  },
  "entry": {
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
    "detail_state": "ready",
    "featured": false,
    "detail": {
      "takeaway": "适合优先排查标定误差造成的重影，室外效果待验证。",
      "sections": [
        {
          "label": "问题",
          "basis": "source",
          "text": "少视角重建容易受位姿误差影响。",
          "quote": "Sparse reconstruction is sensitive to camera pose errors."
        },
        {
          "label": "方法",
          "basis": "claim",
          "text": "作者提出联合优化位姿和外观。",
          "quote": "We jointly optimize poses and appearance."
        },
        {
          "label": "关键结果",
          "basis": "experiment",
          "text": "室内测试的平均误差下降 12%。",
          "quote": "Mean error fell by 12% on the indoor test."
        },
        {
          "label": "局限",
          "basis": "source",
          "text": "只测了室内场景。",
          "quote": "Only indoor scenes were tested."
        },
        {
          "label": "代码与数据",
          "basis": "source",
          "text": "文中没有",
          "quote": ""
        },
        {
          "label": "启发",
          "basis": "inference",
          "text": "可在相机标定不稳的采集任务上试用，先验证室外效果。",
          "quote": ""
        }
      ]
    },
    "material": "full",
    "talk_url": null
  }
}
```

- `issue.state` 为 `waiting`、`writing`、`partial`、`published`。依次表示等当日来源、写作中、已发仍在补、已发布。发布指站内，群推送另记。完成数只算一句话已出的条目。来源缺失和未完成的原因见 `notice`。
- `paper_state` 为 `waiting`、`ready`、`none`、`failed`。没看到更新或访问失败不能显示成今天没有论文。周六、周日或确认休刊为 none，周日 weekly 从本周已收录的论文选出。
- `kind` 只有 `paper|github|news`。score 为 0–100 整数，待评分为 null。标题优先中文，没写完时用原题。GitHub 的 `growth_basis=observed` 是两次采集的日均涨星，`since_creation` 表示新发现项目自创建起日均值，单独标明。未知不显示。
- `brief_state` 为 `queued|writing|ready|failed`。详解 `detail_state` 为 `idle|queued|fetching|writing|ready|failed`，分别是尚未请求、已排队、读原文、写详解、写好、失败。不要编造百分比。得分、作者、来源、数字等缺失时不补猜测。
- `basis` 为 `source` 原文事实、`claim` 作者说法、`experiment` 实验报告、`inference` 模型推断。每段独立标注。quote 是可选显示的短原文依据，非整篇原文。所有正文均为纯文本。

