# mission 生产部署

命令行/API 随应用镜像一同发布，客户端单独安装，见 [CLI 文档](../docs/CLI.md)。正式身份配置不变；命令行会话仍通过现有身份视图检查停用、应用撤权和密码变更。应用更新后 `/cli` 才能生成凭据，旧版服务端不支持这些接口。本地演示会新增 `cli_local_sessions` 表；生产 OIDC 模式复用现有会话表，不创建本地凭据后门。

生产使用 `wsgi:create_cloud_app()`、Gunicorn 和 HTTPS 反向代理。正式站通过独立身份服务 OIDC/PKCE 登录，读取无密码身份视图，并保存 Mission 自己的本域会话；不与计算平台共享父域 cookie，不读取其业务库、不调用其业务 API。身份接入复用固定版本的 `team-accounts` 包。

公共包来自 [STARGATE 的 accounts 目录](https://github.com/Jarv1sP/stargate/tree/main/accounts)，实际构建版本以 `requirements-cloud.txt` 固定提交为准。身份服务及视图由其维护者配置；日常业务发布保留已有身份配置，不重复提取或迁移账号。

## 任务管理员

在 Mission 数据目录中，与 `dingtalk.json` 同级放可选的 `admins.json`。使用运行应用的账号持有的普通文件，权限 `0600`，上限 16 KiB。内容为统一账号编号组成的 JSON 字符串数组。每项用统一账号的原始编号，不填姓名、登录名或 Mission 成员编号。空数组 `[]` 表示不设管理员。名单仅在服务器维护，不提交到仓库。

用同目录的临时文件写好并设好权限，再原子替换。下次请求生效。文件缺失、不可读、权限错误、符号链接或格式错误时整份停用，发布人原有权限保留。仍须通过统一登录和应用授权。名单只放宽可见任务的归档、取消归档、移入回收站和恢复。移除名单或改回空数组即可停用，历史动态保留。

## 自动发布与回退

`mission-ci` 在 PR 和 push 上运行测试、差异检查与离线镜像构建。只有本仓库 main 的 push 在
`test-and-build` 成功后才能进入 `production`。部署任务下载同一次运行的 `mission-<完整提交号>`
（保留 14 天），核对 revision 与 main 当前提交，优先通过专用 SSH 强制命令的标准输入发送本次制品的短期下载地址。
主机只访问允许的 GitHub 制品存储地址，不跟随重定向，只取 revision 与镜像。
不会在 VPS 保存下载地址或 GitHub token。下载超时或不可用时回退到 SSH 直传镜像。
提交不符、镜像不符、数据库或服务检查失败均不会触发第二次切换。
不在 VPS 构建，不传应用源码、Compose 配置或待执行脚本。合并提交消息含「【手动】」时跳过上线。
GitHub 串行运行部署，不中断正在切换的实例。只重跑失败的部署任务可复用未过期的同一制品。
如果已有更新的 main，旧任务跳过，不用重跑旧任务做降级。

一次性接入由维护者在生产主机上完成。保留现有 `/opt/bounty-platform` 的 Compose、环境、
业务库、身份视图和反向代理网络。要求 Docker Compose 支持 `!override`，现役镜像标记为
`bounty-platform:<完整提交号>`。以 root 安装本仓库 `deploy/release.py` 为
`/opt/bounty-platform/release.py`，仅 root 可写。以后改入口要单独审核安装。
为 Mission 单独生成发布身份，在 root 的 authorized_keys 追加如下受限条目。

```text
restrict,command="/usr/bin/python3 -I -B /opt/bounty-platform/release.py" ssh-ed25519 PUBLIC_KEY
```

GitHub 的 production 环境只允许 main 分支，不允许同名标签。环境 secrets 使用
`DEPLOY_HOST`、`DEPLOY_KNOWN_HOSTS` 和 `DEPLOY_SSH_KEY`，主机记录从已验证运维通路取得。
不复用运维身份或其它应用的密钥。SSH 命令参数为提交号和镜像压缩字节数，直取制品时追加 fetch。接收上限 256 MiB。
入口使用 `.mission-release.lock`，无交互 shell 和转发。运行日志和备份仅保存在服务器的
`releases/<UTC时间>-<提交前12位>/`。GitHub 显示部署结果，排错到对应目录查看 `deployment.log`。

切换前检查可用内存至少 200 MiB 且 swap 没有持续增长。旧站运行时先接收并载入镜像。
维护窗口停旧，使用 SQLite 在线备份接口保存一致的 `bounty.sqlite3`，验完整性、外键和
任务、勋章数，保存旧版 Compose、环境文件和原镜像。新站独占业务库，在独立且可出站的
Docker 网络内检查实际镜像、数据库升级、业务计数、健康与登录跳转。通过后仅用正式 Compose
配置重建 web，确保重启时也使用正式代理网络。核对镜像、当前网络和启动网络，等新实例的
健康与登录跳转检查通过，再检查公网健康。切换期间会短暂不可用，不重放请求。登录后的页面由 CI 使用临时用户
和临时库检查，真实登录验收需使用正常的 OIDC 登录，不在正式库创建演示内容。

隔离启动或迁移检查失败时，先按编号停稳候选，确认始终隔离且未换实例。若正式重建命令
明确失败，还须确认从隔离健康检查通过起业务库未被替换，SQLite 未检测到新提交。
重建超时、容器状态不明、发现新写入或可能已有公网请求时，保留当前库和回退材料，禁止用旧备份覆盖。

健康探针可能启动通知后台。自动回库前，按任务号、通知类型和事件号核对任务通知，按日期核对早报。
与本次备份相比，只要有新增发送尝试，包括回执未知或已排回队列，就保留当前库和备份，停止自动回退。
维护者先核对发布日志和发送记录，勿直接回库或重发。没有新增尝试且满足上述回退条件时，
恢复本次备份和旧配置，再拉起旧镜像。

重试同一版本时只复查正式配置、镜像、网络、应用就绪、公网健康和数据库，不重复切换。
若仍在检查网络或启动网络指向已删除的检查网络，重试会报错。维护者须先核对当前库，再按
正式配置恢复服务。日志中如有检查网络清理失败的提示，先确认已无容器依赖该网络。
身份、GPU 平台和节点均不参与。日常备份定时器不处理这里的回退资料，维护者按需要保留最近可用的回退版本。

## 每日业务备份与恢复

`bounty-backup.timer` 每天 04:15 UTC 起随机延迟最多 5 分钟，由 `bounty-backup.service` 运行
`/usr/bin/python3 /opt/bounty-platform/backup.py`。维护者单独更新宿主机的脚本。手动调用仍可用
`--root <根目录>` 指定包含 `data/` 和 `backups/` 的目录，默认是 `/opt/bounty-platform`。

- 脚本使用 `umask 077`，独占锁定 `backups/` 后在其中的 `.bounty-backup.tmp/` 写入 SQLite 在线副本。
  通过 `integrity_check`、关闭数据库并复制好 `secret.key` 后，才在同一目录内原子改名为 UTC 时间戳，
  例如 `20250131T041500123456Z`。公布前失败会非零退出，已有备份不动。
- 同时运行的第二份命令拿不到锁会退出。进程被强制终止后，系统释放锁，下次持锁运行会清理这个固定的临时目录。
  临时位置若是链接或含预期文件之外的内容，脚本保留现场并报错，先核对来源再处理。
- 按时间戳保留最近 30 份完整备份。旧版目录无需迁移。正式目录中应只有非空普通文件
  `bounty.sqlite3` 和 `secret.key`，历史库还需通过只读 `quick_check`。残缺目录、非备份项和符号链接不占名额，也不会被轮转删除。
  `mission-release-*` 发布回退目录也不占每日备份名额，轮转时不会删除。
- 公布后标准输出立即打印最终目录。若随后删除旧副本失败，新备份仍保留，命令非零退出。
  从 `journalctl -u bounty-backup.service` 查看 `rotation failed` 和具体原因，排除问题后下次成功备份会再轮转。

从安装脚本所在目录只读列出可选恢复点，第一行是最新的一份。不要直接按目录总数或修改时间选取。

```sh
python3 -B - <<'PY'
from pathlib import Path
from backup import is_complete
for path in sorted(Path('backups').iterdir(), reverse=True):
    if is_complete(path):
        print(path)
PY
```

恢复时先将同一份里的两个文件复制到新的隔离目录，检查副本的 `PRAGMA integrity_check` 并重读预期任务记录。
不要把旧库直接覆盖到正在使用的目录。此备份不含附件原件、身份服务数据或发布回退资料。

## 升级到 0.7.0（团队的库）

1. 照常发布。启动时自动补上：资料能不能全员看、点了谁、主负责人名单、正文里的链接。任务和资料两张表会照原样重建一次，
   只为了删掉以后编号不再给别的内容用；原来的编号和内容不变。重复启动没关系，第一次资料多时多等几秒。升级前的资料和问答都还是全员能看。
2. 定主负责人。他们看得到资料库里只给主负责人的全部资料，也能换图书管理员的钥匙；没定之前，钥匙换不了。
   TA 要先登录过一次网站，名字写网页上显示的那个（来自统一账号）：

   ```sh
   docker exec bounty-platform python manage.py leads 阿青 小满   # 整份换掉；有重名时写编号，例如 '#3'
   docker exec bounty-platform python manage.py leads             # 看现在是谁
   ```

   之后名单里的人在网页或命令行里自己改，不用再上服务器。名单改成别人、里面没有自己也可以，但不能清空。
3. 更新存文件的机器上的 `mission`，再重启 `keeper` 和 `librarian`。没更新的取不到问题，会看到「太旧，请先更新」，
   问题留在队里，不算试过。原来的钥匙照旧能用。

## 升级到 0.10.0（闲着时自己整理）

照常发布，启动时自动添上几列和两张表，原来的内容不动，重复启动没关系。再更新存文件的机器上的 `mission`，重启 `keeper` 和
`librarian`，它空下来就开始整理；不想让它整理，启动时加 `--no-tidy`。机器没更新时，提问和整理附件照旧，只是不整理长的。

退回 0.9.0 或更早的版本时，整理出来的几篇变成只有主负责人和原文作者看得到，原文照旧；资料库的原件不会被清掉，但是传的人在网页上打开带原件的那篇会报错，
升回来就好。那段时间里有人改过、收起来过的几篇，升回来启动时会认出来，以后不再自动更新。有两种旧代码会多给人看：从私密任务的附件拆出来的，主负责人会看到；私密项目里、写原文的人已经不在名单上的，那个人会看到。
退之前先停站、备份，再把这些拿掉（升回来以后会重新整理）：

```sql
PRAGMA foreign_keys=ON;
BEGIN;
CREATE TEMP TABLE base AS SELECT a.doc_id id FROM attachments a JOIN tasks t ON t.id=a.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id) WHERE r.private=1 AND a.doc_id IS NOT NULL
  UNION SELECT id FROM docs d WHERE by_project=1 AND NOT EXISTS (SELECT 1 FROM project_people p WHERE p.user_id=d.user_id AND p.project=d.project COLLATE NOCASE);
CREATE TEMP TABLE split AS SELECT doc_id id FROM doc_sources WHERE source_id IN (SELECT id FROM base);
DELETE FROM doc_revs WHERE doc_id IN (SELECT id FROM split);
DELETE FROM docs WHERE id IN (SELECT id FROM split);
DELETE FROM doc_guides WHERE doc_id IN (SELECT id FROM base);
COMMIT;
```

退到更早的版本，照下面那一节做。

## 升级到 0.9.0（私密项目、笔记跟着任务走）

照常发布。启动时补上两张表（`projects`、`project_people`）和任务、资料上各一列，记下每个项目最早发大任务的人；原来谁能看一样都不变，重复启动没关系。
存文件的机器和成员电脑上的 `mission` 不更新也能用，只是不会在做任务时自动带上笔记；往私密项目里新写的笔记也可能停下来问给谁看，更新后就好了。

退回 0.8.0 不会放出内容：私密项目里的任务和资料在旧版里仍然是「私密」和「只给部分人」。但是旧版里新发到这个项目的任务和资料会是公开的，
再升上来时要在项目页重新保存一次，把它们一起收进去。

## 不能直接退回旧版

旧代码打得开新库，但不认识「只给主负责人」，会把这些资料和用到它们的问答给所有成员看；更早的、没有附件功能的版本，
还会把私密任务的附件整理出来的资料放出来。恢复访问前的失败按上文「自动发布与回退」处理。
恢复访问之后尽量往前修。一定要退，先停站，查有没有这样的内容：

```sql
SELECT id FROM docs WHERE closed=1;
SELECT DISTINCT a.id FROM asks a, json_tree('[' || a.trail || ',' || a.sources || ']') j   -- 用到过这些资料的问答
WHERE j.type='array' AND json_extract(j.value,'$[0]')='doc'
  AND NOT EXISTS (SELECT 1 FROM docs d WHERE d.id=json_extract(j.value,'$[1]') AND d.closed=0);
SELECT a.doc_id FROM attachments a JOIN tasks t ON t.id=a.task_id JOIN tasks r ON r.id=COALESCE(t.parent_id,t.id)
WHERE a.doc_id IS NOT NULL AND (r.private=1 OR t.deleted_at IS NOT NULL);   -- 只有退到没有附件功能的版本才要看
```

三条都是空的可以直接退。有内容就先备份整个库并单独留好，再从要给旧版用的那份里拿掉它们，然后才恢复访问：

```sql
PRAGMA foreign_keys=ON;
BEGIN;
CREATE TEMP TABLE shut AS SELECT id FROM docs WHERE closed=1;   -- 退到没有附件功能的版本时，把上面第三条的也加进来
CREATE TEMP TABLE hide AS SELECT DISTINCT a.id FROM asks a, json_tree('[' || a.trail || ',' || a.sources || ']') j
 WHERE j.type='array' AND json_extract(j.value,'$[0]')='doc' AND NOT EXISTS (SELECT 1 FROM docs d WHERE d.id=json_extract(j.value,'$[1]') AND d.closed=0);
DELETE FROM doc_revs WHERE doc_id IN (SELECT id FROM shut);
DELETE FROM docs WHERE id IN (SELECT id FROM shut);
UPDATE asks SET answer='这条回答先收起来了。',sources='[]',trail='[]' WHERE id IN (SELECT id FROM hide);
COMMIT;
VACUUM;
```

以后升回新版，从那份备份里把拿掉的资料补回来。退回期间存文件的机器和图书管理员先停掉，不然机器上的库会跟着清单变。
新版里超过 20000 字的资料，旧版看得到但改不了。

## CI 离线构建输入

`requirements-cloud.txt` 将公共包固定到审查过的源码提交。准备普通依赖的 Linux wheel，并从该同一提交构建公共包（纯 Python）：

```sh
python -m pip download --only-binary=:all: --platform manylinux2014_x86_64 \
  --python-version 312 --implementation cp --abi cp312 -r requirements.txt gunicorn==26.2.0 -d wheels
python -m pip wheel --no-deps --wheel-dir wheels \
  'git+https://github.com/Jarv1sP/stargate.git@0e883682b4476c27c131f06484b8d08a7fa1e9f3#subdirectory=accounts'
docker build --network=none -t bounty-platform:VERSION .
```

构建时只从 `wheels/` 装包，避免容器联网取源码。开发及认证测试使用 `pip install -r requirements-cloud.txt`；基础本地演示可继续仅安装 `requirements.txt`。

## 运行配置

必需环境：

```text
BOUNTY_DOMAIN=mission.example.test
BOUNTY_DATA_DIR=/data
TEAM_ACCOUNTS_DATABASE=/accounts/identity.sqlite
TEAM_IDENTITY_CONFIG=/identity/mission.json
```

Gunicorn：`gunicorn --bind 0.0.0.0:8080 --workers 1 --threads 2 --preload --worker-tmp-dir /tmp 'wsgi:create_cloud_app()'`。仅给反向代理网络，不向宿主机发布 8080；根文件系统只读，单独挂载 `/data`、`/accounts` 和临时 `/tmp`。身份视图及会话目录只授予现有接入所需的权限，OIDC 客户端配置只读；不要挂载迁移前的密码库。每个容器最多 512 MiB；本应用可沿用 256 MiB/0.5 CPU。

mission 不设管理员。所有已登录成员都能整理标签；任务的发布、认领、提交、验收仍按各自的业务角色执行。统一账号的停用、密码恢复、邀请码及应用权限由独立门户管理；AMAX 管理员不会自动成为门户所有者。

启用 `TEAM_IDENTITY_CONFIG` 后，`TEAM_ACCOUNTS_DATABASE` 指向由独立身份服务发布的无密码视图，不能继续指向迁移前的密码库。视图每 15 秒刷新、60 秒后过期，缺失或过期时拒绝登录，不回退到本地密码。网页通过 OIDC/PKCE 登录，使用本域的 `__Host-mission_session`，忽略旧父域 cookie。客户端配置包含 `origin`、`issuer`、`clientId`、`clientSecret`、`portalOrigin`，只读挂载，不提交仓库。

可选的 `stargateOrigin` 指向 STARGATE 首页所在的 HTTPS 源。留空时，站点切换中的 STARGATE 前往主站 `/account?from=mission#amax`。Emby 和 Tail 分别前往主站 `/account?from=mission#media`、`/account?from=mission#network`。这些入口不授予权限。

账号菜单和「在主站查看」链接只传固定来源 `from=mission`。主站按配置返回 Mission 的 `/resume`。该页只读取本标签页留存的本站阅读位置，登录和权限仍由原页面检查。主站首页链接不带来源，无需新增登录服务回调地址。

网页退出默认（`one_sign_out` 未配置或非布尔 `true`）仅撤销当前 Mission 会话，成功后直接到本站 `/signed-out`，刷新此页不会自动登录；统一登录、其他网站和命令行的会话不受影响。将客户端配置中的 `one_sign_out` 设为布尔 `true` 且当前浏览器会话已在共享库 `web_logins` 登记关联时，网页退出在同一共享事务内结束本次统一登录对应的主站、STARGATE 与 Mission 网页会话并跳转提供方 `end-session`（仅带 `client_id`），其他设备、命令行与正在运行的任务不受影响；未关联旧会话仍仅退出本站。共享库的 `web_logins` 与 `ended_web_logins` 表由主站投影进程建立，表缺失或不可读时拒绝签发未关联登录。

`/healthz` 同时确认业务库和账号视图可读。正式库不导入演示账号或测试任务。业务数据继续独立备份；公共账号库与配套 `.key` 另行一致性备份。独立身份迁移前保存一致性备份，在同一维护窗口将两个应用切换到无密码视图；保持原用户 ID 和任务归属。切换后原密码库只作受限备份，不能再让旧进程写入。

身份视图及会话目录由身份服务维护者先建立；`deploy/compose.yml` 另需设置 `TEAM_ACCOUNTS_DIR`（宿主机目录）、`TEAM_ACCOUNTS_GID`（专用共享组）和 `BOUNTY_PROXY_NETWORK`。日常业务备份仍沿用 `deploy/backup.py` 与 systemd 定时器；身份服务的数据和会话按其维护流程独立备份。

若不设置 `TEAM_IDENTITY_CONFIG`，云端会查找现有账号目录旁的 `mission-identity.json`；其中 `projectionDatabase` 指定独立无密码视图路径。这样可先准备私有配置，再从合并后的 main 启用，避免手工修改运行中容器。配置存在但无效时启动失败。
