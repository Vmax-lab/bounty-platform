# Mission 命令行与 AI

`mission` 使用站点的 `/api/v1` JSON 接口，复用网页的任务服务和业务角色。CLI 不直接访问 SQLite，不需要 GPU 平台凭据，也不能绕过验收权限。需要同时部署包含这些接口的服务端；旧版本服务端不能仅靠安装 CLI 获得新接口。

## 安装

需要 Python 3.10 或更新版本。CLI 本身只使用标准库，不安装 Flask 或服务器依赖。

```bash
pipx install git+https://github.com/Vmax-lab/bounty-platform.git
mission --version
```

也可在克隆的仓库里用虚拟环境执行 `python -m pip install .`，或直接运行 `python mission_cli.py`。Windows 使用对应虚拟环境的 `Scripts\python.exe`；下列命令除 shell 的多行语法外相同。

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
和 mission_cli.py 的 VERSION。仅改网页时无需增加 CLI 版本。

## 登录与撤销

```bash
mission --server https://mission.example.test login
mission me
mission logout
```

`login` 打开站点 `/cli`。先通过正常网页登录，再点击「生成一份命令行访问凭据」，将其粘贴到终端的隐藏输入提示处。首次登录完成后如网页跳回首页，回到原授权页刷新即可。`--no-browser` 可以只显示地址。

这是独立的命令行会话，`logout` 撤销它，不退出浏览器。生产会话沿用独立身份服务的有效期、应用授权、停用和密码变更规则；身份视图不可用时不会回退到本地密码。旧共享 cookie 接入模式不新增 CLI 登录能力，需先按现有流程配置独立 OIDC。本地演示账号也可在网页生成凭据，有效期 7 天，可单独撤销。

不要把访问凭据写进命令参数、截图、PR 或对话。非交互环境可从受保护的标准输入传入：

```bash
mission --server https://mission.example.test login --token-stdin < /private/mission-token.txt
```

本地默认配置为 `~/.config/mission/config.json`，按站点分别保存凭据；Linux/macOS 文件权限为 0600。Windows 请放在只有本人可访问的用户目录。可用 `--config` 或 `MISSION_CONFIG` 指定其他文件。无状态脚本也可通过秘密注入设置 `MISSION_SERVER`、`MISSION_TOKEN`，不必执行 `login`；不要在共享 shell 历史中粘贴令牌。

CLI 只向指定站点发送凭据，不跟随 HTTP 重定向；远程地址必须是 HTTPS。本机开发可使用 `http://127.0.0.1:5080`。服务器地址优先级：`--server`、`MISSION_SERVER`、配置文件。

## 查询和处理任务

```bash
mission members
mission tags
mission mine
mission task list --status open --tag 代码 --limit 20
mission task list --kind team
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

`members` 返回已进入 Mission 的成员及本地业务编号，不读取身份目录里的所有账号。使用返回的编号指定成员，不猜测用户名对应的 ID。列表通过 `limit`/`offset` 分页，JSON 中 `next_offset` 为下一页起点；历史通过 `after` 分页，`next_after` 为空表示结束。任务详情只附最近 50 条历史，完整历史用 `task events` 获取。

状态为 `open`、`active`、`review`、`done`。任务类型为 `solo` 或 `team`。查询还支持 `--q`、`--project`、`--owner-id`、`--assignee-id`、`--parent-id`。列表默认不含大任务拆出来的分工；用 `--parent-id` 列某个大任务的分工，按 `--owner-id`、`--assignee-id` 查时分工照常列出。

定时检查项目时，先用 `mission activity --project 项目名 --json`。每页最多 100 条，按 `next_offset` 翻完，成功后再保存各项进度。首次可用作基线，此后按任务或话题编号分别比较 `last_id`，有变化再读详情。任务（`solo`、`team`）返回最新事件编号，无事件为 0；寄合（`topic`）返回最新帖子编号。两类编号独立。分工的 `parent_id` 是大任务编号，话题的则是关联任务编号。

范围包括当前可见的项目任务（含归档，不含回收站）、按大任务归属的分工、关联话题，以及标题含项目名的未关联话题。查询不改变已读状态。结果是当前快照，无法回放期间已删除或已失去访问权的内容。旧版服务端或命令行需升级后使用。

## 发布和多人协作

```bash
mission task create --title '准备组会例题' --description '整理三道图论题' \
  --requirements '文档链接与题解' --tag 讲解 --deadline '2027-01-20T18:00:00+08:00'
mission task create --input task.json --assignee 2
mission task create --input task.json --kind team --member 2 --member 3 --team-size 4 --join-self
mission task create --input task.json --member 2 --member 3      # 小任务，指定两个人一起做
mission task join 15
mission task leave 15
mission task split 15 --title '准备例题' --tag 讲解 --kind standard-normal --place desk --body '三道图论题'
mission task accept 15 --credit 2 --credit 3
mission task phase 15 --deadline '2027-02-20T18:00:00+08:00' --body '第一期辛苦了'
mission task close 15 --body '都做完了，辛苦'                   # 大任务整个做完，一步收尾发勋章
mission task clap 15
mission task edit 15 --title '准备第二场例题' --tag 讲解
mission task edit 15 --brief '挑三道图论题，写好讲解稿' --place desk   # 页面上先显示的那一句，和在哪做
mission task create --input task.json --viewer 3 --viewer 5     # 私密任务：只有自己、3、5 和来做的人看得到
mission task edit 15 --viewer 3                                 # 换成只有 3 看得到；改成所有人可见用 --public
mission task delete 15                                          # 移入回收站，7 天内可在网页恢复
```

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

默认发布小任务，分量 `standard`、紧急程度 `normal`；分量还可选 `light`、`major`，紧急程度还可选 `urgent`。`--input -` 从标准输入读取 JSON，显式命令参数覆盖文件中同名字段。截止时间必须包含时区，避免 AI 将本地时间当成服务器时间；支持 `Z`。示例日期按实际任务调整。

`brief` 是给人看的一句话，页面上先显示它：小任务和分工 40 字以内，说要做什么、做完是什么样；大任务 80 字以内，说这件事是干嘛的、现在缺什么。不带编号、代码名和路径。标题不超过 30 字时可以不写，超过就必须写。`place` 可选 `onsite`（要到现场）或 `desk`（在电脑前）。`description` 可以不填，背景、链接和细节放在这里。用命令行发的评论收在任务页的「工作记录」里，和大家在网页上的讨论分开。

`private` 为 `true` 时是私密任务：只有发布者、`viewers` 里的成员编号和在做的人看得到，其他人的列表、搜索、寄合、手帳和命令行里都没有它。只写 `viewers` 也算私密；都不写就是所有人可见。分工跟着大任务走，不能单独设。修改时 `viewers` 会换掉原来的名单；改成公开后，之前的讨论和成果也会公开。查询看不到的任务，和任务不存在一样返回 404。和私密任务有关的话题、手帳和待办，用 `--task` 挂到它上面，就会一起隐藏。

小任务不限人数：`claim` 和 `join` 都是加入，有人在做也能加入；在做的人都能提交、`leave` 退出；验收时可用 `--credit` 选发给谁，未传时发给所有在做的人。`--team-size` 只对大任务有效。发布时用 `--member` 指定一个或几个人（旧的 `--assignee` 也当作指定一个人），不能指定自己；发布者想参与用 `--join-self`。`--assignee-id` 查询某人在做的任务。分工的 `--kind` 为勋章类型，例如 `light-normal`、`major-urgent`；不是任务类型。`phase` 给大任务收一期：现在就发勋章，并开出下一期，成员和没做完的分工转过去；返回的是下一期任务。`edit` 只改标题、那一句话、在哪做、说明、交付要求、项目、标签和谁能看到，`--tag` 会换掉原来的标签。修改和删除只有发布者能做。没有转派或管理员操作。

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
| `comment`、`claim`、`join`、`leave`、`delete`、`restore` | 留言、接下、加入、退出、移进回收站、恢复 | 一起做的人、验收的人 |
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

```bash
mission work                             # 这周每个人做了几份贡献、拿了哪些勋章、手上还有几件
mission work --period month              # week（默认）、month、term、all
mission work --user 5 --period term      # 一个人的每一笔，和每枚勋章的来源
```

`--json` 时，一个人的结果里 `medals[].sources` 是拼成这枚勋章的五份小贡献，`whole` 为真表示做完整个任务得的；`entries` 是最近 200 笔，`entries_total` 是总数。看不到的私密任务标题写成「私密任务」，`task_id` 为空。命令行的周和月按 UTC 算，网页按各自当地时间算。

## 资料库和任务上下文

放协作要用的资料，所有成员和他们的 AI 都能读、能改。写法不限，文件夹和双链照 Obsidian 的来。个人笔记、草稿和原始日志留在自己电脑上。

```bash
mission context 28                               # 读：这件事和它所属大任务的上下文、项目有哪些资料
mission context 28 --body-file 现状.md            # 第一次写；以后改要带 --rev <读到的版本>
mission doc list --project 仓库盘点 --q 托盘
mission doc show 12                              # 加 --rev 3 看旧版
mission doc put --project 仓库盘点 --title 托盘尺寸 --body-file 尺寸.md    # 加 --folder 放进文件夹
mission doc put --id 12 --rev 4 --body-file 尺寸.md   # 改：说清是在第几版上改的
mission doc shelve 12 | restore 12               # 收起来和放回来，不删
```

- `[[名字]]`、`[[文件夹/名字|别名]]` 和指向别的笔记的相对链接，在网页上能点；每篇下面列出哪些资料提到它。重名时同一个项目、同一个文件夹的优先，分不清就只显示名字。图片不上传。
- 正文最多 20000 字；`task show` 会一起带上下文和资料目录。
- 改的时候版本对不上会被拒绝：先读最新的，把改动并进去再传，免得两个 AI 互相盖掉。旧版留最近 30 份。
- 像密码、密钥、私钥和公网地址的行会被拒收，只告诉你第几行。这个检查拦不全，上传前自己也要看一遍。局域网地址可以写。
- 任务上下文的可见范围和任务一样；项目资料所有成员都能看。收一期时上下文抄到下一期，任务彻底删除时一起删。

### 和 Obsidian 对上

```bash
mission doc sync ~/obsidian/仓库盘点 --skip 日志      # 先列出会动哪些，什么都不动
mission doc sync ~/obsidian/仓库盘点 --skip 日志 --yes  # 看过没问题再真的动
mission doc sync --yes                             # 以后：把记住的文件夹都对一遍
```

- 一个文件夹对一个项目，默认用文件夹的名字，`--project` 可以另写。本地改的传上去，队友改的拿回来，子文件夹照原样。
- 不想传的：`--skip` 写名字，或在笔记开头的属性里写 `share: false`。空的、太长的、有密码或公网地址的不传，会说明原因。上传前先在本机查。
- 两边都改过的不动，会告诉你怎么看线上那一版；并好后加 `--mine` 用本地的，线上的旧版还能找回。本地删掉的只提醒，不收线上的。
- 对应关系记在 `~/.config/mission/library.json`，不往笔记里写东西。`--forget` 不再对这个文件夹。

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

图书管理员自己查：一个问题换几种说法搜，读原文，顺着链接往下翻，最多查 10 轮。能查的有资料、任务（连同上下文、成果和进展）、手帳和寄合。写了 `--project` 就先看这个项目，别的项目里很相关的也会带上；哪些项目有关，从互相的链接、提到的名字和内容看出来，不用登记。每条结论写出处，说法有新旧时以新的为准，查不到就直说，并指出可以问谁。它只读，什么都不改。

问题和回答所有成员都能看，所以私密任务和只自己看的手帳不会给它。它也会看错，要紧的事点开出处核对。

### 接上自己的模型

图书管理员是网站自带的，不占成员账号，凭一把专用钥匙干活。先在自己电脑上生成钥匙：

```bash
mission librarian-key --out librarian.key    # 存进文件，不显示；再生成一把，旧的马上失效
```

把这个文件放到有模型的那台机器上，运行下面这条，它就上岗。那台机器不用登录：

```bash
mission --server https://mission.example.test librarian --key-file librarian.key \
  --llm http://127.0.0.1:8080/v1 --model qwen
```

要让它按意思找，再加一个小的向量模型：

```bash
mission --server https://mission.example.test librarian --key-file librarian.key \
  --llm http://127.0.0.1:8080/v1 --model qwen \
  --embed http://127.0.0.1:8081/v1 --embed-model qwen3-embedding
```

- 大家各写各的，同一件事说法不同、也没有互相链接。有了向量模型，搜的时候两种说法都找得到，资料页上还会自动列出「内容相近的」资料、任务、手帳和寄合，只当线索，不一定有关。
- 它闲着的时候把新写的和改过的内容一批批算好，有人提问就先让开。Mission 只存每段文字的编码，不改正文。私密任务和只自己看的手帳不算。
- 向量接口用 OpenAI 兼容的 `/embeddings`（llama.cpp 加 `--embeddings --pooling last`）。试过 Qwen3-Embedding-0.6B，模型约 640 MB，显存不到 3 GB。换 `--embed-model` 会全部重算，所以几台机器要用同一个。向量模型没开或者坏了，照旧按字搜。

### 存附件、整理附件

附件由保管员取来存好。它不用显卡，和图书管理员用同一把钥匙，两个分开跑：显卡让出去、图书管理员停了，附件照样能存能取。

```bash
mission --server https://mission.example.test keeper --key-file librarian.key --dir ~/mission-files
```

图书管理员那条命令再加上 `--files ~/mission-files`（和 `--dir` 写同一个文件夹），就会顺手整理附件：先答问题，再整理附件，最后才算编码。

- 刚取来的在 `暂存/`，整理完挪到 `归档/<项目>/<文件夹>/`；没有文字的和像有密码的不整理，直接放进 `归档/<项目>/`。文件名前面是附件编号，别改，找的时候靠它。要备份就备份整个文件夹。
- 磁盘剩不到 5 GB 就先不取，清出地方会接着取。断了从已有的大小接着传，大小对上了网站才删自己那份。
- 一个文件夹只给一个网站用，同时只能跑一个保管员，靠里面的 `.网站` 认。换了网站或数据库就换个空文件夹。编号一样、名字或大小对不上的旧文件挪到 `对不上/`，不删。
- 有人要下载而这里没找到原件时，网站只标「没找到」。硬盘挂回来以后，再点一次下载就会送。
- 附件只存放和抽文字，不执行。抽文字时限制解压大小，读不了的当没有文字。`pdftotext` 没装，PDF 就只存原件。
- 模型只写标题、文件夹、摘要和要点；写错了让它重来一次，还不行就放回去，最多试三次。模型没开或正在加载时先不取，不算次数。
- `--interval` 是多久看一次，默认 10 秒；`--once` 只看一次就退出。
- 没装 pipx 的机器，把 `mission_cli.py`、`mission_keeper.py`、`mission_librarian.py` 拷到同一个文件夹，用 `python3 mission_cli.py keeper …` 也能跑。

### 其他要知道的

- 规矩、工具和权限都在 Mission 里，这条命令只在网站和模型之间转手，也不执行模型说的命令；本机文件只读 `--files` 指的那个文件夹。网站更新了，它不用跟着更新；换模型只改这条命令。
- 机器主动来取问题，Mission 不连这台机器，也不需要对外开端口。
- 模型接口用 OpenAI 兼容的 `/chat/completions`，要支持工具调用（llama.cpp 加 `--jinja`，vLLM 和 SGLang 要打开对应的工具解析）。
- `--llm` 只收本机地址；模型在别的机器上要加 `--remote-llm`，资料会发过去。
- `--budget` 是一次对话最多多少字，默认 90000，超过就先收起最早查到的；`--think` 让模型先想再答；`--interval` 是没有问题时多久看一次，默认 10 秒；`--once` 处理一个就退出。
- 模型出错时问题马上放回去重排，10 分钟没动静也会放回去，最多试三次。
- 钥匙只能取问题、查大家都能看的内容、交回答，和存取、整理附件，别的接口都用不了；成员自己的登录也不能替它交回答。钥匙不要贴进对话或寄合，丢了就重新生成一把。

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
| `GET /tasks` | 分页查询，参数见 CLI list |
| `GET/POST /notes`、`POST /notes/{id}/solve` | 手帳记录：查（user_id、limit、before）、记一笔（body、kind、task_id、private、effort）、标成解决 |
| `GET /team` | 卡住的问题和每个人在做的事（scope=crew 只看一起做任务的人） |
| `GET/POST /todos`、`POST /todos/{id}` | 自己的待办：列、加（title、task_id、private）、改状态（todo、doing、done、dropped） |
| `GET /tasks/{id}`、`/tasks/{id}/events` | 详情和交付历史 |
| `POST /tasks` | 发布；字段见上面的 JSON，支持 assignee、members、team_size、join_self、private、viewers |
| `PATCH /tasks/{id}` | 发布者修改 title、brief、place、description、requirements、project、tags、private、viewers，只传要改的 |
| `POST /tasks/{id}/actions` | `action` 为 claim/join/leave/submit/accept/return/comment，正文为 body，发奖名单为 credit，submit 可带一起做的人 people |
| `POST /tasks/{id}/deliveries` | 交阶段成果：body，可选 people；返回任务和 reward |
| `POST /tasks/{id}/phase` | 大任务收一期：deadline，可选 body、credit；返回下一期任务 |
| `POST /tasks/{id}/close` | 大任务收尾：可选 body、credit；返回完成后的任务 |
| `GET /wrapup` | 该收尾的事：`wrap`（原因和命令）、`open`（手上几件） |
| `GET /work` | 工作量：period 为 week/month/term/all，可选 user_id 看一个人的每一笔和勋章来源 |
| `POST /tasks/{id}/extensions/{move}` | move 为 ask/approve/reject/push，字段 deadline、body |
| `POST /tasks/{id}/pieces` | 拆分工：title、note、tag、kind，可选 brief、place、deadline |
| `GET/POST /docs` | 资料：查（project、q、task_id、shelved）；保存：body，新写带 project、title（可选 folder）或 task_id，改带 id、rev |
| `GET /docs/{id}`、`POST /docs/{id}/shelve` | 读一篇和它的旧版列表（rev 看旧版）；收起来或放回来（away） |
| `GET /docs/rules` | 上传前在本机检查用的规则：字数上限、像密码和公网地址的写法 |
| `GET/POST /asks`、`GET /asks/{id}` | 问图书管理员：question，可选 project、after（接着哪一问）；返回状态 waiting/doing/done/failed、查过什么 trail 和出处 sources |
| `POST /docs/index` | 跑向量模型的机器用：交回算好的编码 done，返回下一批段落 pieces 和还剩几段 left |
| `POST /asks/next`、`POST /asks/{id}/step`、`/release`、`/answer` | 跑模型的机器用：取一个问题（返回 messages、tools）；替它查（calls，返回 results 和还能不能再查 more）；放回去；交回答（answer、model） |
| `POST /attachments`、`POST /attachments/{id}/bytes?at=N` | 传附件：先报 name、size，返回 id、got、chunk；再一块块传（`application/octet-stream`，一块最多 96 KB），位置对不上返回 409 和 got，从 got 接着传 |
| `GET /attachments/{id}`、`GET /attachments/{id}/bytes?at=N`、`POST /attachments/{id}/want` | 状态；取一块（响应头 `X-Size` 是总大小）；原件不在网站时请机器送回来，返回 here、keeper（机器在不在） |
| `DELETE /attachments/{id}`、`POST /attachments/{id}/restore`、`POST /tasks/{id}/attachments` | 删掉、恢复；给已有的任务补附件（ids）。`POST /tasks` 和 `/pieces` 也收 `attachments`（编号列表） |
| `POST /keeper/next`、`GET/POST /keeper/{id}/bytes`、`POST /keeper/{id}/stored`、`/gone` | 存文件的机器用：问有什么要取、要送、要删（room 是还能放多少字节）；取和送；收齐了；删掉了 |
| `POST /filing/next`、`POST /filing/{id}/text`、`/done`、`/release` | 整理附件用：取一个；交摘录 text 和全文字数 total，返回 messages、tools；交 title、folder、summary、points，返回 doc_id；放回去 |
| `POST /tasks/{id}/clap` | 鼓掌 |
| `GET /news` | 新动静；`after` 填上次的 `cursor`，返回 items（寄合）、notices（任务、到期、手帳）和新的 cursor |
| `GET /inbox` | 只有寄合未读，给 0.2 及以前的命令行用 |
| `GET /talk`、`POST /talk` | 话题列表（q、task_id、mine、limit、offset）；开话题：title、body，可选 task_id、to |
| `GET /talk/{id}` | 话题和帖子；`after`/`limit` 分页，`unread=1` 只取未读；返回的帖子标为已读 |
| `POST /talk/{id}/posts` | 回复：body，可选 to |
| `POST /logout` | 撤销当前命令行会话 |

这些接口调用现有业务服务，不改变任务角色、归属或发奖条件。身份相关失败通常为 401/403，业务拒绝为 400，未找到为 404，请求过大为 413，暂时不可用为 503；错误正文统一使用上面的 JSON 结构。
