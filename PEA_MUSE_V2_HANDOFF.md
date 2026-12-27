# PEA · Muse v2、坚果云交换与封面包交付报告

2026-12-23 · 本机 1.25.0 · 基线分支 pea-assistant-exchange，提交 2ded46d

## 交付与使用

中断时，日常启动目录和 PEA-Muse 仓库的后端、网页与测试源码逐文件一致，仓库工作区干净，现有助手导入仅支持 v1。本次在 PEA-Muse 并行完成三组模块，再合并服务、界面和测试，同步到日常启动目录。沿用本地版本号，未发布更新。主库仍由本地 PEA 管理，助手持有轻量镜像和待处理队列。此次对真实库仅作本机只读核验和导出，所有写入测试都使用隔离档案。

1. 打开日常目录的「娱乐档案.exe」。如已有旧服务，在控制台点「重启」，刷新网页。打开「备份与设置 → 数据与备份」。
2. 仅用文件交换时，「Muse · 助手交换」可导出镜像、预览操作包、下载上次回执。「导出封面包」可直接下载全量 ZIP。此次已在日常目录生成 `cover_pack_20261223_135350_978425.zip`。
3. 开启云交换时，在坚果云网页的安全选项中生成第三方应用密码。在「坚果云同步 → WebDAV 连接设置」填写地址、账号、应用密码和交换文件夹名，点「测试连接」，成功后点「保存同步设置」。地址默认 `https://dav.jianguoyun.com/dav/`，文件夹默认 `PEA-Exchange`。使用第三方应用密码，勿填主密码。测试会检查或创建本地发件目录，读取助手发件目录，配置需单独保存。
4. 点「同步」发布首份镜像并检查新包。助手侧首次写包时创建 `from-assistant/`。多个包可在下拉框中选择，每次点同步预览一个包，核对后确认，取消会保留待办。点「同步封面到坚果云」单独发送缩略图与清单。

## 助手侧接入契约

### 目录、命名和方向

```text
PEA-Exchange/
  from-assistant/
    operation_bundle_<时间戳>_<包短哈希>.json
  from-local/
    mirror_snapshot_<时间戳>.json
    operation_result_<包短哈希>.json
    covers/
      <workId>.jpg
      <workId>_<JPEG短哈希>.jpg
      covers-manifest_<时间戳>.json
```

- 双方直连 WebDAV，使用相同账号和交换根。助手只写 `from-assistant/`，只读 `from-local/`。本地在助手目录仅列目录和 GET 操作包。目录名为单层名称，正式文件只增不改。忽略所有临时名。
- 时间戳统一采用 UTC 的 `YYYYMMDD_HHMMSS_ffffff`，例如 `20261223_135350_978425`。短哈希统一取文件原始字节 SHA-256 小写十六进制的前 12 位。先确定 UTF-8 JSON 的最终字节再计算哈希，包括 BOM、缩进、换行。操作包文件名可兼容 6–64 位十六进制后缀，回执始终按实际文件字节取 12 位。
- 读取最新、可完整解析、`complete: true` 的 v1 镜像，用其 `revision` 原字符串作为新包 `baseRevision`。镜像含作品、系列和每条最多 120 字符的经历摘要，`coverUrl` 仅代表经过校验的公开封面链接。助手按包短哈希匹配回执，按条目索引核对处理状态，使用新镜像刷新本地正式 ID 与资料。
- 上传先 PUT 同目录随机名 `.tmp-<随机>`，再 MOVE 到正式名并带 `Overwrite: F`。MOVE 返回 405 或 501 时，改用 `If-None-Match: *` 条件 PUT。清理只涉及本次临时文件。正式文件冲突时仅 HEAD 核对服务端 SHA-256 元数据，无法确认时保留原件并报告冲突。

### 操作包 v2

顶层严格只有以下四键。整数版本支持 1 或 2，类型固定，来源版本为非空字符串，操作数组 1–500 条。沿用 v1 的 2,000,000 字节上限，文件和服务端 JSON 序列化检查均须通过。示例中的来源版本要替换成最新镜像的实际值。

```json
{
  "protocolVersion": 2,
  "type": "operation_bundle",
  "baseRevision": "<mirror.revision>",
  "operations": [
    {"op":"create_work","clientWorkKey":"cw_book1","work":{"category":"book","title":"示例作品"}},
    {"op":"append_experience","targetClientWorkKey":"cw_book1","date":"2026-12-01","status":"active","content":"开始阅读"},
    {"op":"append_experience","targetClientWorkKey":"cw_book1","date":"2026-12-05","status":"active","content":"读到第三章"},
    {"op":"append_experience","targetClientWorkKey":"cw_book1","date":"2026-12-08","status":"completed","content":"读完"},
    {"op":"set_rating","targetClientWorkKey":"cw_book1","score":8.5}
  ]
}
```

| 操作 | 必需和可选字段 | 解析约定 |
|---|---|---|
| `create_work` | `op`、`work`，v2 可选同层 `clientWorkKey` | 键匹配 `[A-Za-z0-9_-]{1,64}`，区分大小写，限本包。重复键的所有建档和依赖项失败。 |
| `append_experience` | `op`、一个目标、`date`、`status`、`content` | 日期推荐 YYYY-MM-DD，内容为字符串。状态取 not_started、planned、active、completed、paused、dropped。 |
| `set_rating` | `op`、一个目标、`score` | 数字 0–10，沿用半分步进。同包同一作品不同评分时后者冲突，相同评分为重复。 |

已有作品用 `targetWorkId`。同包作品用 `targetClientWorkKey`。两者同现或同缺都使该条失败。允许子项写在建档之前。v1 仅使用正式 ID，建档仅含 op 和 work。

`work` 与 v1 一致，字段白名单如下。

- 必填 `category`、非空字符串 `title`。分类取 anime、manga、game、novel、book、movie、shortdrama。
- 可选 `originalTitle`、`summary` 为字符串，`year` 为字符串或整数。可选 `tags`、`aliases` 为字符串数组，`creators` 为含 name、可选 role 的对象数组。各列表最多 200 项。
- 可选 `seriesLinks` 引用现有系列，项含 id、可选 role 和 required，默认 main 和 true。role 可取 main、sequel、side、adaptation、remake、port、collection、dlc、crossover。
- 可选 `refs` 为最多 16 个 `{provider, kind, id}` 对象，三字段均为字符串，同来源仅一个身份。沿用镜像中的来源和类型，例为 `{"provider":"tmdb","kind":"season","id":"82765:7"}`。来源组合和标识格式见 `archive_core/provenance.py` 的 KINDS 与 _ident。
- 可选 `coverUrl` 仅在 work 内提供公开 HTTP(S) 默认端口图片直链，无图时省略。预览只校验，确认后下载。沿用 v1 的链接限制，空值、类型错误、非 HTTP(S) 前缀使建档失败。下载或图片保存失败单记 `coverStatus: failed`。

### 预览和回执

v2 先按原顺序处理所有建档，再按原顺序处理经历和评分。强身份唯一匹配且分类一致、已绑定全部提供身份时为 matched，只补空且未锁定的封面。疑似同名或来源冲突交给用户核对。建档失败或冲突会使其子项失败，reason 标明依赖建档未成功。经历按同作品、日期、状态和去首尾空白后的内容去重。日期最新的经历决定状态，同日按添加时间，时间相同取后写入项。

回执为 `operation_result`，含 `protocolVersion`（随包）、`type`、`ok`、`changed`、`sourceRevision`（助手来源）、`baseRevision`（确认前本地）、`revision`（处理后本地）、`created/updated/skipped/failed`、`items`、`coverSummary`。计数按操作数，matched、duplicate、conflict 归入 skipped。封面计数为 created、filled、skipped、failed。传输状态只在本机 HTTP 响应中给界面使用。

items 按输入顺序列出 `index`（从 1 开始）、`op`、`state`、`reason`，按操作回显临时键、目标正式 ID 和相关详情。建档与依赖的成功项共享同一正式 ID。无可解析目标的失败项以及 v2 同名冲突建档不提供替代 ID。只有本地确认后才有回执。助手根据逐条状态处理剩余事项，冲突或失败修订后用最新镜像生成新包。

### 封面交付与读取

ZIP 命名 `cover_pack_<时间戳>.zip`，根层放 `<workId>.jpg` 和 `covers-manifest.json`。云端在 `from-local/covers/` 平铺，先传图片，最后发布带时间戳的全量清单。按最新有效清单的 file 找图，校验 bytes 和 sha256 后按 workId 绑定。旧图、已删除作品或进入 skipped 的条目以最新清单为准。清单字段如下。

| 字段 | 内容 |
|---|---|
| protocolVersion、type | 整数 1、字符串 cover_pack_manifest |
| generatedAt、baseRevision | UTC ISO 8601 时间、生成所用的本地版本字符串 |
| items[] | workId、file、sha256（JPEG 全长十六进制摘要）、width、height、bytes |
| skipped[] | workId、reason |

本地对原文件字节计算 SHA-256，复用未变作品已校验的 JPEG 缓存。ZIP 每次包含全量图片。云端首次用正式 ID 命名，变化后使用 JPEG 摘要后缀，旧文件保留，可复用历史相同内容。每张上传成功即记账，半途失败重试从剩余图片继续。清单内容及 revision 均相同时复用上次清单。

## 本地运行与约定补充

- 服务启动后台检查，网页初次打开复用刚启动的检查，点击同步重新检查。启动只列目录、补传待发回执和变更镜像。自动补传按 WebDAV 地址、账号、目录分别记账。用户点击同步后才下载选中包，完整解析校验后才预览。来源过期要按当前版本重预览。预览令牌有效期 10 分钟，取消、确认或本地版本变化会使原预览失效。
- 确认后复用服务端私有计划，沿用写前快照、原子写入、媒体回滚和一次撤销。台账按原文件 SHA-256 保存首次回执，主库提交前暂存预期内容指纹，中断时据此补记。手动文件与云端共享台账。重复包提示已处理，可下载原回执。即使手动撤销，已处理记录仍保留。v1 对象 API 的显式重预览仅允许无变更的重复报告。
- 本机 `data/.muse/` 保存回执、已下载文件名对应的摘要、镜像上传记录及缩略图缓存。已下载文件按只增不改约定缓存，改名重发可能先显示待办，下载后按完整哈希拦截。单次确认后先尝试上传回执，再检查镜像。换账号或文件夹时待发回执仅在原目的地补传。未配置时可手动下载回执。离线、认证失败、限流、配额不足等原因在界面提示。
- 现有来源配置机制提供项目外的本机隔离目录，原 TMDB 令牌仅有环境变量和会话方式。坚果云复用该目录，Windows 增加当前用户 DPAPI 加密，绑定地址和账号。其他系统仅在当前进程持有密码。密码留空沿用，修改地址或账号需重输，支持单独清除。WebDAV 使用 HTTPS 直连，拒绝跳转。助手侧需独立配置凭据。
- 采用独立封面同步按钮，封面同步出错单独报告。原图支持 JPEG、PNG、WebP、GIF，按 EXIF 方向处理，动图取首帧，透明区域白底。宽上限 300 像素，等比缩小，JPEG 质量 80，超过 500 KiB 改质量 55 再试一次，仍超限列入 skipped。缺图、损坏、缺文件、旧 ID 无法安全命名或文件名冲突也列入 skipped。
- 本机已给日常启动使用的 Python 3.12.10 用户环境安装 Pillow 13.0.0。其他运行环境生成封面包前执行 `python -m pip install -r requirements.txt`，使用便携 Python 时须在该解释器安装。核心功能可独立运行。包大小随作品数量、图像比例和细节变化。
- 以上对短哈希、时间戳、重复键、覆盖冲突及凭据降级作了具体约定。v2 操作包未增加顶层键或操作类型。镜像和封面清单各自沿用 v1。未实施系列归组或双向实时同步。

## 验收结果

| 场景 | 结果 |
|---|---|
| 单包与撤销 | 通过。新作、开始/阶段/结束、8.5 评分和封面一次确认，ID 一致，结束状态正确，整包一次撤销。 |
| 强身份与重复经历 | 通过。唯一匹配复用已有作品，重复经历为 duplicate，新增经历正常追加，封面失败独立计数。 |
| 失败隔离 | 通过。无效建档、重复键、两目标同现或同缺、同名冲突、前向引用均有测试，其他合法项入库。 |
| 幂等和兼容 | 通过。手动 v1、BOM 和换行、云端同包、改名重发、并发预览、提交失败和台账中断恢复、镜像导出均验证。 |
| WebDAV | 通过。模拟启动检查、提示、取消、确认后按序回写、同 revision 跳过、本地新增后补传、断网、认证错误、半截 JSON、重启补传、目录隔离、禁止覆盖及 MOVE 降级。 |
| 封面包 | 通过。多格式、损坏/缺失、大小重试、尺寸与哈希、只改一张只重做一张、清单一致、断点续传均验证。 |

本机真实档案只读核验得到 201 部作品、12 个系列、7 个公开封面链接。导出 ZIP 含 201 张 JPEG 和一份清单，skipped 为 0，覆盖原本缺少公开链接的 194 部。逐项核对 JPEG 格式、尺寸、字节数和 SHA-256。ZIP 为 6,266,427 字节，约 5.98 MiB，最大单图 56,559 字节。ZIP 的 SHA-256 为 `e7b77c62c69482c34b46d469b25e117c5c5b4a1c89f0a2f977e51c6730c512b1`。

- Python 全量 `python -X utf8 -m unittest discover -s tests`，281 项通过。新增协议和台账 9 项、WebDAV 10 项、封面 8 项、HTTP 交换集成 7 项。
- 前端 `node --test tests/*.test.cjs`，108 项通过。Edge 运行 `tests/browser-smoke.cjs`，24 组通过，包含实际设置界面和模拟坚果云完整操作。
- `tests/update-smoke.cjs` 7 个隔离升级、失败和回滚场景通过。修正了该测试的模块复制清单，覆盖原先遗漏的 v1 模块及本次新增模块。
- `tests/desktop-smoke.ps1` 默认 4 组通过。性能脚本 `tests/performance.cjs` 完成 200、500、1000、3000 部四档。可选旧版程序与外部 GPU 资源场景未传参。

全部 WebDAV 验收使用 mock。真实账号、服务端实际限流和助手侧程序适配需在配置后联调。若远端已经存在同名回执且服务端未给出可核验的摘要，本地保留待发记录并提示人工核对。普通同步使用已保存的发布记录，远端需遵守只增不改约定。

## 2026-12-26 · 封面替换与系列更新扩展

本次在现有 v2 操作包上增加两类操作，旧包仍按原语义处理；v1 包遇到新操作会逐项回执 `failed`，reason 明确写出“仅支持 v2”，不会静默跳过。

| op | 字段 | 语义与预览字段 |
|---|---|---|
| `replace_cover` | `targetWorkId`、`coverUrl` | 目标作品必须已存在。`coverUrl` 沿用公开 HTTP(S) 默认端口、禁止内网/凭据的校验；预览返回 `previousCoverUrl`、`previousCoverOrigin`、`coverUrl`，并标明“确认后下载并替换现有封面”。确认后才下载、按内容哈希保存新文件，旧文件保留。 |
| `update_series` | `seriesId`，以及可选 `name`、`description`、`coverUrl`、`memberOrder` | 只更新实际传入字段；`description` 映射到本地 `summary`，`memberOrder` 必须完整覆盖当前成员且无重复。预览返回 `previousName`、`previousDescription`、`previousMemberOrder` 与传入的新值。系列封面同样在确认后下载。 |

新操作的条目 `state` 成功时为 `updated`。封面回执使用 `coverStatus`：`replaced`（显式替换作品或系列封面）、`filled`（旧的 matched 补空封面）、`created`（新建作品封面）、`skipped`、`failed`。`coverSummary` 现在包含 `replaced`、`created`、`filled`、`skipped`、`failed` 五项。操作包预览界面会显示“将替换现有封面”以及旧图 URL → 新图 URL；系列介绍显示旧介绍 → 新介绍。

镜像继续使用 `protocolVersion: 1`，系列行新增可选 `description` 和 `coverUrl`，旧镜像缺少这两个字段仍可导入。`coverUrl` 只输出经过校验的公开来源链接，本地 `/covers/...` 路径不会泄露到镜像。

本地作品沉浸详情工具栏新增「更换封面」，进入作品编辑的视觉分区；可选 PNG/JPEG/WebP/GIF 本地图片，先上传生成预览，保存时替换，旧文件保留并可用写操作撤销恢复。系列管理的资料区也支持本地代表图选择。上传限制为 20 MB，文件按内容哈希命名并校验真实图片类型。

### 本次验收

| 场景 | 结果 |
|---|---|
| Legal V 竖版海报 | 通过隔离端到端：助手包下发 `https://example.com/legal-v-vertical.jpg`，预览显示旧 `/covers/old.jpg` 与新 URL，确认后回执 `coverStatus: replaced`；新封面写入哈希文件，旧文件仍保留。最新镜像带回新 `coverUrl`，封面 ZIP 含 `covers-manifest.json`。下载器在隔离测试中用受控图片响应验证，公网下载规则本身沿用既有实现。 |
| 系列介绍更新 | 通过隔离端到端：`update_series` 只传 `description`，预览显示旧介绍和新介绍，确认后系列 `summary` 更新，未传字段保持原值。 |
| 兼容与回归 | Python 全量 `python -X utf8 -m unittest discover -s tests`：281 项通过；新增操作、v1 明确报错、本地封面上传接口和镜像/封面包生成均通过。 |

