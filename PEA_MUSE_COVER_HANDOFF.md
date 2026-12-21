# 转给 Muse｜「我的娱乐档案」封面传递适配说明

2026-12-21 · 电脑端 PEA 1.24.0 独立测试分支 `pea-assistant-exchange` · 本地已实现，未合并、发布或推送。

**请在原空间增量修改，不要重建或导入示例覆盖当前镜像。** 保留 Doctor Y 第 3–7 季的经历、Doctor Eggs 新作草稿及已导出批次。电脑是唯一正式档案。以下 JSON 来自隔离测试，不能直接当用户指令执行。

## 1. Muse 需要改什么

1. **新作草稿**：用公开作品信息联网核对名称、年份、分类、季号和来源身份，并选取对应海报。增加可保存、预览、替换、移除的 `coverUrl`。优先无需登录、无需 Cookie、允许匿名获取的稳定 HTTPS 图片直链；不能验证时保留待核对提示，导出时省略字段。不要发送整份镜像、个人经历或评分到搜索服务。
2. **导出**：只在 `operations[].op = "create_work"` 的 `work` 内写 `coverUrl`。只能是非空字符串，无图不传，不能是 `null`、空串、二进制、Base64、本机路径、来源详情页或签名链接。不要添加 `cover`、`posterUrl`、`coverReferer`。不改变已有经历和评分格式，仍然不能在首次建档包里伪造新作 ID。
3. **读取镜像**：放宽 `works[]` 白名单，允许可选 `coverUrl`；其余必需字段不变。可懒加载缩略图，无链接或加载失败时显示占位。不要把 URL 拼进 HTML；不附带凭据或来源页。若服务器代取图片，须独立限制地址、重定向、大小和超时。镜像缺链接不等于电脑没有图。只读展示，不要据此自动发补图操作。
4. **读回执**：先按原有 `state`、`reason`、`targetWorkId` 处理作品，再看独立的 `coverStatus`、`coverReason`。保留失败链接的修正待办，不要因为图片失败就重发整批记录。已导出批次不要原地改写。

## 2. 协议示例与兼容性

`protocolVersion` **仍为 1**，档案格式仍为 2。仅增加可选 URL 和回执信息。新 PEA 接受无图旧包、无图旧镜像。旧版严格校验器不会自动忽略新字段；两端先更新白名单，未更新时仍用无图旧格式。包顶层未知字段导致整包拒绝；操作对象或 `work` 顶层多余字段导致该项失败，其他有效项仍可提交。`refs` 和 `seriesLinks` 也按各自白名单校验；镜像未知字段会导致校验失败。回执解析应兼容旧版缺少封面字段。

**完整操作包**（单作品、真实联网测试。下方是标有 TEST 的测试题图，不是该剧正式海报。正式使用请换成核实过的真实海报，找不到就省略；`baseRevision` 必须取当前镜像，不能复制样例指纹）：

```json
{
  "protocolVersion": 1,
  "type": "operation_bundle",
  "baseRevision": "41376821576903580:1797852432016414800:249",
  "operations": [
    {
      "op": "create_work",
      "work": {
        "category": "movie",
        "title": "Doctor Eggs～研修医·蚁原凉平～",
        "year": "2021",
        "refs": [{"provider": "douban", "kind": "movie", "id": "35623176"}],
        "coverUrl": "https://placehold.co/600x900/274455/FFFFFF/png?text=Doctor+Eggs%5Cn2021%5CnTEST"
      }
    }
  ]
}
```

**对应的 `mirror_snapshot.works[]` 单项**（不是可替换全库的完整镜像）：

```json
{
  "id": "w_aa2e5d04bb",
  "category": "movie",
  "title": "Doctor Eggs～研修医·蚁原凉平～",
  "originalTitle": "",
  "aliases": [],
  "year": "2021",
  "summary": "",
  "tags": [],
  "creators": [],
  "seriesLinks": [],
  "status": "not_started",
  "rating": null,
  "currentExperienceId": null,
  "lastExperienceAt": "",
  "refs": [{"provider": "douban", "kind": "movie", "id": "35623176"}],
  "experiences": [],
  "coverUrl": "https://placehold.co/600x900/274455/FFFFFF/png?text=Doctor+Eggs%5Cn2021%5CnTEST"
}
```

## 3. 本地行为与对账

- 预览只显示直链文字与处理提示，不加载远程图片、不写档案。确认后锁外下载，保存前再次核对版本；若档案发生变化则拒绝整次过期确认，必须重新预览。
- 新作成功后绑定本地 `covers/内容摘要.扩展名`，按现有素材规则原子落盘和复用。`source.coverUrl` 保存原始链接，`source.coverFile` 核对本地文件；`provenance.fields.cover` 标记导入来源，不改变严格的 provenance v1 结构或主来源身份。镜像仅投影已知且仍对应当前封面的公开 URL，不导出 `coverFile`、路径或图片。仅有本地文件的旧档案不会反查海报。
- 新作有唯一可靠来源匹配且同分类时，`state:matched` 不新建、不覆盖已有非空封面或其他资料；未锁定的空封面可以补齐。仅同名、身份歧义、分类不符都不自动补图。同一包对同一目标只安排第一条有效封面请求。`duplicate` 用于重复经历或相同评分，不处理封面。

| `items[].coverStatus` | 助手侧显示与动作 |
|---|---|
| `pending` | 仅预览，尚未下载，不能销账。 |
| `created` | 新作已绑定封面。 |
| `filled` | 已有作品已补空封面；作品仍是 `matched`，不能算新建。 |
| `skipped` | 已有图、锁定、重复请求或需核对身份；查看 `coverReason`。 |
| `failed` | 封面失败，查看 `coverReason`；若作品 `state:created`，作品已入库。 |
| 缺失 | 未请求封面、操作本身无效，或旧版结果；不要假定下载成功。 |

`operation_result.coverSummary` 单独统计 `created / filled / skipped / failed`。例如 `matched + filled` 在作品计数仍为跳过，但有实际封面写入，`changed:true`。`created + failed` 是新增作品成功、封面失败，不要把两套计数相加。修正链接后，可经用户确认，以最新镜像的版本、原有强身份和新直链单独发 `create_work`，仅补空图；无可靠身份时在电脑人工处理。

## 4. 下载边界

只接受 HTTP/HTTPS 默认端口，最长 2048 个 ASCII 字符，非 ASCII 先做 URL 编码；拒绝用户信息、片段和常见凭据/签名参数。每次请求及最多 3 次重定向都检查目标、解析 DNS，存在非公网地址即拒绝；直接连接核准的地址，HTTPS 校验原主机证书。仅 HTTPS 的 image.tmdb.org 和 media.themoviedb.org 沿用 TMDB 的系统代理优先规则；无系统代理时可使用 PEA 明确保存的本机 HTTP 代理。隧道只连接已核验公网 IP，TLS 校验原域名，代理失败不改道直连。其他站点维持公网直连。不携带 Cookie、令牌或自定义 Referer。原图 404 或超大时可回退至 w500，回执 downloadedUrl 与镜像保存实际使用的链接。单链接最多等待 5 秒，整包下载阶段预算 12 秒，后台最多 4 个并发读取。单图 800 字节至 20 MiB，整包成功暂存的不同图片合计最多 40 MiB，单图最多 5000 万像素。仅 PNG、JPEG、WebP、GIF；校验响应类型、文件特征、尺寸和流式长度，不做完整像素解码。

空值、非字符串或非 HTTP(S) 属协议错误，该新作项失败；有效 HTTP(S) 形式但地址被拦截、网络出错、超时、类型/大小不合格或封面文件写入失败时，仅封面失败，作品和其他有效经历照常提交。主档案自身写入失败仍按原事务保护，不能视为导入成功。

## 5. 实测结果与限制

Windows / Python 3.12.10，隔离数据目录。`python -X utf8 -m unittest discover -s tests`：**247 通过、0 失败、0 跳过**（含代理修复），其中新增封面测试 13 项。未使用真实档案、素材、设置或 TMDB Key。

| 验收项 | 结果 |
|---|---|
| 带链接预览、取消、确认、落盘、回执、撤销 | 通过；预览未下载，确认后回读文件与 URL 一致。 |
| 旧操作包、旧镜像、新镜像校验 | 通过；未知键和空值拒绝，移除封面后不再导出旧链接。 |
| 断网、超时、HTTP 错误、非图片、类型不符、超大、写图失败 | 通过（模拟）；作品和另一部作品的经历照常写入，分别给出原因。 |
| 本机/内网、混合 DNS、重定向复查与跳数上限 | 通过（隔离模拟）；地址检查在连接前完成。 |
| 唯一匹配补空图、复导已有图、同名冲突、同包重复 | 通过；不覆盖原图，不按名称误绑。 |
| 下载中版本改变、主档案写入失败 | 通过；前者拒绝提交，后者清理本次新增文件。 |
| Doctor Eggs，2021，豆瓣 35623176，公网直链 | **通过（测试题图）**。真实 HTTP 预览 → 确认 → 下载 600×900 PNG，14,761 字节 → `covers/f15b52d4af9efe11.png` → 本地图片回读与镜像验证。 |
| 同条目豆瓣原海报 | **下载失败，降级通过**。豆瓣公开候选返回 `p2874424918.jpg`，图片服务器返回 HTTP 418。作品新增 1、封面失败 1；未绕过限制，未把题图当原海报。 |
| 浏览器人工点击、手机空间缩略图、助手侧导入回执 | **未测**。已验证电脑端 HTTP 和存储，不代表手机端已完成。 |

**改动文件**：`archive_core/assistant_exchange.py`（协议、计划、镜像），`archive_core/catalog.py`、`archive_core/provenance.py`（封面来源绑定与校验），`server.py`（受限下载、存储、复核和结果），`web/backup-manager.js`、`web/settings.js`（预览、结果及代理提示），`tests/test_catalog.py`（回归），`PEA_MUSE_SPACE_BRIEF.md`（任务书），本文 `PEA_MUSE_COVER_HANDOFF.md`。

**下一步**：请 Muse 在现有空间按第 1 节适配并使用独立草稿演示。后续验证：Muse 发来的 TMDB 直链已通过系统代理在隔离库补图成功（600×847 WebP、54,792 字节），复导跳过已有图。无需用测试图替代。无需决定升版，也无需重新创建空间。