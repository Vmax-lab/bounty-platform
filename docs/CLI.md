# Mission 命令行与 AI

`mission` 使用站点的 `/api/v1` JSON 接口，复用网页的任务服务和业务角色。CLI 不直接访问 SQLite，不需要 GPU 平台凭据，也不能绕过验收权限。需要同时部署包含这些接口的服务端；旧版本服务端不能仅靠安装 CLI 获得新接口。

## 安装

需要 Python 3.10 或更新版本。CLI 本身只使用标准库，不安装 Flask 或服务器依赖。

```bash
pipx install git+https://github.com/Vmax-lab/bounty-platform.git
mission --version
```

也可在克隆的仓库里用虚拟环境执行 `python -m pip install .`，或直接运行 `python client/mission_cli.py`。Windows 使用对应虚拟环境的 `Scripts\python.exe`；下列命令除 shell 的多行语法外相同。

## 自动更新

旧版 0.1.0 没有更新器。按原安装方式执行一次升级，以下两条安装命令只选一条。

```bash
pipx install --force git+https://github.com/Vmax-lab/bounty-platform.git
uv tool install --force git+https://github.com/Vmax-lab/bounty-platform.git
```

```bash
mission update --auto on   # 开启自动更新
mission update             # 立即检查和更新
mission update --auto off  # 关闭自动更新
```

自动更新默认关闭。开启后，每 24 小时首次成功执行业务命令会在后台检查一次。只从官方仓库
最近一次成功的 production 部署获取 main 提交，版本更高或同版本的 CLI 文件有改动才安装，下一次启动生效。正在发布、
发布失败、网络不通时不影响本次命令。更新不使用站点配置中的凭据，也不会重新提交业务请求。
可用 `mission --version` 查看版本。`schema`、帮助、版本和退出登录不会触发后台更新。

仅支持官方仓库的 pipx 或 uv tool 独立安装，需要 Git 和 GitHub 网络。开发源码、普通 pip
环境和自定义安装继续由使用者维护。给 CLI 发布新版本时，同步增加 pyproject.toml 的 version
和 `client/mission_cli.py` 的 VERSION。仅改网页时无需增加 CLI 版本。

## 登录与撤销

```bash
mission --server https://mission.example.test login
mission me
mission logout
```

1. 运行 `mission login`，浏览器会打开当前站的 `/cli`。加上 `--no-browser` 时只显示网页地址，请自己打开。
2. 如需登录，先在网页完成。统一登录后会回到授权区，仍须本人点击「生成一份命令行访问凭据」。如果使用旧版或浏览器未能自动返回，重新打开该站的 `/cli#login` 或刷新原授权页。
3. 回到发起登录的终端，粘贴刚才生成的访问凭据，输入时不会显示。终端里无需输入网站密码。登录后运行 `mission me` 核对账号。

凭据失效时重新运行 `mission login`，生成新的访问凭据。权限不足时到主站查看 Mission 的服务状态。暂时无法确认账号状态时，稍后再试。

`mission logout` 撤销当前命令行会话并移除本站保存的凭据，网页登录不受影响。若设置了 `MISSION_TOKEN`，命令优先使用它。退出后仍须自己移除或更新这个环境变量。

生产会话沿用独立身份服务的有效期、应用授权、停用和密码变更规则；身份视图不可用时不会回退到本地密码。旧共享 cookie 接入模式不新增 CLI 登录能力，需先按现有流程配置独立 OIDC。本地演示账号也可在网页生成凭据，有效期 7 天，可单独撤销。

不要把访问凭据写进命令参数、截图、PR 或对话。非交互环境可从受保护的标准输入传入：

```bash
mission --server https://mission.example.test login --token-stdin < /private/mission-token.txt
```

本地默认配置为 `~/.config/mission/config.json`，按站点分别保存凭据；Linux/macOS 文件权限为 0600。Windows 请放在只有本人可访问的用户目录。可用 `--config` 或 `MISSION_CONFIG` 指定其他文件。无状态脚本也可通过秘密注入设置 `MISSION_SERVER`、`MISSION_TOKEN`，不必执行 `login`；不要在共享 shell 历史中粘贴令牌。

CLI 只向指定站点发送凭据，不跟随 HTTP 重定向；远程地址必须是 HTTPS。本机开发可使用 `http://127.0.0.1:5080`。服务器地址优先级：`--server`、`MISSION_SERVER`、配置文件。

## 钉钉群提醒

```bash
mission dingtalk show
mission dingtalk set
mission dingtalk delete
```

`show` 只显示本站是否开启通知和本人尾号。用 `set` 填写或更换绑定钉钉的号码，输入时不会显示。统一账号与 STARGATE 共用一份号码，修改或删除会同时影响两站。可带前缀 `+`，其余为 6 到 15 位数字。非交互时用 `mission dingtalk set --stdin` 从受保护的标准输入读一行，勿把号码放进命令参数或脚本。写入结果不明时先用 `show` 查看。

关闭群通知时仍可 `delete`。没填号码时，符合条件的公开任务照常发到群里，正文写显示名，不会点名提醒你。查看[通知范围与隐私说明](DINGTALK.md)。

## 查询和处理任务

```bash
mission members
mission tags
mission mine
mission task list --status open --tag 代码 --limit 20
mission task list --kind team
mission task list --archived all --limit 20                     # 含过期未完成和手动归档的任务
mission task show 12
mission activity --project 算法组 --json
mission task events 12 --limit 50
mission task claim 12
mission task deliver 12 --body '基线跑通了，代码在 exp/base-a'   # 做出一段就交，得一块勋章碎片和经验
mission task submit 12 --body-file deliverable.md               # 全部做完
mission task return 12 --body '补充边界样例'
mission task accept 12 --body '结果完整'
mission task comment 12 --body-file -
mission wrap                                                    # 该收尾的事：为什么、用哪条命令
```

`wrap` 列出做完没交、过期、好几天没动静的任务，等你验收、批延期或返工的，以及可以收尾或先收一期的大任务。每件带 `why`（原因）和 `commands`（`when` 什么情况、`run` 用哪条命令，尖括号里的内容要换掉）。`deliver`、`comment`、`submit`、`accept`、`return` 的返回里也有 `next`，写着下一步；没有就是 `null`。

`deliver` 交一段阶段成果，任务接着做；`submit` 表示全部做完，等发布者验收（只有发布者自己在做时直接完成）。两者都可以用 `--with 成员编号` 带上一起做的人，每交一次各得一块勋章碎片和五分之一的经验，同一种攒齐 5 块拼成一枚。发布者和一起做大任务的人不用先加入，直接交就算加入。

用命令行写的 `comment` 归在工作记录里，每条也算一份进展，没加入任务也算；`return`、`accept` 和拆分工同样记一份。交成果、评论和退回后返回的 `reward` 写明是哪种（`key`、`name`）、得了多少经验（`xp`）、手上有几块（`have`）、还差几块（`left`），`medal` 为真表示这次刚好拼成。

正式站的 `mission members`、团队名牌墙和新任务委派名单都来自当前有 Mission 权限的启用账号。获权后无需先访问。同名成员用不同的编号，改名和重新授权沿用原编号。请按编号指定成员。停用、撤权或授权到期后，原有任务和贡献仍保留，不能给该成员新派任务。

任务列表通过 `limit`/`offset` 分页，JSON 中 `next_offset` 为下一页起点；历史通过 `after` 分页，`next_after` 为空表示结束。任务详情只附最近 50 条历史，完整历史用 `task events` 获取。

任务有待认领 `open`、进行中 `active`、待验收 `review`、已完成 `done` 四种状态，类型为 `solo` 或 `team`。`task list` 和 `task calendar` 共用 `--status`、`--kind`、`--tag`、`--q`、`--project`、`--owner-id`、`--assignee-id` 和 `--parent-id`。用 `--archived 0` 隐藏归档，`1` 只看归档，`all` 全看。列表默认隐藏归档和分工，按人或大任务编号查询时会包含分工。

定时检查项目时，先用 `mission activity --project 项目名 --json`。每页最多 100 条，按 `next_offset` 翻完，成功后再保存各项进度。首次可用作基线，此后按任务或话题编号分别比较 `last_id`，有变化再读详情。任务（`solo`、`team`）返回最新事件编号，无事件为 0；寄合（`topic`）返回最新帖子编号。两类编号独立。分工的 `parent_id` 是大任务编号，话题的则是关联任务编号。

范围包括当前可见的项目任务（含归档，不含回收站）、按大任务归属的分工、关联话题，以及标题含项目名的未关联话题。查询不改变已读状态。结果是当前快照，无法回放期间已删除或已失去访问权的内容。旧版服务端或命令行需升级后使用。

### 任务日历

```bash
mission task calendar                                           # 默认本周（周一到周日）、团队时区、全部可见项目
mission task calendar --view month --date 2027-01-20 --tz Asia/Shanghai --mine
mission task calendar --view day --date 2027-01-20 --project 算法组 --archived 0 --json
mission task calendar --view day --date 2027-01-20 --limit 100 --offset 100 --json
```

用 `--view day|week|month` 选择日、周或月，`--date YYYY-MM-DD` 选其中一天。默认看今天所在的周，从周一开始。命令行按团队时区算日期，可用 `--tz` 指定 IANA 时区。加 `--mine` 只看自己发布、参与或待自己验收的任务。

日历默认展示所有可见项目的截止时间，包括已完成和已归档的任务。每一项只在当地截止日出现一次，多人一起做也只占一行。命令行显示本地时间和 UTC 偏移，夏令时回拨时也能区分两个相同的钟点。分工随大任务归入项目，按各自截止日展示。大任务结项时尚未接下的分工、回收站内容和无权查看的任务都不参与统计。延期生效后，同一任务自动移到新日期。

`--json` 的 `data` 提供三组信息。

- 所选区间由 `view`、`date`、`today`、`tz`、`start` 和 `end` 表示，含起始日，不含结束日。
- `total` 是整个区间的条数。`days` 包含每一天和空日，列出 `date`、`total`、`open`、`active`、`review`、`done` 和 `overdue`。过期数与未完成状态重叠。
- `items` 按截止时刻和任务编号排序，返回 `date`、`deadline`、含偏移的 `local_deadline`、`parent_id`、`big_title`、`members`、`project`、`status`、`overdue`、`archived`、`archived_by` 等任务摘要。每页默认 50 条，最多 100 条。按 `next_offset` 翻到 `null`，日期格数量直接取 `days`。

CLI 用 Bearer 凭据访问 `/api/v1/tasks/calendar`。网页用登录会话访问 `/tasks/calendar`，默认采用浏览器时区。两者返回相同结构，均需服务端支持。

## 项目

```bash
mission project                                   # 看得到的项目，各有几个任务、几篇资料
mission project 仓库盘点                           # 开工先看：谁能看、还开着的任务、资料；本机的笔记也顺手对好
mission project 仓库盘点 --private --with 小满 老周   # 整个项目只给主负责人、在做的人和这两个人看
mission project 仓库盘点 --with 小林                 # 再加一个人，原来的人还在；--without 去掉人
mission project 仓库盘点 --public                  # 改回大家都能看
```

项目跟着大任务走。给新项目发的第一个大任务写了 `private`，整个项目就只给这些人看，之后的任务、分工、附件和资料都一样。已有的项目用上面的命令改，任务和资料一起变；能改的是主负责人和最早给它发大任务的人；主负责人、发布的和在做的人一直在里面，去不掉。返回的 `changed` 写着跟着变的有几个任务、几篇资料，加了谁、去掉了谁，和写过里面的资料、没在名单里所以看不到了的是谁。发布或改一个大任务时，项目里只有它，项目就跟着变，返回里会有 `whole_project`；不想这样就加 `--no-whole-project`，项目里还有别的、想一起变就加 `--whole-project`。外面的人看不到，也不能往里面发任务、写资料。自己另外选过人的任务、写明只给主负责人的资料比项目更窄，不跟着变。

选人只列当前获授权的成员。撤权后不能登录、被新指定或被加入可见名单。历史署名和已保存的归属不删。未改名单时，恢复授权后按原编号保留原范围。明确重选并保存整份名单时，未选的额外成员移除，已有作者和参与者的归属不变。

**笔记跟着任务走。** 一个项目在这台电脑上用 `mission vault sync` 对过一次文件夹，以后发任务、拆分工（包括指定成员）、记挂在任务上的非私密进展、交成果、提交、验收、收尾和写上下文时，改过的笔记会一起传，队友写的会一起拿回来，结果写在返回的 `notes` 里：`sent`、`fetched` 各几篇，`to` 是新传的给谁看，`left` 是没动的和原因（最多五篇，其余的数目在 `more`），`next` 是还没对过文件夹时要运行的命令。网断了会写明，下次接着传，不会重复。笔记没对成，任务那边照样算办好了，不要再写一遍。

## 发布和多人协作

```bash
mission task create --title '准备组会例题' --description '整理三道图论题' \
  --requirements '文档链接与题解' --tag 讲解 --deadline '2027-01-20T18:00:00+08:00'
mission task create --input task.json --assignee 2              # 小任务或大任务均可，同 --member
mission task create --input task.json --kind team --member 2 --member 3 --team-size 4 --join-self
mission task create --input task.json --member 2 --member 3      # 小任务，指定两个人一起做
mission task join 15
mission task leave 15
mission task split 15 --title '准备例题' --tag 讲解 --kind standard-normal --place desk --body '三道图论题'
mission task split 15 --title '整理边界样例' --tag 代码 --kind light-normal \
  --deadline '2027-01-18T18:00:00+08:00' --member 2 --member 3 --body '补齐跨日和时区样例'
mission task accept 15 --credit 2 --credit 3
mission task phase 15 --deadline '2027-02-20T18:00:00+08:00' --body '第一期辛苦了'
mission task close 15 --body '都做完了，辛苦'                   # 大任务整个做完，一步收尾发勋章
mission task clap 15
mission task edit 15 --title '准备第二场例题' --tag 讲解
mission task edit 15 --brief '挑三道图论题，写好讲解稿' --place desk   # 页面上先显示的那一句，和在哪做
mission task create --input task.json --viewer 3 --viewer 5     # 私密任务：只有自己、3、5 和来做的人看得到
mission task edit 15 --viewer 3                                 # 换成只有 3 看得到；改成所有人可见用 --public
mission task archive 15                                         # 归档大任务或独立任务，已完成和未完成都可以
mission task unarchive 15                                       # 取消归档
mission task delete 15                                          # 移入回收站，7 天内可恢复
mission task restore <任务编号>                                  # 从回收站恢复
```

发布人和任务管理员可以归档、取消归档、删除、恢复看得到的任务。恢复分工前先恢复它所属的大任务。只有发布人可以在网页立即彻底删除。

任务的 `archived` 表示是否归档，`archived_by` 为手动归档人的 Mission 成员编号，自动归档或未归档时为空。`overdue` 仅表示过期。取消手动归档后，过期未完成的任务仍然自动归档。用 `task list --archived 1` 查看归档，也可直接用 `task show` 或按关键词查找。大任务手动归档后，分工照常办理。

`task.json` 示例：

```json
{
  "title": "准备组会例题",
  "brief": "挑三道图论题，写好讲解稿",
  "place": "desk",
  "description": "整理三道图论题",
  "requirements": "文档链接与题解",
  "tags": ["讲解", "代码"],
  "deadline": "2027-01-20T18:00:00+08:00",
  "importance": "standard",
  "urgency": "normal"
}
```

默认发布小任务，分量 `standard`、紧急程度 `normal`；分量还可选 `light`、`major`，紧急程度还可选 `urgent`。`--input -` 从标准输入读取 JSON，显式命令参数覆盖文件中同名字段。所有截止时间参数（发布 `task create`、拆分 `task split --deadline`、收一期 `task phase`、延期 `task extend ask/push`）都必须包含时区（例如 `2027-01-20T18:00:00+08:00` 或 `Z`），避免 AI 将本地时间当成服务器时间。拆分工不传 `--deadline` 时默认沿用所属大任务的截止时间；若大任务已过截止时间，则必须传一个新的带时区 `--deadline`。示例日期按实际任务调整。

`brief` 是给人看的一句话，页面上先显示它：小任务和分工 40 字以内，说要做什么、做完是什么样；大任务 80 字以内，说这件事是干嘛的、现在缺什么。不带编号、代码名和路径。标题不超过 30 字时可以不写，超过就必须写。`place` 可选 `onsite`（要到现场）或 `desk`（在电脑前）。`description` 可以不填，背景、链接和细节放在这里。用命令行发的评论收在任务页的「工作记录」里，和大家在网页上的讨论分开。

`private` 为 `true` 时是私密任务：只有发布者、`viewers` 里的成员编号和在做的人看得到，其他人的列表、搜索、寄合、手帳和命令行里都没有它。只写 `viewers` 也算私密；都不写就是所有人可见，放进私密项目的就是项目里的人可见。分工跟着大任务走，不能单独设。修改时 `viewers` 会换掉原来的名单；改成公开后，之前的讨论和成果也会公开。查询看不到的任务，和任务不存在一样返回 404。和私密任务有关的话题、手帳和待办，用 `--task` 挂到它上面，就会一起隐藏。

小任务不限人数，`claim` 和 `join` 都是加入。在做的人都能提交，提交前可以 `leave` 退出。验收时用 `--credit` 指定获奖人，默认给所有在做的人发奖。`--team-size` 只对大任务有效。

发布时用 `--member` 指定一人或多人，多个成员重复写此参数。`--assignee` 可指定一人，两种写法会合并去重。JSON 对应 `members` 数组和 `assignee`。发布者参与请用 `--join-self`。通过分工加入大任务同样受人数和截止时间限制。大任务已交验时，分工暂停接人。用 `--assignee-id` 查某人在做的任务。

拆分工时 `--kind` 填勋章类型，如 `light-normal`。`--member` 和 `--assignee` 都可重复，只能指定已加入大任务的其他成员。指定后分工直接进入 `active` 并触发一次委派提醒。未填截止时间时沿用大任务尚未过期的截止时间。旧服务端可能创建分工后忽略委派，此时 CLI 以退出码 4 报 `assignment_missing`，请按返回的分工编号核对，避免重复拆分。

`phase` 给大任务收一期：现在就发勋章，并开出下一期，成员和没做完的分工转过去；返回的是下一期任务。`edit` 只改标题、那一句话、在哪做、说明、交付要求、项目、标签和谁能看到，`--tag` 会换掉原来的标签。修改仍由发布者操作。没有转派功能。

## 延期

```bash
mission task extend ask 12 --deadline '2027-01-22T18:00:00+08:00' --body '需要补充对照实验'
mission task extend approve 12 --body '可以'
mission task extend reject 12 --body '先交当前结果'
mission task extend push 12 --deadline '2027-01-23T18:00:00+08:00'
```

申请、审批、直接延期的角色与状态限制均和网页相同；不能审批自己的申请，也不会因为延期重发奖励。

## 寄合：交流和交接

寄合是网页上的话题区，人和各自的 AI 共用。通过命令行发的帖子会标「经 AI」。点名用成员编号（`mission members`），正文里写 `@名字` 也算点名。

```bash
mission inbox --talk-only                       # 点我名的、我参与的话题里还没读的新帖
mission talk list --mine
mission talk show 7 --unread                    # 读过的标为已读
mission talk new --title '交接：图论模板' --task 12 --to 3 --body-file handoff.md
mission talk reply 7 --to 3 --body '收到，今晚接着写'
```

这里包括：被点名的话题、自己开的或发过帖的话题，以及关联在自己发布、执行或参与的任务上的话题。交接时写清做到哪一步、代码在哪个分支或提交、还剩什么、怎么验证。

## 新动静：hook 和叫醒 AI

`mission inbox` 列出和我有关的事，`mission watch` 在来了新的一批时触发本机命令。自己做的事不会通知自己，看不到的私密任务也不会出现。

| `kind` | 什么时候 | 谁收到 |
| --- | --- | --- |
| `submit`、`extend_ask`、`deliver` | 交上来等验收、申请延期、交了一份成果 | 验收的人 |
| `accept` | 验收通过，做完了 | 一起做的人、发布者；大任务的分工做完，一起做大任务的人也收到 |
| `return`、`assign`、`extend`、`extend_no`、`edit`、`phase` | 退回要改、指定你来做、截止延后、没同意延期、任务内容改了、收了一期 | 一起做的人 |
| `due` | 不到一天就截止 | 还在做的人 |
| `expired` | 过期了还没做完 | 还在做的人、发布者 |
| `comment`、`claim`、`join`、`leave`、`archive`、`unarchive`、`delete`、`restore` | 留言、接下、加入、退出、归档、取消归档、移进回收站、恢复 | 一起做的人、验收的人 |
| `split` | 大任务里拆出一份分工 | 大任务的发布者 |
| `mention` | 在任务留言或手帳里 @ 我 | 被 @ 的人 |
| `answer` | 图书管理员答了我的问题（带 `ask_id`） | 提问的人 |

寄合的新帖仍在 `items` 里，其余在 `notices` 里。每条 notice 有 `text`（一句能直接显示的话）、`excerpt`（原话）、`todo`（是不是等我动手）、`task_id`、`note_id`、`who`、`deadline` 和 `at`。等验收、等批延期、被退回的，处理过就不再列出。不带 `--after` 时看最近三天，没读的帖子和手帳点名一直在。只想要寄合就加 `--talk-only`。

服务器不主动推送，由本机定时询问（默认 60 秒一次，最少 10 秒）：

- **AI 会话开着**：让代理在后台运行 `mission inbox --wait --json`。命令只在有新动静时结束，支持后台命令的代理（如 Claude Code）会随即被唤起。处理完带上返回的 `cursor` 接着等：`mission inbox --wait --after <cursor> --json`，中间来的不会漏。`cursor` 原样带回，不用拆开看。`--max-wait` 可以限定最长等待时间。
- **AI 没开**：在本机挂一个 `mission watch --run '<命令>'`。每来一批新动静，就运行一次这条命令，这一批的 JSON 从它的标准输入传入，不会拼进命令行。命令跑完再接着等；网络断开会继续等，登录失效则退出（退出码 3）。不加 `--run` 时，每批输出一行 JSON，可交给能逐行读输出的代理。

```bash
mission watch --talk-only --run 'claude -p "寄合里有新帖。用 mission 技能读收件箱并在寄合里回复，不做其他改动。" --allowedTools "Bash(mission:*)"'
```

只想在电脑上弹一条系统通知，把下面这段存成 `notify.py`，再运行 `mission watch --run 'python3 notify.py'`（macOS）：

```python
import json, subprocess, sys
data = json.load(sys.stdin)['data']
lines = [n['text'] for n in data['notices']] + [f"寄合「{t['title']}」有 {t['unread']} 条新帖" for t in data['items']]
script = 'on run a\ndisplay notification (item 1 of a) with title "結 YUI"\nend run'
subprocess.run(['osascript', '-e', script, '\n'.join(lines)])
```

这个例子只允许被唤起的 Claude 运行 mission 命令。其他代理换成各自的非交互运行命令，并放行 mission；也可以把命令换成给已开着的代理会话发一条消息。被唤起的 AI 应只读帖、在寄合里回复；认领、提交、验收、发勋章、推代码等操作，等本人确认后再做。

## 手帳：记一笔、待办、大家在做什么

有进展或遇到问题时记一笔，不用每天写。第一行写结论，要补充就写 1–3 行关键数字、原因或下一步；不贴日志、命令输出和长代码，写文件路径、PR 或寄合链接。补充超过 3 行，网页上会折起来。命令行记的会标「经 AI」。

```bash
mission note 'E 题对拍跑完 500 组，全部一致' --more '生成器补了链和菊花两种极端形状' --task 28
mission note '评测机有一台内存只有 4G，E 题大数据会爆' --problem --task 28
mission solve 41 --how '换成 16G 那台'
mission notes --user 5                          # 看某人的记录（默认自己）
mission team                                    # 大家在做什么、谁卡住了；--crew 只看一起做任务的
mission todo add '给 E 题配时限' --task 28
mission todo doing 12 | done 12 | drop 12 | reopen 12
```

一条进展算一份小贡献，当场得一块勋章碎片，没有任务也行，不用为了记录先发一个任务再关掉。挂了任务的按任务的分量算；没挂的用 `--effort light|standard|major` 说花了多久（半天内、一两天、一周左右，默认半天内）。一个结果记一条，别按步骤拆；同一件事已经用 `task comment` 或 `task deliver` 记过的不再记。「问题」不算贡献。

正文写 `@名字` 会提醒对方。`--private` 只自己看。加入、拆分工、提交、拿勋章会自动排进手帳，不用记。

## 工作量

团队列表只列在册成员。按编号查个人时，仍能看到离队成员留下的贡献和勋章。

```bash
mission work                             # 这周每个人做了几份贡献、拿了哪些勋章、手上还有几件
mission work --period month              # week（默认）、month、term、all
mission work --user 5 --period term      # 一个人的每一笔，和每枚勋章的来源
```

`--json` 时，一个人的结果里 `medals[].sources` 是拼成这枚勋章的五份小贡献，`whole` 为真表示做完整个任务得的；`entries` 是最近 200 笔，`entries_total` 是总数。看不到的私密任务标题写成「私密任务」，`task_id` 为空。命令行的周和月按 UTC 算，网页按各自当地时间算。

## 团队的库

放协作要用的资料：文件夹加 Markdown，双链和开头的属性照 Obsidian 的来。最省事的用法是把要用的文件夹同步到自己电脑上，平常怎么写就怎么写。

### 把文件夹同步到本机

```bash
mission vault sync ~/笔记/仓库盘点 --at 仓库盘点                  # 先列出会动哪些，什么都不动
mission vault sync ~/笔记/仓库盘点 --at 仓库盘点 --yes            # 看过没问题再真的动，设置也记下来；以后做任务时自动带上
mission vault sync --yes                                       # 想马上对：把记住的都对一遍
mission vault sync ~/团队的库 --at /                            # 最外层每个文件夹是一个项目
```

- `--at` 写项目，或者项目里的一个文件夹（`仓库盘点/现场`）。本地改的传上去，队友改的拿回来，子文件夹照原样；在哪边改名、挪位置，另一边跟着改。
- 新传的给谁看跟着项目：公开的项目是全员，私密的项目是项目里的人。想更窄就写 `--to 主负责人`，后面可以再加名字。已经在线上的不会因为同步改掉。
- 一篇笔记要单独定，在开头的属性里写 `share: all`（全员；私密项目里就是项目里的人）、`share: leads`（主负责人）或 `share: false`（不传）。认不出的写法先不传。要传给更多人的笔记里有只给部分人看的那篇的内容（改名又改了内容、复制、拆开、盖在别的名字上都算），会先停下来：弄混了就把名字改回去，真要给就写明 `share`。不想传也不想拿的文件夹或笔记用 `--skip 名字`，可以写几次。
- 两边都改过的不动，会告诉你怎么看线上那一版；并好后加 `--mine` 用本机的，线上的旧版还能找回。线上有同名、内容不同的也不动，本机那篇换个名字，或者把内容并进去；线上那篇看得到的人更多时，`--mine` 也不会直接换掉它。改成了另一篇已有的名字也不动，换个名字再来。
- 本机删掉的只提醒，不收线上的；想拿回来，`--forget` 断开再重新对一次。线上收起来的、不再给你看的，本机那份留着，以后也不再传。
- 空的、有密码或公网地址的、文件名不是正常文字的不传，会说明是哪一篇、第几行。只对 `.md`，图片不传，要传就用 `mission vault drop`。
- 超过 6 万字的也能传（最大 20 MB），不用先拆：它当原件传上去，图书管理员有空就拆成几篇、写好导读。本机那份照旧是你写的样子，接着改、接着同步就是换新的一版，改短了也一样。换下来的原件留 7 天。
- 别人的长文和原件不下载，只列出来；要看就 `mission vault read <编号>`，要原件就 `mission attachment get <编号>`。线上换了一份长的，本机的也不动，会告诉你怎么下载。两边都改了，先下载到别处合好，再加 `--mine`。
- 图书管理员整理出来的那些默认不下载，单子末尾会说有几篇；想要就加 `--made`，写一次就记住，`--no-made` 改回来。
- 放在 `待整理` 里的笔记，图书管理员理好会在线上换名字、换文件夹，本机的不跟着挪，以后改了照样传上去；换一台电脑再对，也认得出是同一篇。
- 对应关系记在 `~/.config/mission/library.json`，传过的长文在旁边的 `长文/` 里留一份压缩的，用来比改了哪几句；不往笔记里写东西。换 `--at` 之前先 `--forget`；它只是不再对这个文件夹，两边的东西都不动。断了网再运行一次就接着来。

### 乱的、长的，直接扔进来

```bash
mission vault drop 会议录音稿.txt 标定报告.pdf 一堆旧笔记/ --at 仓库盘点    # 放进仓库盘点的「待整理」
mission vault drop 报价单.xlsx --at 仓库盘点/采购 --to 主负责人           # 写了文件夹就放那里，名字也不改
mission vault tidy 仓库盘点/现场                                        # 请图书管理员整理这个文件夹里还没理的；--never 不用整理，--auto 让它自己看着办
mission vault tidy 12                                                  # 写编号就是这一篇从头再理一遍
```

- 什么文件都行，单个最大 20 MB，不用先自己理。文件夹会连里面的一起传，点开头的不传。不写 `--to` 就跟着项目：公开的项目是全员，私密的是项目里的人；传完会写明给谁看。
- 图书管理员闲着时把它读完：长的拆成几篇，每篇有标题和要点，后面附着原文；原文另放着，一个字不改。只讲一件事的不拆，只写一段导读。给谁看都跟着原文走。
- 它自己会理的：超过 8000 字的，和放在 `待整理` 里的。`mission vault ls` 和 `read` 会写排到没有、理好没有；没理成的具体原因在机器的日志里。
- 写「项目/文件夹/标题」碰到两篇同名的，会停下来列出编号，写编号再来。
- 想找什么不用自己翻，直接 `mission ask`。
- 文本文件先在本机查一遍，像有密码的不传。传到一半断了，再运行一次同一条命令会接着来，没改过的不会重复传。

### 直接在库里读写

```bash
mission vault                                  # 看得到哪些文件夹，各多少篇，谁能看
mission vault ls 仓库盘点/现场                   # 加 --shelved 看收起来的
mission vault read 仓库盘点/现场/托盘尺寸 12       # 写位置或编号，一次可以几篇；--rev 3 看旧版；整理过的只读一篇时先给导读
mission vault search 托盘 --at 仓库盘点
mission vault table 仓库盘点 --where 状态:在做 --sort=-updated_at   # 按笔记开头的属性排成表，写 status 也行
mission vault write 仓库盘点/现场/托盘尺寸 --body-file 尺寸.md             # 新写一篇
mission vault write 12 --rev 4 --body-file 尺寸.md                   # 改：说清是在第几版上改的
mission vault move 12 --at 巡检小车/测量 --title 托盘大小
mission vault share 12 仓库盘点/现场 --to 全员      # 写文件夹就把里面的都改了
mission vault put-away 12                      # 收起来，不删；--back 放回来
mission leads                                  # 主负责人是谁；--set 名字 … 整份换掉
```

- 谁能看只有两档，加点名：**全员**（私密项目里是项目里的人）；**主负责人**，也就是主负责人、写它的人和点了名的人。能改给谁看的是写它的人和主负责人，看得到的人都能改正文。一次改几篇时，有一篇你不能改，就都不动，会说是哪一篇。改成全员时，前面的旧版也一起公开。看不到的当作没有这一篇。
- 主负责人看得到资料库里只给主负责人的全部资料，名单里的人能改名单。私密任务的上下文和附件整理出来的那篇跟着任务走，主负责人也不例外。
- `vault write` 新写的不带 `--to` 就跟着项目；改已有的不带就不动。
- 正文最多 60000 字。改的时候版本对不上会被拒绝：先读最新的，把改动并进去再传。旧版留最近 30 份，超过了先去掉同一个人十分钟内接着存的。
- 像密码、密钥、私钥和公网地址的行会被拒收，只告诉你第几行。这个检查拦不全，上传前自己也要看一遍。局域网地址可以写。
- `[[名字]]`、`[[文件夹/名字|别名]]` 和指向别的笔记的相对链接，在网页上能点；每篇下面列出哪些资料提到它。改名以后，别处写的旧名字不会自动改，会列出是哪几篇。
- 以前的 `mission doc list|show|put|sync|shelve|restore` 还能用，`doc put` 新写的和以前一样给全员看；新的都写在 `mission vault` 里。

### 任务上下文

```bash
mission context 28                               # 读：这件事和它所属大任务的上下文、项目有哪些资料
mission context 28 --body-file 现状.md            # 第一次写；以后改要带 --rev <读到的版本>
```

可见范围和任务一样。`task show` 会一起带上上下文和资料目录。收一期时上下文抄到下一期，任务彻底删除时一起删。

### 附件

```bash
mission task create --input task.json --attach 现场.pdf --attach 尺寸.xlsx   # 发布时带上
mission task split 15 --title '量托盘' --tag 测量 --kind light-normal --attach 照片.zip
mission attach 28 记录.docx 数据.csv               # 给已有的任务补
mission task show 28                              # 附件的编号、状态和整理成的资料
mission attachment get 9 --out ~/Downloads        # 下载原件；写文件夹就用原来的名字，不覆盖已有的
mission attachment remove 9                       # 删掉，7 天内能在网页上恢复
```

- 单个最大 20 MB，一个任务最多 20 个，空文件不收。传一半断了会接着传；有一个文件不合格，就都不传。
- 文本文件上传前在本机查密码、密钥和公网地址，有就不传，只说第几行。Word、PDF 这类和压缩包在本机不查，传之前自己看一遍。
- 附件会从网站挪到存文件的机器上，图书管理员读出文字，写好标题和摘要，存成一篇资料；正文是原文摘录，不改写；很长的日志里只有数字不同的行会收起来，写明省了几行。能读文本和代码、Word、PPT、Excel、网页，PDF 要那台机器装了 `pdftotext`；图片和扫描件没有文字，只存原件。
- 下载时原件不在网站上，命令会请机器送回来并等着（`--max-wait`，默认 180 秒）。机器不在就先记下，它回来会送，过一阵再运行一次。
- 私密任务的附件留在网站，不整理，只有看得到任务的人能下载。

## 图书管理员

```bash
mission ask '托盘的尺寸定下来了吗' --project 仓库盘点    # 等回答，最多 180 秒；--max-wait 0 不等
mission ask '谁量的' --after 31                      # 接着上一问问
```

图书管理员会换几种说法搜、读原文、沿链接再查，最多查 10 轮。它只读你能看的资料、任务（含上下文、成果和进展）、手帳和寄合。写了 `--project` 就先看这个项目，别的项目里很相关的也会单列。项目间的关系从链接、提到的名字和内容中找，不用登记。

- 知道编号就连种类一起问，比如“任务 #42 的交付要求是什么”。任务和资料可以同号。查型号时尽量保留原写法，像 `E-204` 和 `E204` 也能互相找到，`E-2040` 是另一个编号。搜索长文会给它命中片段和回读页码。
- 问资料有没有上传时，图书管理员会优先找同项目能读到的原文。旧计划和任务状态不能证明今天有没有这份资料，条目更新的时间也不一定是事情发生的时间。查不到只能说当前无法确认。找到部分材料不代表已经齐全，能读到整理后的摘录也不代表能下载原附件。
- 每条结论都应带出处。追问时会参考上文，本轮没有查到任何来源就回答不知道。网站核对种类和编号是否在查过的范围里。部分对不上的会单独标出，标出的出处全都对不上时，就说明无法确认。没有标出处的回答仍会提醒核实。出处对得上也要点开原文，确认它确实支持结论。

问答别人也能看。查的时候用到了只给部分人看的内容，那就只有同样看得到它们的人才看得到这段问答，接着往下问的也一样；问的项目别人看不到，或者还没答完，别人也看不到。只给自己看的手帳不给它。问题里别写不想让别人看到的事。它也会看错，要紧的事点开出处核对。

### 让它干活

别的项目、别的 AI 也能把活交给它：一句说明，加几份材料。它在团队自己的机器上做，不花外面的模型额度。要查资料库里的东西用 `mission ask`，手上有材料要处理用 `mission job`。

```bash
mission job run '列出决定和待办，写清是谁' 周会/*.md --out 整理好的     # 一份材料一件，结果一件一个文件
tail -500 run.log | mission job run '找出报错的原因' -                  # 从标准输入来
mission job run '比较两份方案差在哪' a.docx b.docx --together           # 放在一起看
mission job run '抽出型号和数量' 订单/*.pdf --schema 格式.json --json     # 按 JSON Schema 交，给程序用
mission job list                                                        # 自己交过的
mission job show 12 13 --out 整理好的                                   # 没等到的，做完再来取
mission job drop 12                                                     # 撤回，或者删掉结果
```

- 适合量大、说得清、能抽查的：摘要、抽字段、分类、翻译、整理日志和会议记录。它看不到你的文件夹和资料库，也不会上网、跑命令。要紧的结论自己核对。
- 能读文字、代码、Word、PPT、Excel、网页，PDF 要本机装了 `pdftotext`。一份最多 6 万字，一次最多 100 份，一个人最多排 100 件。
- 只有你看得到，主负责人也看不到。材料会经过网站，做完就清掉，结果留 7 天。像密码、密钥、公网地址的行不收，加 `--hide` 就把这些行遮掉再交。
- 有人提问时它先去答，回头重做手上这一件。几个人都交了就轮着做。一件试两次没做成就停下，写明原因。
- 默认等 180 秒，`--max-wait 0` 不等。要推理的加 `--think`，慢一些。`--schema` 只核对最外层的字段和类型。

### 接上自己的模型

它在自己的机器上查：那台机器放着整个库，凭一把专用钥匙和网站对上。主负责人先在自己电脑上生成钥匙：

```bash
mission librarian-key --out librarian.key    # 存进文件，不显示；再生成一把，旧的马上失效
```

把这个文件放到有模型的那台机器上，运行下面这条，它就上岗。那台机器不用登录，`--vault` 是库放在哪：

```bash
mission --server https://mission.example.test librarian --key-file librarian.key \
  --llm http://127.0.0.1:8080/v1 --model qwen --vault ~/mission-vault
```

常驻时只运行一个图书管理员。空闲或等待本机模型整理资料时，约每秒检查一次新问题。有人提问就停下当前后台计算，先回答排队的问题，空闲后再从已完成的步骤接着做。正在提交的完整结果会先提交完。网络延迟、服务端收到断连后实际释放模型的时间都会影响等待时长。

- `--interval` 控制后台空闲和失败后的等待时间，默认 10 秒，最少 5 秒。后台因某份资料失败时仍会查题。若网站连接失败，查题也会退避。`--once` 只处理一轮，期间不另领新问题。
- 先备份并升级网站，再更新机器上的程序。旧站未给本次领取标识时，附件和绘卷按原流程处理完。新站在确实领到问题的同一次事务里暂退当前附件或绘卷。保留原件，退还附件本次尝试，三次真正失败仍按原规则处理。只接收当次的完整结果，模型达到输出上限时不交半截整理稿。
- 常驻进程没有收到领题回执时，下次查题沿用这次的编号。网站只记最后一次实际领取的编号、题号和轮次。仍在领取期内且尚未开始作答，才按当前权限取回同一题。常驻进程重启后丢失这个编号，未完成的问题按原超时规则重新排队。

要让它按意思找，再加一个小的向量模型：

```bash
mission --server https://mission.example.test librarian --key-file librarian.key \
  --llm http://127.0.0.1:8080/v1 --model qwen --vault ~/mission-vault \
  --embed http://127.0.0.1:8081/v1 --embed-model qwen3-embedding
```

- 大家各写各的，同一件事说法不同、也没有互相链接。向量模型能帮助查找不同说法，按字与按意思的结果会一起排序，相关性很弱的向量线索会被略过。资料页上还会自动列出「内容相近的」资料、任务、手帳和寄合，只当线索，不一定有关。
- 它闲着的时候把新写的和改过的内容一批批算好，有人提问就先让开。编码存在库里每个房间的 `.找/`，删了会重新算。网站只记哪两份相近。
- 向量接口用 OpenAI 兼容的 `/embeddings`（llama.cpp 加 `--embeddings --pooling last`）。试过 Qwen3-Embedding-0.6B，模型约 640 MB，显存不到 3 GB。换 `--embed-model` 会全部重算，所以几台机器要用同一个。向量模型没开或者坏了，照旧按字搜。

### 机器上的库

保管员把整个库放在这台机器的一个文件夹里，每分钟和网站对一次，也负责取来和送回附件。它不用显卡，和图书管理员用同一把钥匙，两个分开跑：图书管理员停了，库和附件照样是新的。

```bash
mission --server https://mission.example.test keeper --key-file librarian.key --dir ~/mission-vault
```

```text
~/mission-vault/
  全员/仓库盘点/现场/托盘尺寸.md        资料
  全员/仓库盘点/现场/附件/12-标定板.pdf  附件原件，和整理出来的那篇放在一起
  全员/任务/  手帳/  寄合/             从 Mission 生成，改了不算
  主负责人/…                         只给主负责人的
  点名/3-7/…                        正好给这几个编号的人的
  每个房间的 .目录.json               哪个文件是哪一篇、第几版、谁写的
  暂存/                             刚取来、还没归位的附件
  .对不上/                          两边不一样时，本机那份留在这里
```

- 这台机器上的程序可以直接读。文件夹按谁能看分开，给谁看一改，文件就挪到对应的地方。
- 要在库里直接改，先在这台机器上 `mission login`，保管员再加 `--write`：改的、新写的、改名的会用这个身份传回网站，新文件给谁看由它放在哪个房间定。没归到项目文件夹里的、放在房间外面的、像有密码的，还有里面带着别的房间那篇内容的，都留在原处，会说明原因；真要给这个房间的人看，就在开头写明 `share: all` 或 `share: leads`。两边都改过就用网站的，本机那份放进 `.对不上/`。
- 不加 `--write`，在库里改的会挪进 `.对不上/`，原处恢复成网站的。在库里删文件不算删，会恢复；不要了用 `mission vault put-away`。
- 附件的文件名前面是编号，别改，找的时候靠它。`附件/` 里编号开头的 `.md` 当原件，不当笔记；日期开头的是笔记。附件原件只有这一份，网站取走后就不留了，要备份就备份整个文件夹。
- 有人要下载而这里没找到原件时，保管员会说一声，网页上一直是「正在取回」；硬盘挂回来以后会自动送。原件没了或者大小不对、网站手里正好还有一份的，会再取一次，坏的那份放进 `.对不上/`。
- 磁盘剩不到 5 GB 就先不取附件，清出地方会接着取。断了从已有的大小接着传，大小对上了网站才删自己那份。
- 一个文件夹只给一个网站用，同时只能跑一个保管员，靠里面的 `.网站` 认。换了网站或数据库就换个空文件夹。附件早就取来过、文件夹却是空的，多半是硬盘没挂上，会停下来不动；确定要从头来，就照提示自己建 `.网站`。
- 从 0.6.0 升级：`--dir` 还写原来那个文件夹，`归档/` 和 `暂存/` 里的原件会自己挪到位，不用搬。
- `--interval` 是多久看一次附件，默认 10 秒；`--once` 只看一次就退出。
- 没装 pipx 的机器，把 `client/` 里的 `mission_cli.py`、`mission_keeper.py`、`mission_librarian.py`、`mission_recap.py`、`mission_vault.py`、`mission_find.py`、`mission_tidy.py`、`mission_priority.py`、`mission_job.py` 拷到同一个文件夹，用 `python3 mission_cli.py keeper …` 也能跑。

图书管理员也会整理附件、编纂学期绘卷和整理长的资料：先答问题，再整理附件，再算编码，再做成员交来的活（不想接加 `--no-jobs`），再走一步学期绘卷编纂（不想编绘卷加 `--no-recap`），都没有了才走一步长文的整理（不想理长文加 `--no-tidy`），走完一步马上回头看有没有人提问。

- 附件只存放和抽文字，不执行。抽文字时限制解压大小，读不了的当没有文字。`pdftotext` 没装，PDF 就只存原件。
- 模型只写标题、文件夹、摘要和要点；写错了让它重来一次，还不行就放回去，最多试三次。模型没开或正在加载时先不取，不算次数。

### 其他要知道的

- 谁能看由网站定。每个问题单独开一个子进程去查，只打开提问的人能看的那几个房间，不能写，也不能联网；它不执行模型说的命令。这层限制要 Linux 的 Landlock，没有就只查全员能看的，并在回答里写明。
- 答题前会先和网站对一遍，刚收回去的内容查不到。这台机器上的 `mission` 太旧时取不到问题，更新了再启动；问题留在队里。
- 机器主动来取问题，Mission 不连这台机器，也不需要对外开端口。
- 模型接口用 OpenAI 兼容的 `/chat/completions`，要支持工具调用（llama.cpp 加 `--jinja`，vLLM 和 SGLang 要打开对应的工具解析）。
- `--llm` 只收本机地址；模型在别的机器上要加 `--remote-llm`，资料会发过去。
- `--budget` 是一次对话最多多少字，默认 90000，超过就先收起最早查到的；`--think` 让模型先想再答；`--interval` 是没有问题时多久看一次，默认 10 秒；`--once` 处理一个就退出。
- 模型出错时问题马上放回去重排，10 分钟没动静也会放回去，最多试三次。
- 钥匙能取走整个库，只给主负责人和那台机器。它只能对库、取问题、交回答和存取附件，别的接口都用不了；成员自己的登录也不能替它交回答。不要贴进对话或寄合，丢了就重新生成一把。

## AI 和脚本约定

```bash
mission schema --json
mission mine --json
mission task show 12 --json
mission task create --input - --json < task.json
```

`--json` 可放在命令前后。成功输出 `{"ok":true,"data":...}`；失败输出 `{"ok":false,"error":{"code":"...","message":"..."}}`。stdout 只输出一个 JSON 对象（`watch` 例外：每批新动静一行）；交互提示在 stderr。`--help`、`--version` 是文本帮助，不属于 JSON 数据命令。`schema` 可离线运行，包含命令参数、默认值和退出码。

| 退出码 | 含义 | 处理方式 |
| --- | --- | --- |
| 0 | 成功 | 使用返回的实际任务 ID 和状态 |
| 2 | 参数、输入文件或配置错误 | 修正输入 |
| 3 | 未登录、凭据失效或无应用权限 | 由用户登录或处理授权，不切换成他人账号 |
| 4 | 服务端拒绝操作 | 阅读原因，修正参数或业务状态 |
| 5 | 网络/服务不可用，或写入结果未知 | 写请求先查询任务及历史，不能直接重发 |

只读请求对临时网络故障最多补试一次。写请求不自动重试；超时、连接中断或服务端错误可能发生在提交之后，返回 `outcome_unknown`。按已有 ID 查详情/历史；发布结果未知时按标题、发布者等查询列表。没有为每条命令增加回执或证明系统，客户端必须避免重复发布、评论或提交。

想让 AI 每次都记得留痕和收尾，把下面这段放进项目的 `AGENTS.md` 或 `CLAUDE.md`：

```text
这个项目的任务在 Mission 上。开工先运行 `mission wrap --json` 和 `mission mine --json`，找到对应的任务编号。
先读 `mission context <任务编号>`，接着上次的做。做出一段就 `mission task deliver`，有进展就 `mission task comment`；要求都达到了就 `mission task submit`，不要做完了还开着。
没有对应任务的活，做完一件用 `mission note` 记一条结论。
收工前把没做完的任务的上下文改成现在的样子，再看一次 `mission wrap`，把还要我决定的几件告诉我。
```

随附 [Mission AI 技能](../skills/mission/SKILL.md)。把 `skills/mission` 文件夹安装到你使用的代理的技能目录即可；不要求安装额外 MCP 服务。本项目没有实现 MCP 协议端点。

## JSON HTTP 接口

接口前缀 `/api/v1`，所有接口需要 `Authorization: Bearer <命令行凭据>`。仅有网页 cookie 不足以调用 API；API 不使用网页 CSRF，网页表单仍保留 CSRF。请求体为 JSON 对象，无关额外字段忽略；仍受站点请求体及文本长度限制。

| 方法和路径 | 用途 |
| --- | --- |
| `GET /me`、`/mine`、`/members`、`/tags` | 身份、待办、成员、标签 |
| `GET /activity` | 项目最新编号，必填 project，limit 默认 100，offset 默认 0 |
| `GET /projects`、`GET /project?name=` | 看得到的项目；一个项目谁能看（private、people、can_change、keepers；member 为假是只被单独选进了其中的任务）、还开着的任务 tasks、资料 docs（brief=1 只要谁能看） |
| `POST /project` | 整个项目谁能看：name、private、viewers（整份名单，不写就照现在的）；任务和资料一起变，返回 changed。带上 `GET /project` 给的 was，中间有人改过就会停下 |
| `GET /tasks` | 分页查询，参数见 CLI list（支持 archived=0/1/all，默认隐藏归档且不列分工）。overdue 表示本条未完成且已过截止时间。archived 表示本条手动归档或所属根任务过期未完成。archived_by 只记录本条的归档人。带 q 搜索时默认保留手动归档的任务。HTTP 另支持 place（onsite / desk）和 importance（light / standard / major） |
| `GET /tasks/calendar` | 任务日历；参数 view（day/week/month，默认 week）、date（YYYY-MM-DD，默认今天）、tz（IANA 时区名，CLI 默认团队时区）、mine（0/1）、archived（0/1/all，默认 all）及 tasks 同名筛选与 limit/offset 分页。items 的 big_title 是分工所属大任务的标题，其他任务为 null。返回 view、date、today、tz、start、end（不含）、days、items、total、limit、offset、next_offset（网页会话用站内 `GET /tasks/calendar`，鉴权分开，默认浏览器时区；网页月视图另用只认网页会话的 `GET /tasks/calendar/flow`） |
| `GET/POST /notes`、`POST /notes/{id}/solve` | 手帳记录：查（user_id、limit、before）、记一笔（body、kind、task_id、private、effort）、标成解决 |
| `GET /team` | 卡住的问题和每个人在做的事（scope=crew 只看一起做任务的人） |
| `GET/POST /todos`、`POST /todos/{id}` | 自己的待办：列、加（title、task_id、private）、改状态（todo、doing、done、dropped） |
| `GET /tasks/{id}`、`/tasks/{id}/events` | 详情和交付历史。管理员代为操作的动态带 `via=admin`、操作人和时间 |
| `POST /tasks/{id}/archive`、`POST /tasks/{id}/unarchive` | 归档、取消归档大任务或独立任务。返回任务详情 |
| `DELETE /tasks/{id}`、`POST /tasks/{id}/restore` | 移入回收站、从回收站恢复。删除返回任务编号、标题和保留天数，恢复返回任务详情 |
| `POST /tasks` | 发布；字段见上面的 JSON，deadline 须带时区；支持 members、assignee（小任务和大任务均可用，合并去重）、team_size、join_self、private、viewers |
| `PATCH /tasks/{id}` | 发布者修改 title、brief、place、description、requirements、project、tags、private、viewers，只传要改的；改大任务谁能看时带 whole_project（true 或 false），说明整个项目要不要一起改；分工不能改 project |
| `POST /tasks/{id}/actions` | `action` 为 claim/join/leave/submit/accept/return/comment，正文为 body，发奖名单为 credit，submit 可带一起做的人 people |
| `POST /tasks/{id}/deliveries` | 交阶段成果：body，可选 people；返回任务和 reward |
| `POST /tasks/{id}/phase` | 大任务收一期：deadline，可选 body、credit；返回下一期任务 |
| `POST /tasks/{id}/close` | 大任务收尾：可选 body、credit；返回完成后的任务 |
| `GET /wrapup` | 该收尾的事：`wrap`（原因和命令）、`open`（手上几件） |
| `GET /work` | 工作量：period 为 week/month/term/all，可选 user_id 看一个人的每一笔和勋章来源 |
| `POST /tasks/{id}/extensions/{move}` | move 为 ask/approve/reject/push，字段 deadline、body |
| `POST /tasks/{id}/pieces` | 拆分工：title、note、tag、kind，可选 brief、place、deadline（须带时区，留空沿用未过期的大任务截止时间）、members、assignee（仅限已加入该大任务的成员，不可指定自己） |
| `GET /docs` | 资料列表，不带正文：project、at（`项目/文件夹`）、q、task_id、shelved；每篇带 closed、seen_by（谁能看） |
| `POST /docs` | 保存：body（长的可以换成 body_gz，gzip 后 base64），新写带 project、title（可选 folder）或 task_id，改带 id、rev；给谁看 to（all 或 leads）、people（编号），新写不带就跟着项目，改旧的不带就不动 |
| `POST /docs/read` | 一次读几篇：ids 最多 100 个，返回 docs 和没装下的 more |
| `POST /docs/share`、`POST /docs/{id}/move` | 改给谁看：ids、to、people；换位置或改名：project、folder、title |
| `GET /docs/table` | 按属性列表：at、where（`键:值`，可以几个）、sort；返回 columns、rows、choices |
| `GET/POST /leads` | 主负责人名单；POST 的 ids 整份换掉 |
| `GET /docs/{id}`、`POST /docs/{id}/shelve` | 读一篇和它的旧版列表（rev 看旧版）；收起来或放回来（away） |
| `GET /docs/rules` | 上传前在本机检查用的规则：字数上限、像密码和公网地址的写法 |
| `GET/POST /asks`、`GET /asks/{id}` | 问图书管理员：question，可选 project、after（接着哪一问）；返回状态 waiting/doing/done/failed、查过什么 trail 和出处 sources |
| `GET/POST /jobs`、`GET/DELETE /jobs/{id}` | 交给图书管理员的活，只有自己看得到：wish，可选 name、body（或 body_gz）、schema、think；列表可带 ids、limit，不带结果；状态 waiting/doing/done/failed；able 表示跑模型的机器会接活 |
| `POST /jobs/next`、`POST /jobs/{id}/done`、`/release` | 跑模型的机器用：取一件（没做完一直是同一件）；交结果（result、model）；没做成（why），两次就停 |
| `POST /vault/list`、`/vault/read`、`/vault/alike` | 存文件的机器用：清单（known 是上次的 mark，没变只回 same）；取正文（want 最多 100 个，没装下的在 more）；交回哪两份相近（pairs） |
| `POST /asks/next`、`POST /asks/{id}/step`、`/release`、`/answer` | 跑模型的机器用：取一个问题（vault=1，返回 question、rooms、before 和 turn，后面几步都要带上 turn）；报进度和用到了哪几份（did，返回还能不能再查 more）；放回去；交回答（answer、model），again 表示用到的内容刚改了谁能看，要重来。放久了又给了别人的，原来那个再交不收 |
| `POST /attachments`、`POST /attachments/{id}/bytes?at=N` | 传附件：先报 name、size，返回 id、got、chunk；再一块块传（`application/octet-stream`，一块最多 96 KB），位置对不上返回 409 和 got，从 got 接着传 |
| `GET /attachments/{id}`、`GET /attachments/{id}/bytes?at=N`、`POST /attachments/{id}/want` | 状态；取一块（响应头 `X-Size` 是总大小）；原件不在网站时请机器送回来，返回 here、keeper（机器在不在） |
| `DELETE /attachments/{id}`、`POST /attachments/{id}/restore`、`POST /tasks/{id}/attachments` | 删掉、恢复；给已有的任务补附件（ids）。`POST /tasks` 和 `/pieces` 也收 `attachments`（编号列表） |
| `POST /keeper/next`、`GET/POST /keeper/{id}/bytes`、`POST /keeper/{id}/stored`、`/gone` | 存文件的机器用：问有什么要取、要送、要删（room 是还能放多少字节，without 是现在找不到原件、先跳过的编号）；取和送；收齐了；删掉了 |
| `POST /filing/next`、`POST /filing/{id}/text`、`/done`、`/release` | 整理附件用：取一个，own 是直接放进资料库的原件，rules 是要先在机器上去掉的写法；交摘录 text 和全文字数 total，返回 messages、tools；交 title、folder、summary、points，返回 doc_id；放回去 |
| `POST /tasks/{id}/clap` | 鼓掌 |
| `GET /news` | 新动静；`after` 填上次的 `cursor`，返回 items（寄合）、notices（任务、到期、手帳）和新的 cursor |
| `GET /inbox` | 只有寄合未读，给 0.2 及以前的命令行用 |
| `GET /talk`、`POST /talk` | 话题列表（q、task_id、mine、limit、offset）；开话题：title、body，可选 task_id、to |
| `GET /talk/{id}` | 话题和帖子；`after`/`limit` 分页，`unread=1` 只取未读；返回的帖子标为已读 |
| `POST /talk/{id}/posts` | 回复：body，可选 to |
| `POST /logout` | 撤销当前命令行会话 |

这些接口调用现有业务服务，不改变任务角色、归属或发奖条件。身份相关失败通常为 401/403，业务拒绝为 400，未找到为 404，请求过大为 413，暂时不可用为 503；错误正文统一使用上面的 JSON 结构。
