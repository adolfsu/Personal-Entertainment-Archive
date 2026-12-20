# PEA 1.24.0 · Muse 独立测试交接

位置：`D:\software\个人档案馆\PEA-Muse\PEA_AGENT_HANDOFF_REPORT.md`。独立仓库 / 分支 `pea-assistant-exchange`。指定上游 `7ae141c920636a1b7dd2c0c9d6039a77aad5f73e` **未核实**：安装目录无 Git，GitHub 超时，本地增量包头不符。实际基准为本机程序快照 `32460aac7166f128896f2e09c251caea00ffc1c4`，与本机同版源码包程序和测试一致。最终代码 `83e8821c96bc8b5275877c24777a4d48d3492d77`；含本文的交付提交见本地标签 `muse-handoff`（`git rev-parse muse-handoff`）。仅本地提交，未发版。

**启动**：双击 `.muse-test\Start-Muse.bat`，或在本仓库运行 `python -X utf8 tests/test_tmdb_api.py --demo` → http://127.0.0.1:8778 。请勿使用原版启动器。关闭终端即停止。测试版仅首启造库，数据和备份在 `.muse-test/app/`，配置在 `.muse-test/config/`，不继承 TMDB 令牌；实测启动使用同端口的独立 rehearsal 副本，已停止。未使用真实档案、设置、素材或 live TMDB。档案 v2，Python 标准库。

**样例**：`.muse-test/app/samples/` 下 `mirror_snapshot.json`、`operation_bundle.json`、`operation_result.json`。镜像及包指纹与初始库一致，结果取自临时副本，新增 ID 和最终指纹不应逐字比对。操作以 `op` 区分；新作用 `work`，来源用 `work.refs[]`；经历/评分用 `targetWorkId`。样例与启动批处理均未入 Git。

## 执行与验收

Windows / Python 3.12.10：`python -X utf8 -m unittest discover -s tests -v`，原 214 + 新增 20 = **234 pass，0 fail，0 skipped**（27.83 秒）。下表是自动化结果，不含手工点击。

| 项目 / 提交 | 状态与证据 |
|---|---|
| P0-1 `6501a0b` | 完成：T01 pass 异季/整剧共存；T02 pass 同季拒绝；T03 pass 老 refs 预览。 |
| P0-2 `359f12c` | 完成：T04 pass 1 系列 7 季；T05 pass 特别篇过滤、单季失败保留其余；T06 pass 已有季匹配。`569719e`、`83e8821` 补 HTTP 全程、单季和版本复核。 |
| P0-3 `97e90aa` | 完成：T07 pass 豆瓣 50、Bangumi 每类 30、合并去重后 50。 |
| P0-4 `f202189` | 完成：T08 pass 只读白名单、经历摘要 ≤120 字；T09 pass 坏 JSON、版本错、未完成镜像拒绝替换。 |
| P0-5 `c91cd11` | 完成：T10 pass 三种操作内存试算；同名或身份冲突列明原因、跳过待人工核对。 |
| P0-6 `7b7d966` | 已实现；T11 pass 取消/过期拒绝；T12 pass 复导无重复；T13 pass 部分成功、缺失目标、撤销。UI 点击与下载 skipped。 |
| P0-7 `4c48375` | 修复夹具删除打开日志的问题，原断言不变；Windows 重建日志回归 pass，Linux 复跑 skipped。 |
| P0-8 `3487dd0` | 完成：T14 pass 全套及预检。实际程序临时构建/解包含 `archive_core/assistant_exchange.py`，无测试数据、临时文件或缓存；假安装保留 data 哨兵，未发布。 |

**修改清单**：根 `.gitignore`、`server.py`、本报告与 `PEA_IMPLEMENTATION_TODO.md`；`archive_core/` 下 `assistant_exchange、backup、catalog、http_api、provenance、sources、tmdb_api`（.py）；`web/` 下 `archive-state、backup-manager、presentation-core、source-import`（.js）及 `style.css`；`tests/test_{catalog,core,search,tmdb_api,update_release}.py`。未核实上游、WSL 不可用、浏览器验收工具 HTTP 401，详见同目录待办。

## 明晚按顺序测试

1. 启动测试版 → 端口 8778，10 部作品、1 个系列，非原库。
2. 查看 Doctor Y 第 7 季 → 2024 年，已有 2 次经历，未评分。
3. 设置 → 数据与备份 → Muse → 导出轻量镜像 → JSON 为 `complete:true`，含季身份 `82765:7`，无媒体、设置。
4. 点击「预览操作包」选样例 `operation_bundle.json` → 5 条，新增 1、更新 2、重复 1、失败 1。
5. 取消并复查 → 仍 10 部、第七季 2 次经历。
6. 再选同包，确认导入 → 新增《夜航手记》，第七季 3 次经历、9 分。
7. 下载结果 JSON → 新增/更新/跳过/失败为 1/2/1/1，含逐项原因、缺失目标及最终 revision。
8. 再选原包，选择按当前版本重新预览并确认 → 0/0/4/1；评分历史仍 1 条、经历仍 3 次。
9. 新增作品 → 影视剧 → TMDB · 离线样例，搜 Doctor Y 并点结果 → 7 季匹配，集数 6/6/6/1/1/1/1，第 7 季 2024；确认不重复建。
10. 再预览原包，另开同端口标签修改任一测试作品并保存，返回确认 → 拒绝过期预览，要求重新预览。
