# REVIEW.md — asset-engine review ledger (scoring + standing appendices)

> Round reviews 1–9 are archived in `docs/reviews/rounds-1-9.md` (the QA
> ledger: every finding, fix, and re-test, rounds P0-1…D-6). This file
> carries the current scoring and the standing appendices:
> A format coverage · B extensibility registry · C slimming · D deposit
> triage · E FAISS comparison (+R10-1) · F asset-pack triage (+R11) ·
> G search quality (+R12/OKF) · H agent-feedback directions (+R13/D1-D8) ·
> I README guidance (+R15).
> New rounds append below the scoring section. **第十一～十六轮（… / `a290afd` / `9e4fbc0`）见下；第十三轮含 bm25 专题，第十五轮含发布前检查 + 语料中立化 + README 建议（附录 I），第十六轮是发布前最终检查。**
>
> **发布前脱敏（R18-5）**：两份账本里的绝对路径已中性化为 `<corpus>` / `<lib>` /
> `<project>` / `<tools>` 占位符；裸词 DLM / anime-hack / 公司概念anime / 大学起源
> 是 QA 账本里的 root/项目标签，仅存于本文件与归档（代码、skill、测试已无引用）。
# 评分

## 总评：**8.5 / 10**（第十轮 · 检索质量专项）

> 本轮代码未变（HEAD `67408ff`，117 tests 全绿），但把「检索质量」单列一维后总分从 9.0 下调到 8.5 —— 引擎的**核心用途**（给 agent 当素材记忆体）在中文场景下召回只有 10–30%、跨语言 0/16，这是 P1 级缺陷。

| 维度 | 权重 | 得分 | 依据 |
|---|---|---|---|
| 架构与设计 | 15% | 9.5 | 单一真相源 + `formats.py` 注册表 + 单一来源化（`RENDER_EXTS`/`primary_path`）+ `import --dry-run/--keep-tree/--dropped` + `formats.d/` drop-in；依赖仍只 Pillow。 |
| 数据正确性（写入/不变量） | 20% | 9.0 | 无 P0/P1；R3-1 不变量、gc 守卫、fuzz 0 违规；剩 R9-1/R9-2/R10-1/R11-1/R11-2 五个 P3。 |
| **检索质量（核心用途）** | 20% | **7.0** | **R12-1【P1】** CJK 句中词全丢（14 个常用词合计漏 2,921 行次；`大学` 142 vs 1,085）；**R12-2【P1】** 中文查询 0/16 命中 photo/plate、英文 8/12；R12-3 doc 压倒图片（bm25 无列权）；R12-4 图片无描述（清单里的中文描述没进引擎）；R12-5 无 `facets` 入口；R12-6 无语义/相似检索。 |
| 性能与规模 | 10% | 8.5 | 搜索 0.17 s、`--near` 42.9 MB / 3.8 s、reindex 7.7 s、`--dry-run` 696 文件 0.85 s；LIKE 兜底一个词 0.18 s（全表扫，可接受）。 |
| 文档与契约 | 15% | 9.0 | `SKILL.md`（含 Deposit triage）、`contract.md`/`commands.md`/AGENTS 三层清楚；扣分：没有「先 facets 再 query」「中文查询有召回上限」这类检索须知。 |
| 测试 | 10% | 9.0 | 117 tests：matrix / parity / invariant / fuzz / registry-walk / 死名守卫；扣分：**检索侧没有召回测试**（无「某词应命中某资产」的黄金集），所以 R12-1/R12-2 一直没人发现。 |
| 工程与演进 | 10% | 9.5 | 九轮里 6 个 P0 + 30 多个 P1–P3 全部在下一版修掉并带回归测试；本轮我提的 R12-1…R12-6 + OKF 方案都是小改动。 |

加权：`0.15×9.5 + 0.20×9.0 + 0.20×7.0 + 0.10×8.5 + 0.15×9.0 + 0.10×9.0 + 0.10×9.5 = 8.68` → **8.5**（0.5 档）。

## 优点（为什么不是更低）

1. **架构与契约是同类里最干净的**：DB 单一真相源、sha256 身份 + N locations、source priority、提案式 optimize、contentless FTS + `texts.body`、格式注册表、drop-in 扩展、零基础设施（只 Pillow）；`SKILL.md` 把操作与判据写成了 agent 可执行的契约。
2. **写入侧几乎无懈可击**：九轮下来 6 个 P0（多词 OR、引号崩溃、原地改文件、root 脱根、tag 不进 FTS、regain-location 不回滚）全部修到根因并配了不变量/矩阵/fuzz 测试；我的独立 fuzz 一直是 0 违规。
3. **性能/规模在同量级里很好**：32k assets / 513 MB，搜索 0.17 s、reindex 7.7 s、`--near` 43 MB。
4. **演进纪律**：每轮建议都在下一版落地，且常比我建议的更全（真 fixture 暴露的第二个 bug、连带死代码自查）。
5. **诚实**：文档与实现不一致的地方（R6-3、R9-2）都被记录并修。

## 缺点（为什么不是 9+）

1. **检索是短板，而且之前没被测到**：CJK 句中词丢失（P1）、中英跨语言（P1）、doc 压倒图片、图片无描述、无分面入口、无召回测试。对「agent 的素材记忆体」来说这是核心功能，不是边角。
2. **图片没有自然语言描述**：最值钱的检索文本（清单里的 `title/description/suggested_use`）在 adopt 时被丢掉，且 R11-2 让那份清单根本匹配不上。
3. **五个 P3 尾巴**（R9-1 缺文件 traceback、R9-2 dry-run 形状、R10-1 `--threshold>7` 静默漏召回、R11-1/R11-2 adopt-manifest）。
4. **agent 视角的「可发现性」不足**：没有 `facets`、没有 library guide、`--kind` 单值、topic 是闭集——agent 只能猜词。

## 拿到 9.5 需要做什么（按性价比）

1. **R12-1**：CJK 词始终 OR LIKE（或 bigram 列）+ 召回黄金集测试（每个词断言「body 含该词的资产必须出现在结果里」）。
2. **R12-4 + R11-2**：`adopt-manifest` 读 `title/description/suggested_use` 写 `texts.body`；resolve 补 `meta.manifest_id`。
3. **R12-2**：hero 集合补中文 tag/描述（L0）+ `--expand` 同义扩展（复用 `tag_aliases`）。
4. **R12-5**：`ae facets` + `SKILL.md` Find 配方改成「先 facets 再 query」；`--kind` 支持多值。
5. **R12-3**：`bm25` 列权 + `--media` 预设。
6. **OKF**：`ae export-okf` / `ae adopt-okf`（描述层进出口，DB 仍是真相源）+ 手写 library guide bundle（`index.md`）。
7. **R13-1【P2】**：在非引擎目录运行 `ae`（未设 `AE_DB`）会**静默新建空库** `./data/assets.db` 并返回 0 assets（实测）→ 默认 DB 改为 `AE_DB` → `~/.config/asset-engine/config` → 向上查找仓库根；都找不到就报错（只有 `ae init` 才建库）。
8. **R13-2【P2】**：非 JSON 表格把 path 左截断（`…hic/01_…`）、tags 只显示前几个（`style:*`）→ 一线 agent 因此误判「照片没有主题标签」（实测 photo 平均 **14.1** 个 tag，含 `seal`/`rose-window`/`university`/`paris`）→ 表格改显示 basename + `tags(+N)`，或默认建议 `--json`。
9. 收尾：R9-1（`OSError`）、R9-2、R10-1、R11-1；REVIEW 归档。


---

# 第十一轮复审（提交 `b777b1d`，Round 10 · 检索质量落地）

`git show --stat`：19 个路径；`asset_engine/` 6,260 → **7,130 行**；tests 117 → **134**；`REVIEW.md` 重构为「指针 + 评分 + 附录 A–H」（820 行），第 1–9 轮归档到 `docs/reviews/rounds-1-9.md`（1,170 行）；工作区干净。

## 1. 逐项复测（我独立跑的，DB 用副本 `/tmp/aetest/real18.db`）

| 项 | 报告 | 实测 | 结论 |
|---|---|---|---|
| pytest | 134 passed | **134 passed** | ✅ |
| R12-1 CJK 召回 | 大学 1085 / 石头 195 / 砌成 7（= LIKE） | `--query 大学 --limit 5000` → **1,105 行 = body LIKE 1,105，漏 0**（+32 是本轮 adopt 写入的描述）；石头 197 / 砌成 9 同理；`the` 0.18 s（不变），CJK 0.39 s | ✅ |
| D1 `--media` / 列权 / kind / hint | — | `--media --query university` → 5 张 photo（54/58/56/55/57）；`--exclude-kind doc` 有效；`--kind photo --kind plate`（可重复）有效；`--kind photos` 走 category 别名；`oxford` 触发 hint | ✅（两处小问题见 R14-1/R14-6） |
| D2 `--expand` | 校徽 0→100；蜡封 → 5 seal photos | `校徽 --expand --media` → 5（papal bulla ×2 + seal ×2…）；`蜡封` → 5；`印章` → 5 | ✅ |
| D3 `ae facets` | — | 6 个字段（category/kind/subtype/topic/project/tag），`{field: [{value, n, sample_id}]}`；`SKILL.md` Find 配方已重写 | ✅ |
| D4 `ae sheet` / `preview` | 95 格 | `--category photos` → 1280×5624、**placeholder 0**、3.7 s；`preview 79` 给 path/尺寸/license/credit | ✅ |
| D5 `ae checkout` | 3 photos + credits | 3 个文件 **1 link（真 copy）**；`CREDITS.md` 追加表格（file/title/license/credit/asset_id/sha256/checked_out）；`work_parts` 记 `role=reference` | ✅ |
| D6 adopt 描述 + R11-1/2 | 32/32 matched | 真实库 texts 12,049 → **12,081**（27 张 photo + plate 有描述）；`玫瑰窗` / `哥特 教堂` 现在能命中 photo 32（排第 4–5，前面仍是 doc）；photo facets 完好（`photo|photos|95`） | ✅（排名仍偏后，见 §3） |
| OKF | 11,850 export → re-adopt skipped 11,850 | `export-okf --root assets_lib` → **11,855 written + index.md**，46 MB，1.3 s；concept 含 `type/title/description/tags/resource/kind/category/subtype/topic/project/sources[]/status`；`adopt-okf` 首次 **skipped 11,850**（幂等） | ✅（三个限制见 R14-2/3/4） |
| R13-1 默认 DB | exit 2、不建库 | `/tmp` + 假 HOME → `error: no database found — …` **exit 2，目录空**；`AE_DB` 与 `~/.config/asset-engine/config` 都能解析 | ✅ |
| R13-2 表格 | — | 表格改 basename + tags；`--json` 形状 `{rows, hints}` 已写进 `contract.md`/`README` | ✅ |
| R9-1 / R9-2 / R10-1 | — | R10-1：`--threshold 8` → `error: --threshold 8 > 7 …` exit 2；`--all` → pairs = total_pairs（默认 t=5 → 4,205；**t=7 → 15,983**，与报告数字一致）、`params` 回显 `{dhash:64, blocks:'8x8bit', threshold, bucket_cap}` | ✅ |
| MCP | expand/media ✓；unknown-key ✓ | 14 tools；`search` props 含 `expand/media/substring/exclude_kind`；`bogus` → `unknown argument(s) for search: bogus` | ✅（形状差异见 R14-5） |
| 回归 | — | 我另跑 25 步混合 fuzz（write/delete/restore/touch/gc/rehash/reextract/import/import_dry/checkout/optimize）→ **0 违规**；`the` 搜索 0.18 s 未退化 | ✅ |

## 2. 本轮新发现

### R14-1【P2】zero-media hint 按「当前页」计算，会说出与事实相反的话
`--query 大学` 的完整结果里有 **17 张 photo + 3 张 plate**，但 top-50 全是 doc，于是 `limit=1/5/10/20/50` 都输出 `hints: ["0 media hits — try --media or --category photos|plates|svg"]`。agent 读到的是「库里没有可视素材」，而实际有 20 个。
**建议**：对完整命中集做一次 `COUNT(*) WHERE kind IN (media)`（或把 hint 文案改成「本页无 media；全库有 N 个 media 命中 → 用 `--media`」），并把 `media_hits` 放进 JSON。

### R14-2【P2】`adopt-okf` 的描述是「只写空位」——agent 改不了已有描述
`okf.py:188-191`：只有 `texts.body` 为空才写。于是 bundle 里改过的 `description` 得到 `descriptions_written: 0`，既不生效也没有「因非空而跳过」的计数（我在真实库上改了一条描述：`descriptions_written 0`、搜索不到新词）。
这与 OKF 的初衷（agent 持续维护知识）冲突：最需要修的恰恰是已有描述。**建议**：`--overwrite`（或当 body 来源是 `manifest_desc`/`okf` 时允许覆盖），并返回 `skipped_nonempty` 计数。

### R14-3【P2】`adopt-okf` 不递归子目录，且把 YAML 块标量写成垃圾
- 只 `os.listdir(bundle)` 顶层：把 concept 放进 `sub/` → `descriptions_written 0 / skipped 0`（静默）。OKF bundle 本来就是层级结构，别的生产者写的 bundle 会整包失效。
- `description: |`（块标量，YAML 合法）→ body 被写成**字面量 `"|"`** 并进 FTS（实测 asset 30 的 `texts.body = "|"`）。手写解析器只支持「标量 + flow list」（docstring 已声明），但至少应识别 `|`/`>` 并跳过/告警，而不是写垃圾。

### R14-4【P3】`tags_added` 虚高
`adopt_okf` 对每个 tag 行都 `tagged += 1`（`add_tag` 幂等、并不返回是否新增）→ 改一个文件后报 `tags_added: 19`，实际新增 0。

### R14-5【P3】CLI 与 MCP 的 `search` 输出形状不一致（已写进文档，但仍是两个形状）
CLI `--json` → `{"rows": [...], "hints": [...]}`；MCP `search` → 裸数组。`contract.md`/`README` 已说明，仍建议 MCP 也包一层 `{rows, hints}`（或 CLI 提供 `--json-list`）。

### R14-6【P3】`--kind` 的 help 说「repeatable/comma-joined」，但逗号写法会报错
`--kind photo,plate` → `error: unknown kind: 'photo,plate'`；`--kind photo --kind plate` 正常。

### 过程提醒（非缺陷）
报告里的「D6 real DB / OKF real DB」等验证是**在生产库 `data/assets.db` 上跑的**（mtime 12-25 14:32，texts +32、facet 修复）。结果幂等、无损，但建议以后验证用副本（我本轮全部在 `/tmp/aetest/*.db` 上做）。

## 3. 还没到位的地方（相对附录 G/H 的目标）

- **「素材优先」是可选而非默认**：不带 `--media` 时 `玫瑰窗`/`哥特 教堂` 的 photo 仍排第 4–5（前面是 doc），而 hint 只在「本页 0 media」时出现——两者叠加，agent 很可能继续只看 doc。要么默认 media-first，要么在有 media 命中时也提示 `--media`（R14-1）。
- **R12-6（语义/相似）** 未做（`--near` 仍是 dHash）；hero caption 仍是 L0 配方。
- **R14-1…R14-6** 六个新口子（2 个 P2、4 个 P3）。

## 4. 第十一轮评分：**9.0 / 10**（上轮 8.5）

| 维度 | 权重 | 本轮 | 依据 |
|---|---|---|---|
| 架构与设计 | 15% | 9.5 | `sheet`/`preview`/`checkout`/`facets`/`okf` 五个小模块各自独立、零新依赖；DB 仍是唯一真相源，OKF 明确是镜像 |
| 数据正确性（写入/不变量） | 20% | 9.0 | R9-1/R9-2/R10-1/R11-1/R11-2 全修；fuzz 0 违规；扣 R14-3（块标量写垃圾 body）与 R14-2（描述只写空位） |
| 检索质量 | 20% | **8.5** | R12-1 100% 召回（大学 1,105/1,105）、`--media`/`--expand`/`facets`/hint/描述入库都生效；扣 R14-1（hint 说反话）、media-first 仍非默认、docs 仍靠前、无语义检索 |
| 性能与规模 | 10% | 8.5 | `the` 0.18 s 不变；CJK 0.39 s；sheet 3.7 s；okf export 1.3 s / 46 MB |
| 文档与契约 | 15% | 9.0 | `{rows,hints}`、MCP 形状、OKF 契约都写进 contract/README；扣 R14-6（help 与行为不符）、OKF 子集限制未在 contract 里声明 |
| 测试 | 10% | 9.5 | 134 tests，含召回黄金集、`--substring`、render 集合、registry-walk、死名守卫、matrix/parity/fuzz；扣：OKF 嵌套/块标量、hint 按页这三类没有测试 |
| 工程与演进 | 10% | 9.5 | 附录 G/H 的 8 个方向一次落地，且自查出 adopt 的 facet COALESCE 回归并修；REVIEW 归档完成 |

加权：`0.15×9.5 + 0.20×9.0 + 0.20×8.5 + 0.10×8.5 + 0.15×9.0 + 0.10×9.5 + 0.10×9.5 = 9.03` → **9.0**。

## 5. 拿到 9.5 还差什么

1. **R14-1** hint 按全量命中集统计（或改文案 + 给 `media_hits`）——1 个 COUNT。
2. **R14-2** `adopt-okf --overwrite` + `skipped_nonempty` 计数；**R14-3** 递归子目录 + 识别 `|`/`>` 块标量（跳过并告警，别写垃圾）。
3. **media-first 的默认策略**：有 media 命中时也提示 `--media`，或把 `--media` 做成 `--query` 存在时的默认（需回归）。
4. R14-4（`tags_added` 只计新增）、R14-5（MCP 包 `{rows,hints}`）、R14-6（`--kind` 逗号或改 help）。
5. R12-6：hero caption（L0）+ 「找相似」入口。


---

# 第十二轮复审（提交 `5188dc3`，Round 11 · R14 修复 + similar）

`git show --stat`：14 个路径；`asset_engine/` 7,130 → **7,395 行**；tests 134 → **137**；新增 `ae similar`；工作区干净；本轮验证都在 DB 副本上做（`/tmp/aetest/real20*.db`），生产库 mtime 仍是 12-25 14:32。

## 1. 上一轮 R14-1…R14-6 复测

| 项 | 实测 | 结论 |
|---|---|---|
| R14-1 media hint | `--query 大学` limit 1/5/50 → `media_hits: 20`、`hints: ["20 media hits in the full result set — try --media …"]` | ✅ |
| R14-2 `adopt-okf --overwrite` | 无 `--overwrite`：有 body 的资产 `skipped_nonempty: 2`；加 `--overwrite` → `descriptions_written: 3` 且新描述可搜 | ✅ |
| R14-3 递归 + 块标量 | `sub/b.md` 被读取；`description: |` → body 保留两行且可搜 | ✅ |
| R14-4 `tags_added` | 只计新增（2 个新 tag 报 2） | ✅ |
| R14-5 MCP 形状 | `search` → `{rows, hints, media_hits}`；15 tools（新增 `similar`） | ✅ |
| R14-6 `--kind` 逗号 | `--kind photo,plate` 正常 | ✅ |
| 新命令 `ae similar <ref>` | seed dict（asset_id/path/dhash）+ params；asset 32 在 t=5 内无近似（pairs 0）；全库 13,693 图 3.8 s | ✅ |

## 2. 本轮新发现

### R15-1【P1】`adopt-manifest` / `adopt-okf` 的 FTS 刷新在 CLI 路径上被回滚 —— 生产库索引已与 DB 脱节（118 行）

**根因（已用 A/B 证明）**：两处都是「先 `conn.commit()`，再 `refresh_fts()`，之后不再 commit」（`adopt.py:109→113`、`okf.py:304→307`）。CLI 在命令结束后关闭连接 → 未提交的 FTS 写入被回滚；而 tags / `texts.body` 在 commit 之前已落盘。

```
A) adopt_manifest(conn) → conn.close()            → fts tags_text:cathedral = 0
B) adopt_manifest(conn) → conn.commit() → close() → fts tags_text:cathedral = 2
CLI 实测：ae adopt-manifest 临时的测试/…/manifest.jsonl → rows 32 / matched 32
         asset_tags cathedral = 2，fts tags_text:cathedral = 0，--query cathedral 仍只回 doc
         ae db reindex-fts → 2
```

**生产库现状（`data/assets.db` 副本审计，0.5 s 扫 3,524 个 tag）**：

| | 值 |
|---|---|
| `asset_tags` 行数 | 131,207 |
| **FTS `tags_text` 缺失的 tag 数 / 行数** | **82 个 tag / 118 行**（`illuminated-manuscript` 7→0、`3d-render` 5→0、`canon-law` 8→5、`seal` 7→5、`cathedral` 2→0、`establishing-shot` 3→0、`bologna` 5→2 …） |
| 描述（32 条 `texts.body`） | 同样没进 FTS（只靠 LIKE 兜底才搜得到） |
| `ae db reindex-fts` 之后 | **0 个偏差**（7.7 s） |

这正是 agent 反馈的 ②：`--query cathedral` → 0 media（`media_hits 0`），`--tag cathedral` → photo 32 + plate 151。**第 10–11 轮「描述层」的核心收益（中文描述/主题 tag 可检索）在生产库里对英文词是失效的**，直到 reindex。

**建议**
1. 两处各加一次 `conn.commit()`（refresh 之后）；加一条**关闭连接后**再查 FTS 的回归测试（现有测试都在同一连接里查，所以没抓到）。
2. 加 `ae db check-fts`（我这段审计逻辑：逐 tag 比 `asset_tags` 计数 vs `tags_text:"tag"` 命中数，0.5 s；超阈值就提示 `db reindex-fts`），或把「FTS 行数 / tags 哈希」写进 `meta` 供 `db info` 报告漂移。
3. 现在就在生产库跑一次 `ae db reindex-fts`（幂等，7.7 s）。
4. 排查其它「commit 之后才 refresh」的调用点：`sidecars`/`optimize`/`relations`/`importer`/`cli`/`mcp` 都是 refresh→commit（正确）；只有 `adopt_manifest` 与 `adopt_okf` 两处反了。

### R15-2【P2】ASCII 词没有 LIKE 兜底，索引漂移对英文词完全不可见
CJK 词始终 OR LIKE，所以中文描述即使没进 FTS 也搜得到（`玫瑰窗` → photo 32 靠的是 `texts.body` 的 LIKE）；英文词只有 FTS 探针未命中才走 LIKE（`--substring` 可强制）。设计如此，但叠加 R15-1 就变成「中文能搜到、英文搜不到」的诡异现象。建议：探针命中但 `--tag <词>` 存在而 query 无 media 命中时给 hint；或把 `check-fts` 的漂移计数放进 `search` 的 `hints`。

### R15-3【P3】`ae similar` 对单个 seed 仍全量分桶（5.7M 候选对 / 3.8 s）
可只枚举 seed 所在的 8 个桶（与 `--near` 同一套桶，seed-only 过滤），降到毫秒级；现在正确但浪费。

### agent 反馈 6 条的核对

| # | 反馈 | 实测 | 处置 |
|---|---|---|---|
| ① | 在项目目录直接跑 `ae` 仍 `no database found` | 属实（R13-1 的设计）；但 **`uv run --directory <engine> ae …` 在 `/tmp` 下可用**（返回 32,476 assets），`SKILL.md:17-18` 已写 | 文档/UX：给全局 shim（`uv tool install -e .`）或在报错里直接给出这条命令；也可用 `~/.config/asset-engine/config` |
| ② | `--query cathedral` 0、`--tag cathedral` 命中 | **属实，根因 = R15-1**（FTS 缺 118 行） | 修 R15-1 + reindex |
| ③ | `--expand` 对 liberal arts / Abelard / lecture 仍空白 | 属实：`rules.SYNONYMS` 是 22 条硬编码中英词表（校徽/印章/玫瑰窗/手抄本/大学/教堂/修道院/巴黎/博洛尼亚/国王/学位/公司/法人/行会/哥特/中世纪/蜡封/契约/石头/拱顶/羊皮纸/泥金装饰） | 让词表可扩展（`~/.config/asset-engine/synonyms.json`，stdlib json；或文档写明用 `ae tag alias add` 扩），并把「库里没有该题材」与「同义词没覆盖」区分开（`media_hits 0` + `--tag` 也没有 → 多半是库覆盖问题） |
| ④ | Commons API 429 | 外部限流；`ae fetch` 仍不存在（`ae --help` 无 fetch） | 走 skill 的 web-fetch 配方（curl + `ae import --license --credit`）+ 退避/缓存；`ae fetch` 仍是可选的 P2 |
| ⑤ | plates 预览全是暗色 nocturne | 属实：21 个 plate 的 tag 全是 `style:nocturne, style:gothic, style:manuscript`（`plate-preview`/`plate-npz`/`plate-blend`） | **内容缺口，不是引擎缺陷**：重渲浅色版（L0，Blender 脚本已在 `公司概念anime/blender/`）→ `ae import` + `ae relate <新> <旧> variant-of`；引擎侧只需保证 `variant-of`/`sheet` 够用 |
| ⑥ | `--json` 行字段在帮助里没示例 | 属实：`search --help` 无 epilog；`contract.md:43-50` 有形状说明 | 在 `search --help` 加 6 行 epilog 示例（`{rows:[{asset_id,path,kind,category,tags,…}], hints, media_hits}`） |

## 3. 第十二轮评分：**8.5 / 10**（加权 8.78，因 R15-1 为 P1 且打在第 10–11 轮的核心收益上，暂不回到 9.0）

| 维度 | 权重 | 本轮 | 依据 |
|---|---|---|---|
| 架构与设计 | 15% | 9.5 | `search` 拆成 `_filter_where`/`_query_groups`/`search_response`；`similar` 复用 `--near` 的桶与 params；OKF 递归 + 块标量 + `--overwrite` |
| 数据正确性 | 20% | **8.5** | R14-1…R14-6 全修并实测；**扣 R15-1**：DB↔FTS 脱节 118 行（CLI 关闭连接回滚），属静默数据不一致 |
| 检索质量 | 20% | **8.0** | hint/`media_hits`、`--overwrite`、递归、块标量、`similar` 都生效；扣 R15-1（adopt 的 tag/描述对英文词不可检索）+ media-first 仍非默认 + 无语义检索 |
| 性能与规模 | 10% | 8.5 | `the` 0.18 s、CJK 0.39 s；`similar` 3.8 s（全量分桶，可优化） |
| 文档与契约 | 15% | 9.0 | contract 写了响应形状/OKF 契约/15 tools；扣：`--help` 无 JSON 示例（⑥）、`SYNONYMS` 扩展方式未写（③） |
| 测试 | 10% | 9.0 | 137 tests；扣：**没有「关闭连接后再查」的测试**（R15-1 因此漏网），也没有索引漂移测试 |
| 工程与演进 | 10% | 9.5 | R14 六项一次修完且都带测试；本轮按我的流程提醒改用 DB 副本验证（生产库未被触碰） |

加权：`0.15×9.5 + 0.20×8.5 + 0.20×8.0 + 0.10×8.5 + 0.15×9.0 + 0.10×9.0 + 0.10×9.5 = 8.78` → **8.5**（R15-1 修掉 + reindex 后回到 9.0）。

## 4. 拿到 9.5 的最短路径

1. **R15-1**：`adopt.py:113` / `okf.py:307` 之后各加 `conn.commit()`；加「关闭连接后查 FTS」的回归测试；加 `ae db check-fts`（0.5 s 漂移审计）；生产库跑一次 `db reindex-fts`。
2. **R15-2**：`--tag <词>` 存在而 query 无 media 命中时给 hint（把「索引漂移/词不匹配」显式化）。
3. agent ③：`SYNONYMS` 支持用户扩展（`~/.config/asset-engine/synonyms.json`）并在 `SKILL.md` 写明 `ae tag alias add` 这条扩展路径；⑥ `search --help` 加 JSON 示例；① 全局 shim 或在报错里给出 `uv run --directory` 命令。
4. **R15-3**：`similar` 只枚举 seed 桶。
5. ⑤ 属于内容侧：重渲浅色 plate → `import` + `relate variant-of`（引擎无需改动）。


---

# 第十三轮复审（提交 `1707804`，Round 12 · R15 修复）+ bm25 专题

`git show --stat`：144 tests（+7）；`asset_engine/` 7,540 行；新增 `db.check_fts()` / `ae db check-fts`（CLI + MCP）、`rules.synonyms()` 合并 `~/.config/asset-engine/synonyms.json`、`similar` 只枚举 seed 桶、`search --help` epilog、no-database 报错给出 shim 命令。生产库已 reindex（mtime 12-25 16:42）。

## 1. R15-1 / R15-2 / R15-3 与 agent ①③⑥ 复测

| 项 | 实测 | 结论 |
|---|---|---|
| **R15-1** adopt 后 FTS 落盘 | CLI `adopt-manifest`（32/32）→ **换新连接**查：`asset_tags cathedral = 2` 且 `fts tags_text:cathedral = 2`（修前 fts=0） | ✅ |
| `ae db check-fts` | `{tags_total: 3524, tags_drifted: 0, rows_drifted: 0, tags_overmatched: 45, row_delta: 0}`（45 是 `plate` vs `plate-preview` 这类 token 过匹配，单独计） | ✅ |
| 生产库 `cathedral` | 默认查询即回 **plate 151 + photo 32**（`media_hits 2`） | ✅ |
| R15-3 `similar` | 0.17 s（3.8 s → 0.17 s），`candidate_pairs 275`（只枚举 seed 的 8 个桶），asset 32 在 t=5 内 pairs 0（与全量模式一致） | ✅ |
| agent ③ 同义词扩展 | `~/.config/asset-engine/synonyms.json` 生效：`liberal arts --expand` → 3 行（trivium/quadrivium 桥）；`阿贝拉尔 --expand` → 3 行；**坏文件优雅降级**（`校徽` 仍 2 行） | ✅ |
| agent ⑥ help 示例 | `search --help` epilog 给出三条示例 + 完整 row 字段清单 | ✅ |
| agent ① 报错 | `error: no database found — …` + `hint: uv run --directory asset-engine/ ae <args>`（或 `uv tool install -e …`） | ✅ |
| R15-2 hint | 有行但全量 0 media 时按提交说明会点名两类原因；**但 0 行时（`--query oxford --tag cathedral` → rows 0）`media_hits: null`、hints 空**——恰恰是最需要指引的情况没有 hint | ⚠️ 小缺口（R16-1，P3） |

## 2. bm25 是不是架构瓶颈？（实测）

### 2.1 结论

**对拉丁词：bm25 不是主要瓶颈，调得也不错。** 我用 14 条「素材意图」查询构造了黄金集（期望 asset_id 由路径解析：rose-window / seal / bologna / book-of-hours / manuscript / gothic-architecture …），拉丁子集 8 条上：

| bm25 列权 (path, tags, facets, body) | MRR | R@10 |
|---|---|---|
| **(5, 8, 2, 1)（现值）** | **0.938** | **0.91** |
| (1, 1, 1, 1) 无权重 | 0.637 | 0.91 |
| (10, 20, 2, 1) / (20, 40, 4, 1) | 0.818 | 0.88 |
| (2, 10, 1, 0.5) | 0.773 | 0.88 |
| (1, 4, 1, 0.5) | 0.833 | 0.91 |
| (5, 8, 2, 0.2) / (5, 8, 2, 0.05) | 0.938 | 0.91 |

→ 现权重接近最优；body 权重从 1 降到 0.05 对素材类查询**没有影响**（长正文偏置可以在需要时直接调低）。

**真正的三个短板（都不是「bm25 算得慢」）：**

1. **CJK 命中 86–91% 没有分数**：`大学` 1,105 行里只有 **149 行**有 bm25（句首 token 命中 FTS），其余 956 行是 LIKE-only → `ORDER BY score IS NULL, score, asset_id` → **严格按 asset_id 递增**（已验证）。`玫瑰窗` 21 行里 5 行有分、`哥特 教堂` 46 行里 4 行有分。也就是说中文查询里 bm25 只决定开头一小撮行的顺序，其余是「数据库顺序」。**这是排名质量的最大短板。**
2. **没有意图先验**：文档靠长正文挤在前面；`--media` 是**过滤器**不是加权。我在引擎自己的候选列表（top-500）上做二次重排实验：加 `media×3` 把 **R@10 从 0.83 提到 0.98**；但朴素地加「tag 精确 +6 / basename +2.5」会把 **MRR 从 0.89 拉到 0.74**（同类资产同分后退回 asset_id）。结论：重排有用，但必须配黄金集调参，bm25 仍应作底分。
3. **性能瓶颈是 LIKE 兜底，不是 bm25**：`the` 0.18 s、拉丁 0.03–0.18 s；CJK 0.39 s 中约 0.16–0.19 s 是 `texts.body`（151 MB）全表 `LIKE '%词%'`。它随语料**线性增长**（10× 语料 → 每词约 1.8 s），而 bm25 只对命中行计分。

### 2.2 两个索引方案的实测（sqlite 3.53.1，本机可用 trigram）

| 方案 | 构建 | 体积 | 2 字 CJK | 拉丁子串 | 备注 |
|---|---|---|---|---|---|
| **CJK bigram**（写入时把 CJK run 切双字，另建一张 FTS） | 分词 3.3 s + 建索引 6.9 s | **249 MB**（原文 151 MB） | `石头` 197 = LIKE 197（**0 ms** vs 181 ms）；`大学` 1,105 = 1,105；`砌成` 9 = 9 | — | 3+ 字要转成 bigram 短语（`"玫瑰" "瑰窗"`），直接 `MATCH '"玫瑰窗"'` 得 0；bm25 可用（idf/tf 正常） |
| trigram tokenizer | 27 s | **719 MB** | **0 行**（2 字无法匹配） | `cathedral` 110 行 **3 ms**（LIKE 163 ms） | 只对 ASCII 有效，体积过大 |

→ **建议只对「描述层」建 bigram 索引**（`manifest_desc` / OKF `description` / caption + tags + path，量级几 MB），书正文继续 LIKE；全量 bigram（+249 MB）作为可选项。trigram 不值得。

### 2.3 改进建议（按性价比）

1. **给 LIKE-only 行合成分数**（最大质量收益、零索引成本）：用 `fts5vocab` 取 idf × 二值字段证据（tag 精确 > basename > body 命中），让那 86–91% 的未打分行不再按 asset_id 排。
2. **意图先验**：`--media` 由过滤器改为加权（或在有 media 命中时默认把 media 置顶），用 top-200 二次重排 + 黄金集调参。
3. **描述层 bigram 索引**：CJK 召回/排名与 LIKE 扫描一起解决。
4. **把黄金集写进 `tests/test_ranking.py`**（14 条素材意图查询 → 期望 id，断言 MRR/R@10 阈值）：目前**没有任何排序测试**，权重/重排改动没有安全网——我这份黄金集 10 分钟就能建好，是后续调参的前提。
5. 可选：body 列权降到 0.2（对素材查询无影响，降低长正文偏置）。

## 3. 第十三轮评分：**9.0 / 10**（加权 8.98）

| 维度 | 权重 | 本轮 | 依据 |
|---|---|---|---|
| 架构与设计 | 15% | 9.5 | `check_fts` 把「DB↔索引一致性」变成可巡检项；`similar` seed 桶；synonyms 可扩展；仍是零新依赖 |
| 数据正确性 | 20% | 9.0 | R15-1 修好并有「换连接再查」的回归测试；`check-fts` 0/0；生产库已 reindex |
| 检索质量 | 20% | 8.5 | cathedral 默认即回 photo/plate、hint/`media_hits`、同义词扩展；扣：CJK 未打分行仍按 asset_id、无意图先验、无排序测试 |
| 性能与规模 | 10% | 8.5 | `similar` 0.17 s；`the` 0.18 s；CJK 0.39 s（LIKE 占一半）；LIKE 随语料线性增长 |
| 文档与契约 | 15% | 9.0 | help epilog + row 字段、synonyms.json、报错给 shim 命令；扣：0 行时无 hint（R16-1） |
| 测试 | 10% | 9.0 | 144 tests；扣：无排序黄金集、0 行 hint 无测试 |
| 工程与演进 | 10% | 9.5 | R15 三项 + agent ①③⑥ 一次修完；生产库按建议 reindex；验证改用副本 |

## 4. 到 9.5 的最短路径

1. **LIKE-only 行合成分数**（idf × 字段证据）+ `tests/test_ranking.py` 黄金集（MRR/R@10 阈值）。
2. **意图先验**：`--media` 变加权 / 有 media 命中时默认置顶；用黄金集调参，别伤 MRR。
3. **描述层 bigram 索引**（几 MB），CJK 召回 + 排名 + 去 LIKE 扫描。
4. R16-1：0 行时也给 hint（`--tag` 存在但 0 行 → 提示 check-fts / synonyms / 库覆盖）。


---

# 第十四轮复审（HEAD 仍为 `1707804` · 无新提交）+ agent 第二轮反馈核对

本轮**代码没有变化**（`git log` 顶端仍是 Round 12 的 `1707804`，144 tests 全绿，只有 `REVIEW.md` 是我改的），所以这一轮是核对一线 agent 的第二轮反馈，并把「还卡着的点」量化成可执行的建议。

## 1. agent 说「更流畅了」的 5 条 —— 复核

| 反馈 | 实测 | 结论 |
|---|---|---|
| `--media` 约 0.07 s、不再混入文档 | `.venv/bin/ae search --media --query Paris` **0.04–0.06 s**（默认查询 0.04–0.05 s）；`--media` 结果 10/10 是 media kind | ✅ |
| `--query` 已命中 tag（cathedral 0 → #32/#151） | 默认查询 top-2 = plate 151 + photo 32，`media_hits 2` | ✅ |
| `--help` 补上 JSON 行字段与 hints | epilog 有三条示例 + 完整 row 字段清单 | ✅ |
| sheet / preview / checkout `--credits` 一次成功、6 张一步带出授权表 | 机制上轮已验证（3 张 → 1 link 真 copy + CREDITS 表 + `work_parts role=reference`） | ✅ |
| （隐含）索引漂移已消失 | `db check-fts` → `tags_drifted 0 / rows_drifted 0 / row_delta 0` | ✅ |

## 2. agent 说「仍卡」的 4 条 —— 量化

### ① 跨目录运行仍 `no database found`（hint 已明确，但还要 cd 或 `--db`）
实测报错与 hint 都在（`error: no database found — …` + `hint: uv run --directory … ae <args>` / `uv tool install -e …`）。这是**设计如此**（R13-1：不再静默建空库），但「每次都要 cd / `--db`」是真实的重复摩擦。
**R17-3【P3】建议**：`ae init` 默认把 DB 绝对路径写进 `~/.config/asset-engine/config`（`--no-save-config` 可关），或提供 `ae --save-config`；一次性设置后任何目录都能直接 `ae …`。也可以在仓库里放一个 `bin/ae`（`exec uv run --directory <repo> ae "$@"`）并写进 README。

### ② 历史图像覆盖不足 —— 要分成两件事
**(a) 库里真的没有**（覆盖缺口）：

| 查询 | 默认 | `--media` | 库里有什么 |
|---|---|---|---|
| `students` / `lecture` / `Notre Dame` / `Paris map` | 10 条全是 doc | **0 行**（`media_hits 0`） | 路径含 student/lecture/notre/map 的只有 47 条且 **photos 里仅 1 条**；tag 只有 `paris`/`king`/`map`；body 命中 670/954/35 全是文档 |

→ 只能走外部获取（D8）：`curl` + `ae import --license --credit`（或未来的 `ae fetch`）。**R17-4【P2】建议**：把「`media_hits 0` 且 hero 0」在 hint 里明确成「库里没有这类素材 → 去外部取并 `ae import` 回来」，而不是只说 `try --media`；skill 的 fetch 配方加**退避重试 + 按 URL sha256 本地缓存**（应对 ③ 的 429）。

**(b) 找得到但被书图淹没**（排序/意图先验）：

| 查询 | `--media` 结果构成 | 第一个 photo/plate/vector 的名次 | `--kind photo,plate` |
|---|---|---|---|
| `Paris` | 340 行 = **339 image（书图）+ 1 photo** | **第 33 名**（photo 54） | 1 行（54） |
| `king` | 83 行 = 76 image + 7 photo | **第 77 名**（前 76 全是书图） | 5 行 |
| `university` / `gothic` / `seal` / `rose window` | 已是 photo/plate 优先 | 1 | — |

**R17-1【P2】建议**：`--media` 内部加**分层先验**——hero（`photo`/`plate`/`vector`）得分 ×2，其余 media ×1；并在响应里加 `hero_hits`（photo/plate/vector 的全量命中数），让 agent 一眼看出「340 个 media 命中里只有 1 个是真素材」。
**原型实测**（在 `--media` 结果上乘 hero×2）：`Paris` 33 → **1**、`king` 77 → **1**，而 `gothic`/`seal`/`rose window`/`university` 仍是 1（**无回归**）。可另给 `--hero`（= `--kind photo,plate,vector`）作为显式入口。

### ③ Commons API 仍 429
外部限流，引擎无关。**建议**：skill 的 web-fetch 配方写明指数退避（如 1/2/4/8 s + 抖动）、`User-Agent`、按 URL 的 sha256 缓存已下载文件（避免重复请求），并把 429 明确成「外部限制，不是库的问题」；`ae fetch`（D8）仍是可选 P2。

### ④ `sheet` 只接受位置参数 `refs`
实测 `--help` 无 `--refs`（`grep -c -- --refs` = 0）。**R17-2【P3】**：`sheet` 加 `--refs`（`nargs="*"` 的别名，1 行），避免 agent 拼错位置参数；顺带 `--category/--kind/--query` 与 `refs` 同时给出时的优先级写进 help。

## 3. 本轮建议汇总

| 编号 | 事项 | 量 | 优先级 |
|---|---|---|---|
| R17-1 | `--media` hero 分层先验（×2）+ 响应加 `hero_hits`；可选 `--hero` | ~10 行 + 测试 | **P2**（实测 Paris 33→1、king 77→1，无回归） |
| R17-4 | hint 区分「库里没有（去外部取）」vs「有但被淹（用 `--kind photo,plate` / hero）」；fetch 配方加退避 + URL 缓存 | ~10 行 + 文档 | **P2** |
| R17-2 | `ae sheet --refs` 别名 | 1 行 | P3 |
| R17-3 | `ae init` 持久化 `~/.config/asset-engine/config`（或 `--save-config`）/ 仓库内 `bin/ae` | ~10 行 | P3 |
| 延续上轮 | LIKE-only 行合成分数、意图先验、描述层 bigram、`tests/test_ranking.py` 黄金集 | — | P2 |

## 4. 第十四轮评分：**9.0 / 10**（不变）

代码未变；agent 剩下的 4 个卡点里，**2 个是外部/覆盖限制**（Commons 429、库里没有 students/lecture/Notre-Dame/Paris map），**2 个是小 UX**（`sheet --refs`、配置持久化），外加 1 个我上轮已提的**意图先验**（R17-1，原型已证明有效）。检索质量仍 8.5（hero 先验与 LIKE-only 打分未做），其余维度与第十三轮相同。


---

# 第十五轮复审（提交 `a290afd`，Round 13）+ 发布前检查 + 语料中立化

## 1. Round 13 复测（rank score / bigram 描述层 / hero prior / zero-row hints / 同义词）

| 项 | 实测 | 结论 |
|---|---|---|
| schema v3 + `assets_desc_fts` | `DB_VERSION 3`，描述层索引 **11,850 行** | ✅ |
| LIKE-only 行合成分数（R13 §2.3） | `大学` 有分行 149 → **163**，前 5 = photo 56/57/145/63/92（不再按 asset_id）；`砌成` 首条 = photo 32 + plate 151；`玫瑰窗` = 32/33/151 | ✅ |
| hero prior（R17-1） | `Paris` 首个 hero 名次 **1**（`hero_hits 1`）、`king` **1**（7） | ✅ |
| zero-row hint（R16-1/R17-4） | `students` → `0 media hits … the corpus likely lacks this subject; broaden, --expand, or fetch externally (curl + ae import --license --credit)` | ✅（`hero_hits` 此时为 `null`，小瑕疵） |
| 同义词补充（agent ③） | `SYNONYMS` 增加 七艺/universitas/lecture/课堂/map/地图/Abelard/bull 等 | ✅ |
| **性能回归** | `大学` 0.39 s → **0.87 s**（合成分数逐行查 tag/body 证据） | ⚠️ **R18-6【P2】**：把证据查询改成按候选集批量（一次 `IN (...)` 取 tags/body），应能回到 ~0.4 s |
| tests | 157 passed | ✅ |

## 2. agent 新反馈「book 返回大量无标签 SVG」—— 复核

```
ae search --query book --media --limit 20
→ 20/20 vector，**全部无 tag**，文件名是 hash：
  <corpus>/3/Book_形式的宇宙/VE_Animation/media/texts/015f6582a5e98511.svg
→ 库里 100 个 vector 的 **路径**含 "book"（body 命中 0）→ 靠路径命中，hero ×2 把它们顶到照片前面
全库：1,116 个 SVG 里只有 **23 个有 tag**（全部有 body = SVG 源码）
```

**R18-1【P2】hero 应要求「已策展」信号**：`vector` 只有在「有 tag 或有描述（`manifest_desc`/OKF/caption）或非 hash 文件名」时才算 hero；否则退回普通 media。否则任何路径里带 "book"/"texts" 的批量产物都会压过真正的素材。
**R18-2【P2】「未策展批量」是一类问题**：hash 名 + 无 tag + 只有 body 的资产（SVG、缓存、导出物）会污染任何命中其路径的查询。建议加 `--curated`（有 tag ∨ 有描述 ∨ 有评分）与 `ae report uncurated`（列出无 tag/描述的资产数与样例）——这也是「策展覆盖率」指标（1,116 SVG → 23 已策展）。

## 3. 语料中立化：把「我们的标签」变成「用户的 taxonomy profile」

**现状盘点（写死的语料知识）**

| 位置 | 内容 | 对新用户 |
|---|---|---|
| `rules.py`（315 行） | `TOPIC_RULES` 11 个主题的正则（数学/神秘主义/物理/天文…）、`TOPIC_STYLES`、`BOOK_RE`/`PREVIEW_RE`（书图命名）、`ZH_DIRS`/翻译后缀、`MANIM_RE`、目录惯例（`fig/`、`figs/`、`media/videos/`、`partial_movie_files/`、`fonts/`、`soundfonts/`、`music/`、`anime*`、`fig-`/`anime-` 前缀）、`project_for`=顶层目录、`SYNONYMS` 30 条中英词 | 别人的素材没有这些目录/命名 → 主题=other、风格空、书图/渲染/翻译规则不触发；同义词是**我们领域**的词 |
| `adopt.py`（542 行） | assets_lib `manifest.jsonl` + DLM `.list-scan-*.json` 两个**语料专用**导入器 | 通用 manifest 仍可用；list-scan 对别人无意义 |
| `optimize.py` | `render-orphan` 依赖 manim 路径、`ocr-noise` 依赖 DLM 的 `ocr-candidate` 标签 | 规则不触发（安全），但也等于没有 |
| `formats.py` / `search.py` / `near.py` / `okf.py` / `sheet` / `checkout` | 通用 | ✅ 这些是真正可移植的部分 |

**结论**：引擎的**机制**是通用的（sha256 身份、扫描、提取、搜索、导入/导出、sheet、checkout、OKF、近似重复），但**分类知识**（主题/风格/目录惯例/同义词/hero 集合）是 DLM + anime-hack 语料调出来的。R18-1（hash 名 SVG 被当成 hero）就是这种错配的现成例子。README 现在写「classification ships a starter rule kit you edit」，但代码里是**写死**的，外部用户改不动（要改 Python 源码）。

**建议：taxonomy profile（可编辑的分类包）**

1. **默认中性**：不带 profile 时只按扩展名（`formats.py`）给 `kind/category/subtype`；不猜主题/书图/翻译/渲染；`SYNONYMS` 为空；`hero_kinds` 由 profile 定义（默认 `photo,plate`，或默认空）。
2. **`taxonomy.json`**（stdlib `json`，或 TOML + `tomllib`）：`topics`（name → 正则列表）、`conventions`（目录/文件名模式 → category/role）、`synonyms`、`hero_kinds`、`tag_namespaces`、`aliases`。
3. **加载顺序**：`--taxonomy` > `AE_TAXONOMY` > `<repo>/taxonomy.json` > `~/.config/asset-engine/taxonomy.json` > 内置中性默认。现有的 DLM 套件搬成 `profiles/dlm-math.json` 作为**示例**（`ae taxonomy use profiles/dlm-math.json`）。
4. **`ae taxonomy init [--root R]`**：从本地语料**推导**起始 taxonomy（目录名 → 候选 topic/project；扩展名分布 → kind；高频路径词 → 候选同义词；已有 tag → 命名空间），写成 `taxonomy.json` 供人/agent 修改；`ae taxonomy show` 打印生效规则与来源。
5. **agent 配方（写进 `SKILL.md`）**：`ae facets` + `ae taxonomy init` → 读样例路径 → 提出 topics/synonyms/hero_kinds → 写 `taxonomy.json` → `ae scan --reextract` → `ae sheet` 抽查。这样**标签由本地素材定义**，不是我们写死。
6. **语料专用导入器**：`adopt-manifest` 保持通用（JSONL：sha256/path/tags/license/credit/description…）；`adopt-listscan` 移到 `profiles/dlm-math/` 或做成 `formats.d/` 风格插件，核心只留 works/parts 的通用 API。
7. **optimize 规则**由 profile 声明（`render_globs`、`ocr_tag`），默认空 → 不产出提案（中性）。

**收益**：新用户 `uv sync → ae init → ae root add → ae scan → ae taxonomy init` 就能得到贴合自己素材的分类与检索；DLM/anime-hack 套件变成可选示例；同时解决 R18-1（hero 由 profile + 已策展信号决定）。
**成本**：`rules.py` 数据外置 + 加载器 + `taxonomy init`（~250 行）、`adopt-listscan` 搬家（~80 行）、两套测试（中性默认 / 示例 profile）。**这是发布前最值得做的一次重构**；若来不及，README 必须明确「分类规则是 DLM 示例，通用机制见 X/Y/Z」。

## 4. 发布前检查（GitHub）—— 实测

| 项 | 结果 |
|---|---|
| 工作区 / tracked | 54 个 tracked；`data/`、`dist/`、`.venv/`、`.DS_Store`、`__pycache__` **均未跟踪** ✓（只有 `REVIEW.md` 是我改的） |
| 历史 | 273 objects，无 `assets.db`/大 blob ✓；14 commits；无 tag |
| 密钥扫描 | 无（命中的都是 `tokenizer`/`token` 词）✓ |
| **干净克隆** | `git clone` → `uv sync` → **153 passed, 4 skipped**；4 个 skip 全是 `tests/test_ranking.py`（"real DB (data/assets.db) absent"）→ **排序黄金集在别人的机器上不会跑**。**R18-3【P2】**：改成自建 fixture 语料 + 期望 id，让它在任何环境都跑 |
| **打包** | `uv build` 成功；wheel 只含 `asset_engine`（28 项，无 tests/skill/data ✓）；**sdist 与 wheel 都没有 LICENSE 文件**（wheel dist-info 只有 WHEEL/entry_points/METADATA/RECORD）→ 违反 MITNC §1「license must travel with copies」。**R18-4【P2】**：让 uv_build 打包 `LICENSE`（sdist 也应带 `tests/`、`skill/`） |
| pyproject | 缺 `urls`（repository/docs/issues）、`classifiers`、`keywords`、`authors`；`license = "LicenseRef-MITNC-1.1"`（PEP 639 允许，**PyPI 会拒绝自定义 LicenseRef**；GitHub-only 无妨） |
| **许可证** | MITNC-1.1 = source-available、**非 OSI**、含 No-Capture / Excluded Parties → 对开源社区是**最大的采用障碍**。发布前请决定：换 MIT / Apache-2.0，或在 README 顶部一句话解释「为什么不是 OSI」 |
| 社区物料 | 缺 `CONTRIBUTING.md`、`CODE_OF_CONDUCT.md`、`SECURITY.md`、`CHANGELOG.md`、issue/PR 模板、git tag（`v0.1.0`） |
| CI | `uv sync` + `pytest` + `uv build` ✓（建议加 3.12/3.13 matrix） |
| **文档里的本地信息** | `REVIEW.md`（106 KB）与 `docs/reviews/rounds-1-9.md`（83 KB）含 `<root>/…`、`公司概念anime`、`anime-hack`、`DLM` → 公开发布前**脱敏或移出**（**R18-5【P2】**） |
| 冒烟 | 全新目录 `ae init --db ./x.db` OK（`init` 不支持 `--json`，README quickstart 未用到）；`bin/ae --version` OK |
| skill | 只在仓库里（wheel 不含）→ README 要写清「skill 需 clone 后 symlink」 |

## 5. 第十五轮评分：**9.0 / 10**（不变）+ 发布前必须处理 5 项

1. **R18-4** LICENSE 进 wheel/sdist（合规）
2. **R18-3** 排序黄金集自包含（否则别人跑不到）
3. **R18-5** `REVIEW.md` / `docs/reviews` 脱敏或移出
4. **许可证决策**（MITNC vs MIT/Apache-2.0）
5. **语料中立化**（taxonomy profile）——可排在首次发布之后，但 README 必须诚实说明「分类规则是 DLM 示例套件」

其余新增：R18-1（hero 需已策展信号）、R18-2（`--curated` / `report uncurated`）、R18-6（合成分数批量查询，把 `大学` 0.87 s 拉回 ~0.4 s）。


---

# 第十六轮复审（提交 `9e4fbc0`，Release prep · R18）—— 发布前最终检查

`git show --stat`：24 个路径；`asset_engine/` 8,027 行；**159 tests**；新增 `CHANGELOG.md` / `CONTRIBUTING.md` / `SECURITY.md`；`COMPARISON.md` 移除；README 重写（197 行）；`pyproject` 补 urls/classifiers/keywords/authors + `license-files` + sdist `source-include`；CI 加 3.12/3.13 matrix。

## 1. R18-1…R18-6 复测

| 项 | 实测 | 结论 |
|---|---|---|
| R18-1 hero 需已策展信号 | `book --hero` top-3 = **book-of-hours 照片**（116/35/34，各 18–24 个 tag），hash 名 SVG 降到第 4–5；`hero_hits 3` | ✅ |
| R18-2 `--curated` + `report uncurated` | `report uncurated` → `total 32476 / curated 18390 / uncurated 14086 / coverage_pct 56.6`（按 kind 分布）；`--curated` 过滤可用 | ✅ |
| R18-3 黄金集自包含 | 干净克隆 `git clone` → `uv sync` → **159 passed，0 skipped**（上轮 153+4 skip） | ✅ |
| R18-4 打包 | wheel 含 `LICENSE`（dist-info `License-File`）✓；sdist 含 `LICENSE`/`tests/`/`skill/`/`bin/ae` ✓（59 项） | ✅ |
| R18-5 脱敏 | tracked 文件里 **没有 `/Users/dino`** ✓（`REVIEW.md` 仍有 17 处 `公司概念anime`/`anime-hack`/`临时的测试` 这类**语料名**，可接受）；`rules.py` 去掉了 `8/fig`、`book_v2`、`analyst_berkeley` 等路径片段 | ✅（可选：语料名也换成占位） |
| R18-6 批量证据 | `大学` 进程内 0.87 s → 0.62 s（提交说明）；**CLI 实测 0.79 s**（rank score 前 0.39 s） | ✅ 改善但仍偏慢；可再把 LIKE 证据与 tag 证据合并成一次查询 |
| 社区物料 / CI | `CHANGELOG.md`/`CONTRIBUTING.md`/`SECURITY.md` ✓；CI 3.12/3.13 matrix ✓ | ✅ |

## 2. agent 第三轮反馈核对

### R19-1【P1】`bin/ae` 切换 cwd → 相对路径落到 engine 仓库（已复现）
```
$ cd /tmp/proj && <repo>/bin/ae checkout 1 --to ./out --credits ./CREDITS.md --db ./local.db
→ "to": "/Users/dino/Documents/Tools/asset-engine/out"
   "credits": "/Users/dino/Documents/Tools/asset-engine/CREDITS.md"
→ /tmp/proj/out 不存在；engine 仓库里多了 out/ 与 CREDITS.md
```
原因：shim 用 `exec uv run --directory "$REPO" ae "$@"`（`--directory` 会 **chdir**）。**已验证修法**：`uv run --project "$REPO"` **保留 cwd**（`cwd: /private/tmp/aetest/cwdtest`，`ae --version` 正常）→ shim 改一个词即可；`--db`/`--to`/`--credits`/`--out`/`--report` 等所有相对路径参数随之正确。
（本次复现还在 engine 仓库留下了 `out/` 与 `CREDITS.md` 两个未跟踪产物，需清掉。）

### R19-2【P2】shim 隐式把 `AE_DB` 指向 checkout 的生产库
`bin/ae` 在未设 `AE_DB`/config 时 `export AE_DB="$REPO/data/assets.db"`。对作者很方便，但**在别的项目里跑 `bin/ae import …` 会直接写进仓库的生产库**（跨项目污染）。建议：改成显式开关（`AE_SHIM_DB=1`）或只在该 DB 存在且 `AE_DB` 未设时**提示**而非静默采用；README 也要写明。

### agent ② `--expand` 对 students/school/scholar 仍 0 行 —— 是**语料覆盖**缺口，不是检索问题
实测：`students`/`school`/`scholar`/`student`/`lecture` 在 `--media` 下 `rows 0, media_hits 0, hero 0`；库里 media 资产的 **path / tag / body 命中均为 0**（只有 670 条 doc 正文含 "students"）。hint 现在准确指出「the term may lack coverage … or the corpus lacks this subject (fetch externally …)」。**结论：同义词表再扩也没用，缺的是素材**——这正是 D8（外部获取）要解决的；agent 本轮改走 Wikipedia REST media-list + Commons imageinfo 节流下载 5 张是正确路径。

### agent ③ Commons 限流
外部限制（`cirrussearch-too-busy`、429）。引擎侧无需改动；skill 的 fetch 配方已有退避，建议再补「优先 Wikipedia REST `media-list`、Commons `imageinfo` 带 `maxlag`/节流、失败换端点」这几条实战经验。

## 3. README 复核（内容已按建议重写，质量明显提升）

结构到位：hero + console 片段 → Why 三条 → 60 秒 Quickstart → Agent 集成（MCP 15 tools + skill + fetch/deposit）→ What it does 表 → Compared with 表 + Honest gaps → Boundaries → Extending → Status → Install → License（解释了 MITNC 的动机）。徽章、测试数（159）、工具数（15）与实际一致 ✓。

**但有两处与实际不符（发布前必须改）**

- **R19-3【P2】console 示例不是真实输出**：实跑 `ae search --media --query "rose window" --limit 3` → `#32 / #30 / #31`（三张 photo），`hints []`、`media_hits 4`、`hero_hits 4`；README 里写的是 `#32 / #151(plate) / #33` + `hint: 20 media hits … try --media`（既没有 plate 也没有 hint，而且已经用了 `--media` 就不该再提示 `--media`）。**示例必须用真实运行结果生成**（第一屏的可信度全在这里）。
- **R19-4【P2】“`ae init` persists the chosen path to the config file” 不成立**：实测 `HOME=<fake> ae init --db …/x.db` → **没有生成 `~/.config/asset-engine/config`**（另外 `init` 不支持 `--json`，会报 `unrecognized arguments`）。要么实现，要么删掉这句话。

## 4. 离「放上 GitHub」还差什么（最终清单）

**必须（发布前）**

1. **R19-1**：`bin/ae` 改 `uv run --project "$REPO"`（1 词），并清掉仓库里误建的 `out/`、`CREDITS.md`。
2. **R19-3 / R19-4**：README 的 console 示例换成真实输出；删掉或实现「`ae init` 持久化配置」。
3. **许可证决策**：MITNC-1.1 非 OSI（README 已解释动机，但对多数开发者/公司仍是硬门槛）——决定「保持 + 在 README 顶部说明」还是「换 MIT/Apache-2.0」。这是**最大的采用变量**，其余都是小修。
4. **语料中立化的诚实说明**（上一轮的 taxonomy profile 尚未做）：README 现在说「starter rule kit … extend it via synonyms.json / tag alias / formats.d」，但**主题正则、目录惯例（`fig/`、`zh/`、`media/videos/`、`music/`…）、hero 集合仍在 `rules.py` 代码里**，外部用户要改 Python。README 要么明说「主题/目录惯例是 DLM 示例，需改 `asset_engine/rules.py`」，要么把 profile 做完。

**建议（发布当天）**

5. `CODE_OF_CONDUCT.md`、`.github/ISSUE_TEMPLATE/`（bug / feature）、`PULL_REQUEST_TEMPLATE.md`；`git tag v0.1.0`；确认 `pyproject`/`README` 里的 `github.com/cooper-atelier/asset-engine` 已建好且分支保护/CI 绿。
6. 删掉空的 `assets/` 目录（或放一张 `ae sheet` 生成的联系表截图进 README——比任何 bullet 都有说服力）。
7. `REVIEW.md`（≈120 KB）+ `docs/reviews/rounds-1-9.md`（83 KB）：保留是可信度资产，但建议在 README 只链「摘要 + 最近三轮」，其余放 `docs/`。

**可选（发布后）**

8. R19-2（shim 的隐式 `AE_DB`）、R18-6 余量（`大学` CLI 0.79 s）、taxonomy profile、`ae fetch`、排序黄金集扩容。

## 5. 第十六轮评分：**9.0 / 10**（不变）

发布准备这一轮把 R18-1…R18-6 全部落地并验证（打包合规、干净克隆 159 passed 0 skip、脱敏、社区物料、CI matrix、README 重写）；新发现 2 个 P1/P2 都集中在「发布物料」上（shim 的 cwd、README 两处不实），修起来都是分钟级。机制层（身份/扫描/检索/导入导出/sheet/checkout/OKF/近似重复/测试体系）已经是同类里最完整的一档；**真正的门槛不在代码，在许可证与「分类知识是我们语料的」这两件事上**。

---

# 附录 I：README 怎么写更吸引人（含草稿）

**现状问题**：现在的 README 是**功能清单**（20 个 bullet，夹着 `R12-1`、`hero ×2`、`bigram` 等内部代号），没有「为什么用它」「给谁用」「60 秒看到结果」「和同类比」「不做什么」；许可证段落放在最后但 MITNC 非 OSI 这一点只在末尾出现。

**建议结构**（英文为主，可配 `README.zh.md`）

1. **一句话 + 真实会话片段**（第一屏就要让人知道它是什么、给谁）
2. **Why（3 条）**：agent 找得到（描述层 + CJK 召回 + hero 先验 + hints）；agent 用得放心（rights/provenance/lifecycle、提案式 optimize、只移不删）；零基础设施（Python + SQLite + Pillow，无 Docker/服务/模型权重）
3. **Quickstart（60 秒）**：`uv sync` → `ae init` → `ae root add` → `ae scan` → `ae search --media` → `ae sheet` → `ae checkout --credits`，每步一行 + 期望输出
4. **Agent 集成**：MCP 配置片段（Claude Code / Desktop）+ skill 安装（symlink）+ fetch/deposit 两条工作流
5. **能力矩阵**（表，每行「解决什么问题」，不写内部代号）
6. **和同类比**（客观表）：Hydrus / TagStudio / TagSpaces / Immich / PhotoPrism / Karakeep / czkawka / DVC / papis × 维度（本地优先、agent/MCP、语义检索、缩略图/UI、规模、依赖），并**诚实标注我们没有语义检索/缩略图/UI**
7. **边界（不做什么）** + L0 回填配方（`annotate --text-file`、`import`、`relate`）
8. **可扩展**：格式注册表 + `formats.d/`、taxonomy profile、OKF 描述层
9. **状态与已知限制**：v0.1、157 tests、LIKE 兜底随语料线性增长、排序黄金集、hero 需要已策展信号
10. **License**（说清 MITNC 不是 OSI）
11. 顶部 badges：CI、Python、license、tests

**草稿（第一屏，可直接改用）**

```markdown
# asset-engine

**A local, headless asset library that AI agents can actually search — and use safely.**

Point it at any folders. Every file gets a sha256 identity (hardlinked mirrors collapse into
one asset), the engine extracts what it can (dimensions, durations, text), keeps
rights/provenance next to the asset, and exposes one CLI + an MCP server so an agent can
find, preview and check out material with a credits trail. No Docker, no database server,
no model weights — Python 3.12 + SQLite + Pillow.

$ ae search --media --query "rose window" --limit 3
  #32   photo  03_rose-window-of-saint-roch…jpg   CC0   score -17.0
  #151  plate  nave_preview.png                  CC0
  #33   photo  04_an-introduction…1861.jpg       PD
  hint: 20 media hits in the full result set — try --media or --category photos|plates|svg

$ ae sheet --category photos --out sheet.jpg      # contact sheet, #id + license per cell
$ ae checkout 32 151 --to assets/historical --credits CREDITS.md   # copy out + rights table
```

**写作要点**

- 用**结果**而不是特性说话：每条能力配一句「agent 因此能做什么」。
- 内部代号（R12-1、hero ×2、bigram）不进 README，放 `AGENTS.md`/`contract.md`。
- 把「分类规则是示例套件（DLM）」写在 Why 之后、Quickstart 之前，避免用户误以为开箱即智能。
- 放一张 `ae sheet` 生成的联系表截图（比任何 bullet 都有说服力）。
- 明确「谁不适合」：要语义检索/缩略图/多用户/UI 的人 → 指向 Immich/PhotoPrism/Hydrus。

---

# 附录 A：素材格式覆盖（SVG / three.js / WebGL / MIDI / Strudel）

测试方式：合成语料 —
`webgl/{logo.svg, shader.vert, plasma.frag, lens.wgsl, scene.ts(three.js), index.html, model.gltf, model.glb, model.obj, shader.spv}`、
`music/{waltz.mid(手写 SMF：track name + text + tempo + 音符), groove.strudel, pattern.mjs, song.tidal, cover.jpg, notebook.ipynb}`。
scan → 看 `kind/category/subtype` + `width/height/duration_ms/mime` + `texts` + 搜索命中。

## A.1 现状表


| 素材 | 入库 | 内容可搜 | 分类（kind / category / subtype） | 备注 |
|---|---|---|---|---|
| **SVG** | ✅ | ✅ `椭圆曲线导论` 命中（去标签正文 37 字符） | `vector / svg / svg-diagram` | **width/height 为 NULL**（不读 `viewBox`/`width/height`）→ `--has-dims` 过滤漏掉全部 SVG；`<path d>`/渐变/动画不提取；不进 `--near`（dHash 只覆盖栅格图，`near.py:23`） |
| **three.js 代码（.ts/.js）** | ✅ | ✅ `getShaderTimeline` 与 `"shader timeline"` 都命中（camelCase 拆分） | `code` | `--project` 取顶层目录（如 `webgl`） |
| **内嵌在 .ts 模板字符串里的 GLSL** | ✅ | ✅ `uTime`、`gl_Position` → `scene.ts` | — | three.js 的常见写法走这条路，所以**代码形态的 WebGL 是可用的** |
| **独立着色器 `.vert/.frag/.glsl/.wgsl`** | 入库 | ❌ `fbm` / `textureSample` / `gl_Position` 在 `.frag/.vert` 上 0 命中 | `other / other / frag`（裸扩展名） | `extract.CODE_EXTS` 无着色器扩展 → 不进 `texts`、不进 FTS；`--kind code` 也筛不到 |
| **`.gltf`（JSON）/ `.obj`（文本）** | 入库 | ❌ `EllipticTorus`、`TorusKnot` 0 命中 | `other / other / gltf|obj` | `.gltf` 既不在 `TEXT_EXTS` 也不在 `DATA_EXTS` |
| `.glb` / `.spv` 二进制 | 入库 | — | `other` | 合理（二进制不解析） |
| 贴图 `.jpg/.png` | ✅ | — | `image` | 有尺寸、有 dHash、进 `--near` |
| **MIDI `.mid/.midi`** | ✅ | ❌ `Grand Piano`（track name）、`lyrics: elliptic curve waltz`（text 事件）搜不到 | `audio / music / midi`，`mime=audio/midi` ✅ | **`duration_ms` 为 NULL**（`extract.py` 只有 `mp4_duration_ms`/`mp3_duration_ms`/`wav_duration_ms`，无 SMF） |
| **Strudel `.strudel`** | 入库 | ❌ `sometimes` 等 0 命中（`groove` 只是路径 LIKE 命中） | `other / music / midi` | 扩展名没进任何表 → 无正文、无 kind |
| Strudel 写成 `.mjs` | 入库 | ✅ `bd*4` 命中 `pattern.mjs` | `other`（本应 `code`） | `.mjs` 在 `extract.CODE_EXTS` 里**但不在** `rules.CODE_EXTS` |
| **Tidal `.tidal`** | 入库 | ❌ | `other / music / midi` | 同 `.strudel` |
| **`.ipynb`** | 入库 | ❌ `elliptic_curve`、`椭圆曲线 notes` 0 命中 | `code / music / midi` | `rules.CODE_EXTS` 有 `.ipynb` ⇒ `kind=code`，但 `extract.CODE_EXTS` 没有 ⇒ **有 kind 无正文** |

## A.2 发现（按影响排序）

### A-1 `extract.CODE_EXTS` 与 `rules.CODE_EXTS` 两张表漂移，29 个扩展「有正文、无 kind」
`extract.CODE_EXTS` 有 29 个扩展不在 `rules.CODE_EXTS` 里：
`.tsx .jsx .mjs .cjs .css .scss .sass .html .htm .xml .toml .ini .cfg .conf .sql .swift .kt .lua .r .vue .svelte .php .dart .pl .jl .c .cc .bash .zsh`
→ 它们能搜（text 进了 FTS），但 `kind=other`，`--kind code` 过滤全部漏掉；反向只有 `.ipynb` 一处：`rules` 认它是 code，`extract` 不抽它（**A-2**）。
（`rules.KIND_BY_EXT` 由 `rules.CODE_EXTS` 生成，`extract` 只是索引侧，两表没人校验一致性。）

### A-2 `.ipynb` 是 `kind=code` 但正文完全不索引（A.1 表里实测）
Notebook 是 JSON，直接抽取 `cells[].source` 拼接即可（~10 行）；对数学/ML 语料这是高价值类型。

### A-3 `music/` 目录规则（`rules.py:245`）吞掉目录下**所有**扩展
```python
if ext in (".mid", ".midi") or parts[0] == "music":
    return "music", "midi"
```
→ 顶层 `music/` 下的 `cover.jpg` 成了 `kind=image, category=music, subtype=midi`；`notebook.ipynb` 成了 `code/music/midi`；`.strudel`/`.tidal` 也标成 `midi`。这条目录惯例在扩展规则**之前**生效，且不检查 ext。实测 `--category music` 返回 6 个文件全部 `subtype=midi`。

### A-4 独立着色器不索引（WebGL 的「资源形态」）
`.glsl .vert .frag .geom .comp .tesc .tese .wgsl .hlsl .metal` 不在 `extract.CODE_EXTS` → 无 `texts`、无 FTS、`kind=other`、`subtype` 回落成裸扩展名。实测 `fbm` / `textureSample` / `gl_Position` 在 `plasma.frag` / `shader.vert` 上 0 命中；只有写在 `.ts` 模板字符串里的才能搜到。

### A-5 `.gltf` / `.obj` 不索引
`.gltf` 是 JSON 文本（`.obj` 是文本网格）→ 节点名/网格名搜不到（`EllipticTorus` / `TorusKnot` 0 命中）。

### A-6 MIDI 只识别不索引：无 `duration_ms`、无 track name / text 事件
- 分类正确（`audio/music/midi`，`mime=audio/midi`）
- 但 `extract_asset` 对 `.mid/.midi` 什么都不做：`duration_ms` NULL；`FF 03`（track name）/`FF 01`（text）/`FF 05`（lyrics）里的可打印字符串没抽 → 搜 `Grand Piano` 0 命中
- `rules.AUDIO_EXTS` 有 `.sf2`（SoundFont）同样无处理

### A-7 Strudel / Tidal 文本不索引
`.strudel` / `.tidal` 不在任何扩展表 → 不入 FTS；写成 `.mjs` 才可搜（且 kind 又落回 `other`，见 A-1）。另外 `extract.AUDIO_EXTS` 含 `.flac/.ogg/.opus` 但没有对应 duration 实现（只有 mp3/wav），`duration_ms` 为 NULL。

### A-8 小瑕疵
- `.ts` 的 `mime` 被 Python `mimetypes` 猜成 `video/mp2t`（语法是 MPEG-TS 视频），`.obj` 猜成 `application/x-tgif` —— 出现在 `get`/`export` 里容易误读
- 未知扩展的 `subtype` 回落成裸扩展名（`frag`/`gltf`/`vert`），facet 面看不出「这是着色器 / 3D 模型 / 笔记本」

## A.3 最小改动建议（全部 ~40 行、零新依赖）

| 改哪里 | 加什么 | 修掉 |
|---|---|---|
| `extract.CODE_EXTS` | `.glsl .vert .frag .geom .comp .tesc .tese .wgsl .hlsl .metal .strudel .tidal .scd .ck .csd` | A-4 / A-7（文本进 FTS + 标识符拆分，`gl_Position` → `gl`+`position`） |
| `extract.CODE_EXTS` ↔ `rules.CODE_EXTS` | **让 `rules.CODE_EXTS = extract.CODE_EXTS`（单一来源）**，或加一条一致性测试 | A-1（29 个扩展 + `.mjs/.tsx/...` 的 kind） |
| `extract.TEXT_EXTS` / `rules.DATA_EXTS` | `.gltf` | A-5 |
| `extract.extract_asset` | `.ipynb`：`json.load` → `cells[].source` 拼接写入 `texts.body`（~10 行） | A-2 |
| `rules.category_for` | `parts[0] == "music"` 规则只对**音频/未知扩展**生效（或移到 by-extension 规则之后、加 `ext in AUDIO_EXTS` 守卫） | A-3 |
| `extract.extract_asset` | `.svg`：一条 regex 读根元素 `width/height/viewBox` → 填 `width,height`（~15 行） | SVG `--has-dims` 漏 |
| `extract` | `.mid/.midi`：扫 `MThd/MTrk`，抽 `FF 01/03/05` 的可打印串拼成 body（~15 行，进 FTS）；可选：`division` + `FF 51` tempo + 末事件 tick 算 `duration_ms`（~20 行） | A-6 |
| `rules.category_for` | 给 `.glsl/.vert/.frag/.wgsl` → `subtype="shader"`；`.gltf/.glb/.obj/.fbx/.stl/.usdz` → `kind="3d"`/`subtype`；`.ipynb` → `subtype="notebook"` | A-8 facet 可筛 |
| `extract` / `rules` | `.ts`/`.obj` 的 mime 用显式映射覆盖 `mimetypes` 猜测 | A-8 |

明确不做（保持边界）：SVG 栅格化/缩略图、SVG 进 dHash、`.glb`/`.spv` 二进制解析、`.sf2` 音色解析 —— 需要时把外部工具产物 `ae import` 成资产并用 `ae relate` 挂回去。

## A.4 一句话

**three.js / WebGL 的「代码形态」完全可用（.ts 全文 + camelCase 拆分 + 内嵌 GLSL 可搜）；「资源形态」（独立 `.glsl/.vert/.frag/.wgsl`、`.gltf/.obj`）入库但不索引、不可搜；SVG 可搜可 `--category svg` 但没有尺寸、只看正文；MIDI 认得出（`audio/music/midi`）但没有时长、内部文本不索引；Strudel/Tidal 文本不索引。** 另有两条结构性问题：`extract.CODE_EXTS` 与 `rules.CODE_EXTS` 漂移（29 个扩展 kind=other）和 `music/` 目录规则吞掉所有扩展（连 jpg/ipynb 都标成 `midi`）。以上都能用 ~40 行、零新依赖补掉。

---

# 附录 B：可扩充性——把「支持的格式」变成一张注册表

> 问题：以后出现新的数字资产格式（如 glTF/GLSL/MIDI/Strudel/ipynb…），能不能便宜地 cover？
> 回答：**应该做，但做「格式注册表 + 纯函数 extractor + drop-in 目录」，不做「插件系统」。**

## B.1 现状：加一个格式要改多少处

扩展名集合现在**分散在 6 个模块、19 处定义**（`grep -n "_EXTS = "` 可数）：

| 模块 | 集合 |
|---|---|
| `extract.py` | `IMAGE_EXTS` `VIDEO_EXTS` `AUDIO_EXTS` `CODE_EXTS` `TEXT_EXTS` `MARKUP_EXTS` |
| `rules.py` | `IMAGE_EXTS` `ANIMATION_EXTS` `VECTOR_EXTS` `VIDEO_EXTS` `CODE_EXTS` `DOC_EXTS` `EBOOK_EXTS` `FONT_EXTS` `AUDIO_EXTS` `DATA_EXTS` `ARCHIVE_EXTS` → 生成 `KIND_BY_EXT`，再被 `category_for()` 的一串 `if` 消费 |
| `near.py` | `IMAGE_EXTS`（dHash 候选） |
| `optimize.py` / `relations.py` | `RENDER_EXTS` |
| `extract.extract_asset()` | `if/elif` 分派链（`extract.py:253-283`：IMAGE→Pillow / VIDEO→mp4 box / `.mp3` / `.wav`） |
| `rules.category_for()` | 目录惯例（`music/` 等）先于扩展规则生效 |

**后果就是附录 A 的那几条**：两张 `CODE_EXTS` 漂移（29 个扩展 kind=other）、`.ipynb` 只在 rules 里、`.glsl/.strudel/.tidal` 没人管、`music/` 目录规则吞扩展。**不是忘了，是同一件事要在 N 个地方各写一遍，必然漂。**

## B.2 建议：一个声明式注册表（~120 行重构，零新依赖）

新建 `asset_engine/formats.py`，一行一个格式：

```python
@dataclass(frozen=True)
class Format:
    kind: str                      # image | vector | code | audio | video | data | doc | font | 3d | other
    category: str | None = None    # by-ext 默认 category（目录惯例在它之后覆盖）
    subtype: str | None = None
    text: bool = False             # body → texts.body + FTS（跳过标记？markup=True 走 strip-tags）
    markup: bool = False
    dhash: bool = False            # 参与 report duplicates --near 候选
    ext: str | None = None
    extractor: str | None = None   # extract.py 里的函数名（或 None）

FORMATS: dict[str, Format] = {}
def register(exts, fmt): ...
```

`extract_asset()` 的 `if/elif` 链换成一次查表：

```python
def extract_asset(conn, asset_id, abspath, ext=None):
    ext = ext or os.path.splitext(abspath)[1].lower()
    fmt = FORMATS.get(ext)
    res = EXTRACTORS[fmt.extractor](abspath) if fmt and fmt.extractor else ExtractResult()
    if fmt and fmt.text: res.text = read_body(abspath, fmt.markup)
    ...  # 写 updates / texts / meta 仍然只在这里
```

其余所有集合**从注册表派生**（单点真相）：

```python
# extract.py
EXT_SET  = lambda pred: {e for e, f in FORMATS.items() if pred(f)}
CODE_EXTS   = EXT_SET(lambda f: f.kind == "code")
TEXT_EXTS   = EXT_SET(lambda f: f.text)
IMAGE_EXTS  = EXT_SET(lambda f: f.extractor == "pillow_image")
# rules.py
KIND_BY_EXT = {e: f.kind for e, f in FORMATS.items()}
# near.py
IMAGE_EXTS  = tuple(sorted(EXT_SET(lambda f: f.dhash)))
# sidecars / optimize / relations 同样从 EXT_SET 取
```

**加 MIDI 的 diff 就从「改 5 个文件 + 1 条 if 分支」变成「加一行 + 一个函数」**：

```python
# formats.py
register(".mid", Format(kind="audio", category="music", subtype="midi",
                        extractor="midi_frames"))
# extract.py
def midi_frames(path):            # 纯函数：只读文件，返回 dict
    return {"duration_ms": smf_duration_ms(path), "text_body": smf_text_events(path)}
```

## B.3 三级扩展阶梯（按「重不重」分，别一上来就上插件框架）

| 级别 | 做什么 | 谁来做 | 现在有没有 | 例子 |
|---|---|---|---|---|
| **L0 外部回填**（首选，0 行代码） | 重活留在体外：SLM/OCR/exiftool/ffprobe 产出文本或 JSON，再喂给引擎 | 外部脚本 / agent | **已有**：`ae annotate <ref> --text-file <md>`、`ae annotate <ref> --meta '<json>'`、`ae import`、`ae import-sidecars`、`ae relate` | PDF→MD（SLM）、OCR、`.glb` 元数据、SVG 栅格化后的 png、GLSL 里提取的 uniform 列表 |
| **L1 注册表一行**（原生轻提取） | 纯 stdlib 能算的：dimensions / duration / text events / JSON 抽字段 | 改 `formats.py` 一行 + 一个纯函数 | 待做（B.2） | `.mid` 时长 + track name、`.svg` 宽高、`.ipynb` cells、`.gltf` 节点名、`.glsl` 正文 |
| **L2 drop-in 模块**（第三方格式，不碰核心） | `asset_engine/formats.d/*.py`（或 `~/.config/asset-engine/formats.d/`）里放一个 `register(...)` + `extract(path)->dict` 的模块，启动时用 stdlib `pkgutil.iter_modules` 自动 import | 使用方 | 建议加（~25 行 loader，try/except 隔离坏模块） | `.blend`、`.usdz`、`.psd`、`.heic`、`.fbx`、`.avif`、`.3mf`、`.abc` |
| ❌ 不做 | entry_points 插件 API、独立进程 extractor、沙箱、格式 DSL | — | — | 与「小体积 / 零基础设施」冲突；6 千行引擎不需要 |

**L2 的安全边界要写死**：drop-in 的 extractor 是**纯函数** `(abspath) -> {width,height,duration_ms,text_body,meta}`，只读文件、**不碰 DB、不写文件**；所有 DB 写入仍只在 `extract_asset()` 里。这样坏插件最多解析出错（`unreadable` 计数），不会损坏库。

## B.4 一致性守卫（防下一个 A-1）

`tests/` 加 4 条（都是几行）：

1. 每个 `FORMATS` 条目 `kind` 非空、`ext` 以 `.` 开头、大小写唯一；
2. 所有派生集合的来源都是 `formats.FORMATS`（`rules.CODE_EXTS == extract.CODE_EXTS` 断言）；
3. `text=True` 的扩展必须能在 `extract` 后拿到 `texts` 行（遍历注册表跑一遍）；
4. `subtype` 不许等于「裸扩展名」集合里未声明 subtype 的项（强制新格式写 subtype，facet 才可筛）。

另在 `skill/asset-engine/references/contract.md` 加一小节「新增格式的操作清单」（1. formats.py 加行 → 2. 选/写 extractor → 3. 补 4 条测试 → 4. 文档），让下一个加格式的人不用读 6 个模块。

## B.5 一句话

**要「可扩充」，先做的不是插件系统，而是把 19 处扩展名清单收成一张 `formats.py` 注册表 + 纯函数 extractor——它能同时消掉附录 A 的 4 条结构性 bug，并把「支持一个新格式」的成本从「改 5 个文件」降到「加一行 + 一个函数」。** 再往上最多给一个 25 行的 `formats.d/` drop-in 目录；插件 API / entry_points / 子进程沙箱都不必做，重格式一律走已有的 L0 外部回填（`annotate --text-file / --meta`、`import`、`relate`）。

---

# 附录 C：精简空间（不改变功能）

> **落地状态（第七轮，提交 7b41f39，21:39）：C.1 / C.2 / C.3 已交付** —— 引擎 6,299 → **6,049 行（−250，超估 −190）**，新增 `tests/test_dead_names.py` AST 守卫（101 tests）；唯一偏差是 C.2 的 `render=True` 下手过宽，见 R7-1。
>
> 结论：还能减，但空间在**死代码**和**文档**，不在架构。可立刻砍 ~190 行代码（3%）+ 少量重复，17 个模块的结构建议不动。
> 扫描口径：`git ls-files` 45 个文件；`asset_engine/` **6,299 行**、`tests/` 1,865 行、Markdown 共 **142 KB**（`REVIEW.md` 82 KB 最大）。未用名字用 AST 扫「模块级定义的引用计数 == 1」。

## C.1 零风险：死代码 ~190 行（删了功能不变）

| 位置 | 行数 | 证据（全仓库引用计数） |
|---|---|---|
| `model.py:41-177` 12 个 dataclass（`Asset/Location/Tag/Work/WorkPart/Relation/Rights/Provenance/TextRow/Collection/OptimizeRun/OptimizeProposal`） | **~137** | 只在 `model.py` 被定义，`asset_engine/` + `tests/` 里从未实例化/引用；真正在用的只有 `SOURCE_RANK`、`norm_tag`、`split_tag`、`tag_display`（`db.py` 与 `relations.py`/`search.py` 各 import 了后者）。删后 `model.py` 177 → ~40 行，`from dataclasses import dataclass` 也可删 |
| `db.py:250-262` `asdataclass` + `row_dict` | 13 | 从未被调用（`AGENTS.md:128` 模块表还写着 `asdataclass`，要顺手改） |
| `rules.py` `parse_rel`(96-110) / `normalize_license`(115-132) / `md_tags`(153-156) | 37 | 从 curation 管线 port 的「starter kit」残留，无人调用 |
| `optimize.py:34` `QUARANTINABLE = {"render-generated","render-orphan","ocr-noise"}` | 1 | 只定义没人读——quarantine proposal 现在由三个 `_rule_*` 各自直接产出 |
| `AGENTS.md` 模块表 | 2 | `model.py` 那行去 "dataclasses"，`db.py` 那行去 `asdataclass` |

**防再堆积**：在 `.github/workflows/ci.yml` 加一条 AST 守卫——扫 `asset_engine/*.py` 模块级名字，引用计数 == 1（只有定义）且不在白名单（`DROPINS_LOADED`、`_RASTER`、`PROTOCOL_VERSION` 等）即失败。

## C.2 小重复：~30 行（可选，单一出处）

| 重复 | 位置 | 做法 |
|---|---|---|
| `RENDER_EXTS = (".mp4",".mov",".gif",".webm")` 两份 | `optimize.py:31`、`relations.py:22` | 给 `formats.Format` 加 `render=True` 标志（和 `dhash=True` 同型）或移到 `formats.py`；否则加新渲染格式（registry 里 `.m4v`/`.mkv` 已是 video）要改两处 |
| 「primary path」查询散在 Python 侧 6 处（`search.py:70/452`、`sidecars.py:29`、`exporting.py:93` …）+ 内联 SQL `is_primary=1` ~8 处 | 多模块 | 抽 `db.primary_path(conn, asset_id)`（或 `primary_location`）；子查询里的内联保留。约 −15 行 |
| `cli.py:292` 跨模块用私有名 `search_mod._like_escape` | `search.py:37` / `cli.py:292` | 改名公开 `like_escape`（1 行） |
| `extract.py:426-434` 9 行 `register_extractor("name", fn)` 与上方 `def` 名一一对应 | `extract.py` | 可循环注册；已够短，可不做 |

## C.3 文档 / 仓库层面（不改代码）

- **`REVIEW.md` 82 KB** 是 45 个 tracked 文件里最大的（超过任何模块代码；markdown 共 142 KB vs Python 8.5k 行）。内容 = 6 轮复审 + 评分 + 附录 A/B/C。可选：把第 1–5 轮移进 `docs/REVIEW-archive.md`，根 `REVIEW.md` 只留摘要 + 最近一轮 + 评分 + 待办（~15 KB）。或保留（它是账本）。
- **`AGENTS.md` ↔ `skill/references/contract.md` 重叠 ~15–20 行**（`db gc` 选择条件、FTS 细节、schema 表各写一遍）：建议 `db gc`/FTS 细目只留 `contract.md`，`AGENTS.md` 留 1 行指针 + 不变量。
- `docs/references/` 已删 ✓；`COMPARISON.md` 21 KB 可留；`data/`、`dist/`、`.venv/`、`.pytest_cache/`、`.DS_Store` 都在 `.gitignore` ✓（根目录 14 KB `.DS_Store` 只是本地残留、未跟踪）。

## C.4 不建议「精简」的地方（会得不偿失）

- **17 个模块不合并**：`classify.py` 27 行、`__init__.py` 2 行；`classify→rules`、`exporting→cli`、`near→search` 合过去只少 3–4 个文件、省 ~50 行 import，换来的是职责边界模糊（`test_cli_mcp_parity`、`formats.py` 这类边界正是靠分模块守住的）。
- **CLI 20 个 `_cmd_*` ↔ MCP 14 个 `_tool_*` 的「看着重复」** 是两份契约，有 parity 测试守着；唯一能瘦的是从 argparse 生成 MCP JSON schema（−~100 行），但那不是纯删减（改代码生成路径），风险中等，单独评估。
- **`tests/` 12 文件 / 1,865 行**（`test_regressions.py` 43 KB 最大）是资产不是脂肪。
- `formats.py`（192 行注册表）、`skill/`、`LICENSE`、CI 都是刚需。

## C.5 量化

| 项 | 收益 | 风险 |
|---|---|---|
| 删 C.1 死代码 + 改 2 行模块表 + 加 AST 守卫 | **−~190 行**（引擎 6,299 的 3%） | 零（只删未被引用的定义） |
| 做 C.2 小重复（`RENDER_EXTS` / `primary_path` / 公开命名） | −~30 行 + 单一出处 | 极低 |
| 文档重组（REVIEW 82→15 KB 或归档 + AGENTS/contract 去重） | −~75 KB markdown | 零（只动文档） |
| 生成式 MCP schema（选项） | −~100 行 | 中（改生成路径，需 parity/fuzz 兜底） |
| 合并模块 | −~50 行 import | 不建议 |

**最终结果**：按 C.1 做（零风险）→ 引擎 ~6,110 行；再加 C.2 与文档整理 → 代码 ~6,080 行、根 `REVIEW.md` ~15 KB。

---

# 附录 D：从 repo 里挑资产 —— Deposit triage prompt 与实测

> 问题：让 agent 把 repo 里的「数据资产」放进 asset-engine，agent 怎么识别哪些可复用？需不需要 prompt？
> 答案：**需要 prompt**。引擎不提供「挑」的能力 —— `ae import` 只收显式路径，`--recursive` 是整目录全收（还会拍平）；`SKILL.md` 的 Deposit recipe 只有操作步骤（`works add` → `import` → `--report`），判据靠一句含糊的 "the project's own report lists used + new assets"。
> 实测对象：`~/Downloads/公司概念anime`（701 个文件 / 1.4 GiB），两个独立库 `/tmp/aetest/depo2a.db`（A 无 prompt）、`depo2b2.db`（B 有 prompt）。

## D.1 被测目录画像

| 层 | 内容 | 量 |
|---|---|---|
| 生成者（小） | `kit/*.py` 13、`episodes/*.py` 6、`audio/*.py` 7、`blender/*.py` 9、`tools/*`+`build.sh` 8、`STORYBOARD.md`/`README.md` | ~700 KB |
| 小输入 | `assets/music/*.mid`（Bach, Mutopia, 公有领域）12 + `SOURCES.md` | 228 KB |
| 清单/许可 | `assets/img/SOURCES.md`（95 行 URL+许可+作者）、`assets/music/SOURCES.md`、`FluidR3_GM.LICENSE` | 43 KB |
| **可再生成的产物** | `out/`：6 集 mp4 450 MB、`out/audio/*.wav` 259 MB、封面/图示 png、`out/timing/*.json` + `out/audio/*_report.json` | **687 MB** |
| 可再生成的中间物 | `assets/plates/*/*.npz` 218 MB + `.blend` 2 MB + preview png（由 `blender/*.py` 5–10 min/张渲染） | 220 MB |
| 缓存 | `assets/cache/fx` 287 png 111 MB + `assets/cache/tts` 175 mp3 7 MB（README 自写"可删"） | 118 MB |
| 大第三方（下载件） | `assets/img/*.jpg` 95 张 CC0 204 MB；`assets/fonts/*.ttf` 24 个 OFL 77 MB；`assets/soundfonts/FluidR3_GM.sf2` MIT **148 MB** | **429 MB** |

## D.2 迭代后的 prompt（v3，可直接贴 / 收进 `SKILL.md` 的 "Deposit triage"）

```text
把 <DIR> 里"值得长期保存、将来还能复用或能再生成作品"的文件收进 asset-engine。
目标：尽量小、尽量是源头（生成者），不是把目录搬一遍。

【先对每个候选问三问】
Q1 删了它，能不能用更小的文件重新生成？（A 能生成 B → 只收 A，不收 B）
Q2 它是不是"大而低杠杆"的第三方依赖？（A + C → B，A 很大 C 很小 → 只收 C；
   例如 148MB 音色库 + 228KB MIDI 生成音频：收 MIDI 和许可清单，不收音色库）
Q3 它是中间/缓存/锁/重复吗？
任一为"是" → 不收，写进"拟弃"清单并注明理由。

【要收】
- 生成者（最高优先）：脚本与工程 *.py *.sh *.js *.ts、分镜/文稿 *.md、配置/参数 *.json *.yaml *.toml、场景定义、Makefile
- 小体量的原始输入：不由代码再生的小素材 *.mid、词表、小图标、种子数据
- 溯源与许可：SOURCES.md、LICENSE、README（写清管线/依赖/许可）

【不要收】
- 可再生成的产物：out/ build/ dist/ exports/ 成片 *.mp4 *.mov *.wav 封面 渲染图 *preview* 缩略图 contact sheet
- 缓存与中间物：cache/ .cache/ tmp/ __pycache__/ *.npz 缓存 *.approx.json *-old* *_v1* *.bak
- 锁与工具配置：*.lock package-lock.json uv.lock package.json tsconfig* vite.config.* index.html pyproject.toml
  （例外：这个仓库本身就是库/包时，产物才是资产）
- 大第三方（>几十 MB 的 .sf2 .ttf/.otf 字体集、下载来的图库、模型权重）：只收它的 SOURCES.md / LICENSE / 清单
  （里面有下载地址与许可），并在报告中写明"已丢弃 + 许可 + 来源"
- 同名不同目录的文件不要用 --recursive 全拍平（会变 -2 后缀、丢结构）

【怎么做】
- 按组调用、保留目录结构：
  ae import <文件…> --root <R> --to <work>/<原目录> --role <generator|asset|source|licence|doc> --tag …
  [--license … --credit …]
- 第三方小素材必带 --license/--credit（从 SOURCES.md / LICENSE 抄）
- 最后 --report <deposit.json> 给用户审；不确定的 --tag value:review 并单独列出
- 先输出两行摘要（拟收 N 个 / X KB；拟弃 M 个 / Y MB，按原因分组）+ 明细，等用户确认再执行 import
```

## D.3 A / B 实测对比

- **A（无 prompt）**：`ae import <dir> --root corpusA --work 1 --recursive`
- **B（有 prompt）**：9 次分组 `ae import … --to <work>/<原目录> --role … --tag … [--license/--credit]`

| 指标 | **A 无 prompt** | **B 有 prompt** |
|---|---|---|
| 资产数 | **695**（+1 条 `already_present`：`cache/fx` 里两张同 sha 的 png 被内容去重） | **60**（= 695 的 8.6%） |
| 字节 | **1,514,889,211 B（1.51 GB）** | **839,437 B（0.84 MB）= 0.055%** |
| 目录 | **1 个**（`imports/公司概念anime/`，**全部拍平**） | **9 个**（保留原树） |
| 重名冲突 | **16 个被改成 `-2`**（`README-2.md`、`__init__-2.py`…） | 0 |
| work role | 695 个全是 `supplement` | `generator` 43 / `asset` 12 / `licence` 3 / `source` 2 |
| tags | 0 | generator 43、music 12、provenance 3、storyboard 2 |
| rights | **0** | 12 条 `Public Domain`（Bach MIDI，credit=Mutopia） |
| 耗时 | 2.5 s | ~2 s |

**A 的代价不是字节，是语义**：14 个子目录的层次没了、`README`/`__init__` 被改名、全部一个 role、OFL/公有领域许可证一条没记（以后没法合规复用、也没法「找生成者」）。

**B 收的 60 个**：`kit/*.py`+README 13、`episodes/*.py` 6、`audio/*.py` 7、`blender/*.py` 9、`tools/*`+`build.sh` 8、`STORYBOARD.md`+`README.md` 2、`assets/music/*.mid` 12、`SOURCES.md`×2 + `FluidR3_GM.LICENSE` 3。

**B 丢掉的 635 个（1,514,049,774 B）与对应规则**：

| 被丢 | n | 字节 | 是什么 | 规则 |
|---|---|---|---|---|
| `.mp4` | 6 | 450,542,173 | `out/ep*.mp4` | Q1：episodes+kit+audio+STORYBOARD 可重渲 |
| `.wav` | 6 | 259,526,664 | `out/audio/ep*.wav` | Q1：`audio/*.py` 重跑（`remix.sh` 30 s/集） |
| `.npz` | 7 | 218,278,873 | `assets/plates/*/*.npz` | Q1：`blender/*.py` 重渲（5–10 min/张，脚本只 136 KB） |
| `.jpg` | 95 | 204,209,945 | `assets/img/*.jpg`（CC0） | Q2：留 `SOURCES.md`（95 行 URL+许可+作者） |
| `.sf2` | 1 | 148,398,306 | `FluidR3_GM.sf2`（MIT） | **Q2 典型**：留 228 KB MIDI + 它的 LICENSE |
| `.png` | 302 | 146,852,702 | plates preview + cache/fx(287) + 封面 + illus_sheet + contact_sheet | Q1/Q3 |
| `.ttf` | 24 | 77,168,968 | `assets/fonts/*.ttf`（OFL，含两个 25 MB CJK） | Q2：可再下载；许可由 README 记（该 repo 无 fonts/SOURCES.md） |
| `.mp3` | 175 | 6,964,848 | `assets/cache/tts/*.mp3` | Q3：缓存（README 自写"可删"） |
| `.blend` | 7 | 2,032,198 | `assets/plates/*/*.blend` | Q1：`render_plate.py --blend` 可重生成 |
| `.json` | 12 | 75,097 | `out/timing/*.json` + `out/audio/*_report.json` | Q1：管线中间产物 |

（另有 2 个是 A 拍平撞名改出来的 `README-2.md` / `__init__-2.py`，B 里是 `README.md` / `__init__.py`，不算丢。）

**需要拍板的取舍**：`assets/img`（204 MB CC0 图）与 `assets/fonts`（77 MB OFL 字体）若想「离线也能重渲」就该收（→ 179 个文件 / ~282 MB）；默认按 Q2 丢、只留清单。建议 prompt 里带开关：*"除非用户明确要离线归档第三方大素材"*。

## D.5 检测出来的问题（引擎 / skill 侧）

| # | 问题 | 证据 | 建议 |
|---|---|---|---|
| D-1 | **`ae import --recursive` 会拍平目录** | 公司概念anime A：14 子目录 → 1 个、16 个重名改 `-2`（`README-2.md`/`__init__-2.py`…）；上一轮 pdoom A：155 文件进 1 个目录 | `import` 加 `--keep-tree`（~5 行：`rel = relpath(dirpath, 传入根)` 拼到 dest 下）；`help`/docs 明说 `--recursive` 拍平 |
| D-2 | **`ae import` 没有 `--dry-run`** | `contract.md` 写 "After user review"，但 `--report` 是**导入之后**才写；无法先出「拟收/拟弃」方案 | 加 `ae import --dry-run`（~15 行）：不落盘不入库，输出 `{would_import:[{src,dest,kind,category,sha,dedupe}], zero_byte_skipped, errors}` |
| D-3 | **`--work` 下默认 role=`supplement`** | A 695 个全 `supplement`；pdoom A 155 个全 `supplement` → 0 信息量 | 默认改 `asset`（1 行）或要求显式 `--role`；`SKILL.md` 给 role 词表 `generator/asset/source/licence/doc` |
| D-4 | **skill 的 Deposit recipe 只有操作没有判据** | `SKILL.md` 只有 "the project's own report lists used + new assets"，没说什么算资产 | 把 D.2 的 prompt 作为 **"Deposit triage"** 一节放进 `SKILL.md`（三问 + 要收/不要收 + 分组 `--to` + license 分批 + 先报告后执行 + 库例外 + 离线开关） |
| D-5 | **「大第三方只留清单」缺引擎落点** | B 里 24 个 OFL 字体的许可只能靠 README 一句话（该 repo 没 `fonts/SOURCES.md`） | 可选：agent 把「被丢弃的第三方大件 + 许可 + 来源」写进 `--report` 的 `dropped` 段（或 `ae annotate <清单> --meta '{"covers":[…]}'`），让用户审「丢了什么」 |
| D-6 | 重复 / 改名混在一起容易被误读 | A 的 `already_present:1` 是**内容**去重（`cache/fx` 两张同 sha png），16 个 `-2` 是**名字**冲突 | 两个机制都正确；`--to` 分组即可避免 `-2`；prompt 里写明 |

## D.6 怎么加（落地次序）

1. `SKILL.md` 加 **"Deposit triage"** 一节（D.2 的 prompt 精简版 ~25 行）+ `contract.md` Deposit 段补一句「先出拟收/拟弃清单再执行」。
2. **`ae import --dry-run`**（~15 行）——本轮实测里最值得的引擎小口子。
3. **`ae import --keep-tree`**（~5 行）+ 文档；或至少在 `--recursive` 的 help 里警告会拍平。
4. `--work` 默认 role `supplement` → `asset`（1 行）或文档明文要求 `--role`。
5. 可选：`--report` 加 `dropped` 段（agent 填：路径 / 字节 / 理由 / 许可），让用户审「丢了什么」。

---

# 附录 E：FAISS 架构对照 —— 能借什么，不能借什么（+ R10-1）

> 对象：`~/Downloads/faiss-main`（Faiss：C++ 稠密向量相似检索/聚类库，742 个源文件）。
> 问题：这套（推荐系统召回层常用的）向量检索架构对 asset-engine 有没有帮助、为什么？
> 结论：**库本身不引**（C++/BLAS/numpy，与「小体积 / 只 Pillow / 语义检索 L0 外置」冲突）；**架构范式有三层 asset-engine 已经同构、四层值得借**；顺着 FAISS 的 `nflip` 参数检查 `near.py` 时发现一个真 bug（**R10-1**）。

## E.1 Faiss 架构速览

| 抽象 | 作用 |
|---|---|
| `Index`（`faiss/Index.h`：`add / search / train / range_search / search_subset / add_with_ids`） | 所有索引类型的统一接口 |
| `index_factory(d, "IVF4096,PQ8")`（`faiss/index_factory.cpp`） | **一行字符串**描述索引类型与参数，可保存可复现（作者也说它不是全功能，调参仍要手动构造） |
| 粗量化器（k-means）→ `InvertedLists` 倒排表 → 精排 | 先分桶再算距离；`InvertedLists` 与搜索**解耦**（可 `OnDiskInvertedLists` mmap、可分片） |
| `IndexFlatCodes` / PQ / SQ / RaBitQ | **索引只存压缩码**，原始向量放外面 |
| `IndexBinaryHash`（b 位哈希 + `nflip` 翻转位）、`IndexBinaryIVF` | 二进制/汉明检索的 pigeonhole 方案，**召回上界由 `nflip` 显式给出** |
| `IDSelector` / `SearchParameters`、`search_subset` | 把过滤**下推**到候选集（不是取回再筛） |
| `range_search` | 阈值内**全部**返回（不是 top-k） |
| `IndexIDMap` / `add_with_ids` | 向量用**外部稳定 id**（不是数组下标） |
| `train()` / `add()` 分离 + `write_index/read_index`（可 mmap） | 训练产物（centroids）是独立可重载的 artifact |
| `contrib/`（`evaluation.py` recall@k、`ondisk.py`、`ivf_tools.py`、`big_batch_search.py`）+ `AutoTune`（nprobe） | 核心之外的**外挂评估/调参**工具 |
| `faiss/AGENTS.md` | 工程纪律：先写 Python 测试、`测试比改动长是坏信号`、**列出考虑过并否决的设计决定** |

## E.2 逐条映射到 asset-engine

| Faiss 范式 | asset-engine 现状 | 借不借 |
|---|---|---|
| `IndexBinaryHash` / multi-index hashing（pigeonhole） | `near.py` 把 64-bit dHash 切 **8 个 8-bit 块，任一相同即候选** —— **同一招**（d ≤ 7 必有同块） | ✅ 已验证方向对；但 Faiss 把「保证召回上界」做成显式参数（`nflip`），asset-engine **没显式化** → **R10-1** |
| `IDSelector` / `search_subset`：过滤与检索同层 | `search.py` 的 facet/tag/status 过滤是 SQL `EXISTS` 与 FTS 并列（不是取回再 Python 筛） | ✅ 已做对，Faiss 是这条的大规模版 |
| `range_search`（阈值内全返回）vs top-k | `--near --threshold N` 但结果被 `--limit` 截断，只靠 `truncated`/`total_pairs` | ✅ 可借：`--near --all` |
| `IndexFlatCodes`：索引只存 codes，原文在外 | `assets_fts` contentless + `texts.body` 存原文；`meta.dhash` 存码 | ✅ 已同构（说明「DB 真相源 + 索引派生」选对了） |
| `index_factory` 一行可存可复现 | `formats.py` 覆盖**格式**维度；**检索**维度没有：`dhash 64-bit / 8 块 / threshold / BUCKET_CAP` 全是代码常量 | ✅ 可借：near 参数写进 report/meta（`"dhash64,8x8bit,t=5"`） |
| `train()`/`add()` 分离 + 序列化 | dhash 缓存进 `meta`；若将来上 IVF/PQ，centroids 要能独立重载 | ✅ 到那一步再借 |
| `InvertedLists` 与存储解耦（OnDisk mmap） | `.ae/` sidecar 镜像 | ✅ 若向量多：codes 放 mmap sidecar |
| `IDMap`/`add_with_ids` 用外部稳定 id | `assets_fts.rowid = asset_id` | ✅ 印证（位置索引会因删除/重排失效） |
| `contrib/` 外挂 + `evaluation.py` recall@k + `AutoTune` | 没有召回/延迟度量；`formats.d/` 同形态 | ✅ 可借一个**一次性**脚本：全量平扫当 ground truth 算 `--near` 的 recall@k / 延迟曲线（不进产品） |
| **不借** | C++/BLAS/OpenMP/GPU、HNSW/NSG 图、PQ/OPQ/RaBitQ、e-means、分片 | ❌ 13.7k 图 × 64-bit dHash 用不上；依赖冲突；违反「小体积」 |

## E.3 R10-1【P3】`--threshold > 7` 静默漏召回（8×8-bit 分桶的 pigeonhole 上界没校验）

**复现**（在 `/tmp/aetest/r13.db` 上直接写 `meta.dhash` 造 4 张图）：

```
h1 = 0
h2 = bit(8i), i=1..7      → dist(h1,h2)=7，共享 byte0
h3 = bit(8i), i=0..7      → dist(h1,h3)=8，8 个 byte 全不同
h4 = 另一个

--threshold 7  → total_pairs 5   pairs 含 (1,2,7) ✓
--threshold 8  → total_pairs 5   ← h1-h3 距离 8 本该出现，但永远看不到
--threshold 20 → total_pairs 5   ← 一样静默漏；threshold 原样回显 20，无警告
```

**原因**：`near.py` 的分桶是「8 个 8-bit 块任一相同 → 候选」，由鸽巢原理只保证 **d ≤ 7**（8 块-1）内的对一定落在同一块；超过 7 的对可能 8 块全不同 → 永不进候选。`near_duplicates(threshold=…)` 没有校验、`commands.md`/`contract.md` 也没写上界。

**建议**（任选 / 组合）
1. `if threshold > 7: raise ValueError("threshold ≤ 7 (8×8-bit pigeonhole bound，与 --threshold 语义不符请改用 others)")`，或 clamp 到 7 + 在输出里 `threshold_effective`；
2. `contract.md` 写明「`--near` 的召回保证：汉明距离 ≤ 7（8×8-bit 分桶）；默认 5」；
3. 若要更大阈值：走 Faiss 的 `nflip` 思路（前 b 位哈希 + 翻转 n 位，保证 d ≤ n）或 k-means 粗量化（IVF），而不是把 8 块阈值往上调。

## E.4 可落地的 4 条轻量建议（都符合「小体积」）

| # | 建议 | 量 | 对应 Faiss 范式 |
|---|---|---|---|
| 1 | **R10-1**：`--threshold` 校验/文档（≤7） | ~3 行 + 1 测试 | `nflip` 把召回界显式化 |
| 2 | `report duplicates --near --all`（阈值内全返回，不按 `--limit` 截断） | ~10 行 | `range_search` |
| 3 | near 参数写进 report/meta：`{"near": {"dhash": 64, "blocks": "8x8", "threshold": 5, "bucket_cap": 1000}}` | ~5 行 | `index_factory` 一行可复现 |
| 4 | 一次性评估脚本（不进产品）：exact 平扫 = ground truth → 报 recall@k + 延迟（可放 `scripts/` 或测试里 skip） | ~40 行脚本 | `contrib/evaluation.py` + `AutoTune` |
| 5 | `AGENTS.md` 加「**已否决的设计**」一节（不引算法库/numpy、语义检索 L0 外置、不做 HNSW 图、不做多用户服务）+ 抄 Faiss 的两条：新索引类型先写测试、测试比改动长是坏信号 | ~10 行 md | `faiss/AGENTS.md` 的 Design Decisions |

## E.5 什么时候才真需要 Faiss 级的东西

按附录 B 的 L0/L2 边界：**只有当向量检索要进 engine 内部、且 ~100k+ 向量 × 384–1024 维 × 要求 <50 ms** 才需要；那时也应放体外（外部跑 embedding + FAISS，engine 只存 `asset_id ↔ 向量引用`）。现在：13,693 张图的 dHash 共 **110 KB**；即使上 384 维 float16 向量，13.7k × 384 × 2 B = **10.5 MB** —— SQLite blob + 精确点积就够，不引 numpy 不引 Faiss。

---

---

# 附录 F：资产包 triage 实测（`anime-hack/临时的测试`）+ R11-1 / R11-2 + 存储语义

> 目录：`<lib>/临时的测试`（553 个文件 / 217 MB，自带 `README.md` + `assets_manifest.json` 55 条 + `SOURCES.md` + `manifest.jsonl` + 3 个 `metadata.json` —— 本身就是一份「资产报告」）。
> 方法：对真实库副本 `ae import … --recursive --dry-run`；按《附录 D》三问挑出一份清单实际 `ae import` 到独立库 `/tmp/aetest/r15b.db`（未动真实库）。

## F.1 dry-run 对真实库（roots = `assets_lib` + `dlm`）

```
files 547 → would_import 510 + already_present 32 + zero_byte_skipped 5   (0.32 s)
already_present 32 = 27 张 CC0/PD/CC-BY 照片 (assets/images/*.jpg) + 5 张 plates preview
  → 它们在库里的真实位置是 assets_lib/library/photos/gothic/… 与 assets_lib/archive/company_concept/plates/…
  → sha256 一致 → 内容去重直接命中，不占新字节
空库对照：files 547 → would_import 542 / 224,114,624 B
```

## F.2 三问 triage：**收 53 个 / 24.9 MB；丢 489 个 / ~199 MB**

| 收（role / tag） | n | 字节 | 理由 |
|---|---|---|---|
| manifests（README、assets_manifest.json、SOURCES.md、images/manifest.jsonl、3×metadata.json、src/README、storyboard_suggestion）`licence / provenance` | 9 | 150 KB | 溯源、许可、用途 |
| generators（showcase_build.py、generate_diagrams.py、src/art 9、gen_narration.py、build_assets.py、generate_ink_title.py）`generator` | 14 | 266 KB | **Q1 生成者** |
| `assets/diagrams/svg/*.svg` `asset / diagram` | 10 | 8.1 MB | 图解矢量原件（png 是它栅格化） |
| `assets/art/*`（8 png + ornament svg）`asset / art` | 9 | 13.6 MB | 原创艺术交付物（见拍板①） |
| `assets/motion/`（3 mp4 + 3 poster）`asset / motion` | 6 | 2.46 MB | 小而可复用的动效模版 |
| `audio/narration.mp3` + txt/srt/meta/timing `asset|source / narration` | 5 | 316 KB | 旁白成品 + 文本/时间源 |

| 丢 | 量 | 规则 |
|---|---|---|
| `assets/cache/**`（fx 原始层/预览 37 + `diagrams_fonts` 3 个 ttf 28 MB + `*.prev.png`） | 51.7 MB | **Q3** 缓存/旧版；字体子集可重做 |
| `assets/src/vendor/ftlib`（fontTools 4.69.1，374 py） | 17.1 MB | **Q2** vendored 第三方（pip 可装，MIT）→ 只在 `src/README.md` 留一句依赖 |
| `showcase.mp4` | 27.5 MB | **Q1** `showcase_build.py` 14.5 KB 可重建（~75 s） |
| `assets/diagrams/png/` ×10 | 12.0 MB | **Q1** svg 栅格化产物 |
| `audio/narration.wav` | 10.0 MB | **Q1/Q3** 与 mp3（312 KB）同内容的无损版 |
| `showcase/frames` 15 jpg + contact_sheet + cover + showcase.srt | 5.2 MB | **Q1** 抽帧/生成；srt 与 `audio/narration.srt` 重复 |
| `assets/images/` 27 张 + `plates/*_preview.png` 5 张 | 82 MB | **已在库**（already_present）+ Q2 大第三方（清单已单独收） |
| `__pycache__` / `.DS_Store` / 5 个 0 字节 | — | Q3 |

**实际 import（独立库）**：**53 assets / 24,868,193 B**；`role`：asset 26（24.4 MB）/ generator 14 / licence 9 / source 4；`tags`：provenance 9 · generator 14 · diagram 10 · art 9 · motion 6 · narration 5；`rights`：`own-generated` ×1（narration.mp3）。
**A/B 对比**：A（无 prompt，空库）542 文件 / 224.1 MB / 拍平 1 目录 / 全 `asset` / 0 tags；真实库 A 510 / 150.2 MB；B 53 / 24.9 MB / 6 个子目录 / 4 种 role / 6 类 tag。

## F.3 三个要拍板的取舍

1. `assets/art` 13.6 MB：全留，或只留可复用 4 件（seal 1.5 + emblem 1.0 + 2 textures 3.7 + ornament 0.05 ≈ 6.2 MB），把 `title_card`/`chapter_*` 标 `role=source`。
2. `assets/diagrams/png` 12 MB：svg 已留、png 可栅格化 → 默认丢；要「拿来即用」就回加。
3. 已在库的 32 张：不占字节；要挂到本 work 跑一次 `ae import assets/images/*.jpg assets/images/plates/*.png --work <id> --role source`（`already_present` 分支写 work_part/元数据、不落盘）。

## F.4 存储语义：删掉源目录，会影响引擎里的资产吗？

**结论：取决于资产是怎么进引擎的；而且这次 `临时的测试` 从来没有进过真实库**（真实库 `locations` 在 `临时的测试` 下的条数 = **0**；那 32 个 already_present 的真实位置在 `assets_lib/…`，与临时的测试无关，删它不影响）。

| 进入方式 | 引擎里存什么 | 删/改源目录会怎样 |
|---|---|---|
| **`ae scan`**（root 直接扫原目录） | **只有一条 path 记录**（没有第二份数据，也不建链接） | 删文件 → 下次 scan 把 location 标 `note='gone'`；asset 失去最后一个 live location → `status='missing'`；默认 `search` 隐藏它，`--status missing` 仍可查，`get <sha/asset_id>` 仍能拿到元数据。**文件内容当然没了** |
| **`ae import`（默认 `--link hardlink`）** | 语料库目录里**多一个硬链接**（同 inode、两个名字；本次 53 个就是 `2 links`） | 删源目录只删掉一个名字，**数据还在**（inode 仍有引擎内那个链接）；反过来**改任一侧 = 改两边**（D-6/附录 D：所以生成物/可编辑件用 `--link copy`）；跨设备时自动退化 copy |
| **`ae import --link copy`** | **真副本**，完全独立 | 删源无影响；改源不影响语料 |
| **`ae import --link move`** | 源被移进语料库（只剩引擎内一份） | 源目录里没了（是移动，不是删除） |

补充：
- 想「删了源目录也不丢、也别共享 inode」：`ae import --link copy`（本次 53 个只有 24.9 MB，复制很便宜）。
- 即使文件没了，**元数据仍在**（sha256、tags、rights、relations、work 归属）；`ae report missing` 分 `truly_missing` 与 `superseded`；`ae db gc` 只收 `missing ∧ superseded`（被原地改文件顶掉的旧版），**不会**清「文件丢失」的资产记录。
- 本次我在 `/tmp/aetest/root15b` 里那 53 个是硬链接到 `临时的测试` 的（临时库 `r15b.db`，可随时删）—— 删源目录后它们也还在 `/tmp`；这不涉及你的真实库。

## F.5 本轮测出的 2 个 bug（均 P3，都在 `adopt-manifest`）

### R11-1【P3】JSONL 里混入非 dict 行 → `AttributeError` traceback
```
ae adopt-manifest weird.jsonl        # 含一行 "just a string" 或 [1,2]
AttributeError: 'str' object has no attribute 'get'   (adopt.py:65, sha = row.get("sha256"))
```
`adopt_manifest` 假设每行 `json.loads` 结果都是 dict；已有 `bad_lines/bad_line_numbers` 机制，补 `if not isinstance(row, dict): bad_lines += 1; continue` 即可（修完这条，`assets_manifest.json` 这种「对象包裹」的 JSON 也会被计成 bad line 而不是崩）。

### R11-2【P3】`adopt-manifest` 不认 manifest id → 这份 32 行清单 **matched 0 / unmatched 32**
```
ae adopt-manifest 临时的测试/assets/images/manifest.jsonl
→ {rows: 32, matched: 0, unmatched: 32, bad_lines: 0, unmatched_samples: [null, null, null]}
```
原因：`adopt_manifest` 只按 `sha256 → path/archive_path/source_path` 解析；这份清单的 `source_path` 带 `assets_lib/` 前缀（按 root join 找不到），也没有 `sha256`；而它的 `source_asset_id`（`photos/gothic/03_rose-window-…jpg`）**正好等于真实库里的 `assets.meta.manifest_id`**（`ae get photos/gothic/03_…jpg` → asset 32 能命中）。
建议：resolve 里补一条 `json_extract(meta,'$.manifest_id')=?`（依次试 `source_asset_id` / `id`）。
如实说：那 27 张照片在库里已有 1,342 条来自 assets_lib manifest 的标签；这份清单更值钱的是 `suggested_use`（文章段落映射）→ 更适合 `annotate --meta` 或 work note，而不是 adopt。

---

---

# 附录 G：为什么 agent「用不上素材」—— 检索质量专项（+ OKF 评估）

> 触发问题：让 agent 从引擎里取素材做创作时，它用得很少。是**找不到**还是**没有合适的**？
> 方法：真实库副本 `/tmp/aetest/real16.db`（32,476 assets）+ 28 个创作型查询（中 16 / 英 12）+ 受控复现 + 修复验证。
> 结论：**两者都有，但「找不到」是主因，且可修**；OKF 能帮上的是「描述层」，不是检索本身。

## G.0 本轮代码状态（回归检查）

HEAD 仍是 `67408ff`（第九轮），本轮**没有新提交** → `uv run pytest tests/ -q` = **117 passed**，`asset_engine/` 6,260 行；R9-1/R9-2/R10-1/R11-1/R11-2 仍未修（都是 P3）。本附录只新增检索侧的发现。

## G.1 库里到底有什么（先回答「有没有合适的素材」）

| kind | n | 对「做一条新视频」的可复用性 |
|---|---|---|
| image | 12,755 | 绝大多数是 DLM 的**书图**（`category=figures`，10,079 带 `book-figure`）——参考/示意，不是可直接用的画面素材 |
| doc | 9,986 | 文章/章节 md、txt —— 文本素材 |
| video | 6,236 | manim 渲染成片 —— **可由脚本重渲**（附录 D 的 Q1） |
| vector | 1,116 | SVG 图解 —— 可复用 |
| animation | 836 | gif |
| data / code / other | 787 / 370 / 234 | — |
| **photo** | **95** | 公司概念那套 CC0/PD 照片 —— **最像「素材」的一类** |
| **plate** | **21** | Blender 图版预览 |
| font / music / soundfont | 24 / 12 / 1 | 字体 / Bach MIDI / FluidR3（148 MB，Q2 丢） |

→ 真正「拿来就能用」的画面素材只有 **photo 95 + plate 21 + vector 1,116 ≈ 1,232 个（3.8%）**。所以「没有合适的素材」这部分**确实存在**（库里 96% 是书图/成片/文本）。
元数据覆盖：18,390 个资产有 ≥1 个 tag；12,049 个有正文；可视资产 14,823 个里 **2,123 个既无 tag 也无正文**（自由文本只能靠路径命中）。

## G.2 「找不到」的四个实测原因

### R12-1【P1】中文召回只有 10–30%：FTS 前缀探针一旦命中，就放弃 LIKE 回退（CJK 词在句中全部丢失）

受控复现（`/tmp/aetest/r17.db`）：

```
a.md  大学不是石头砌成的，而是由誓约砌成。
b.md  石头墙与拱顶。
ae search --query 石头   → 1 条（只有 b.md）      ← a.md 正文里明明有「石头」
ae search --query 砌成   → 1 条（a.md，探针未命中 → 走 LIKE 回退）
```

原因：`search.py:333-341` 对每个词先 `MATCH '"term"*'` 探针，**命中就只用 FTS**；`unicode61` 把中文按「整段（到标点/空白）」切成一个 token，所以只有**句首**的词能前缀命中，句中的词永远搜不到；探针一旦在别的行命中，LIKE 回退就被跳过。

真实库量化（14 个常用词；`texts.body` LIKE vs FTS 前缀）：

| 词 | FTS 前缀 | body LIKE | 漏掉 |
|---|---|---|---|
| 大学 | 142 | 1,085 | **943** |
| 学位 | 39 | 388 | 349 |
| 巴黎 | 301 | 801 | 500 |
| 教堂 | 125 | 346 | 221 |
| 国王 | 100 | 363 | 263 |
| 公司 | 40 | 250 | 210 |
| 石头 | 31 | 195 | 164 |
| 契约 | 164 | 227 | 63 |
| 蜡封 | 0 | 3 | 0（探针未命中 → LIKE 生效） |
| **合计** | | | **2,921 行次** |

LIKE 全表扫一个词约 **0.18 s**（147 MB 正文）。
**建议**：① 中文词（或所有词）**始终 OR 上 LIKE**（`--substring` 可关）；或 ② 入库时把 CJK 切成**双字 bigram** 另写一列 `text_cjk`（标准做法，查询也转 bigram 短语），彻底解决句中词；或 ③ 至少在 `search` 输出里给 `recall_hint`（探针命中时提示「仅前缀匹配」）。

### R12-2【P1】跨语言缺口：中文查询命不中英文 tag/路径的可视素材

28 个创作型查询（top-10）：

| 语言 | 查询数 | top-10 命中 | 种类分布 | **至少出现 1 个 photo/plate 的查询** |
|---|---|---|---|---|
| 中文 | 16（哥特 教堂、玫瑰窗、中世纪 手抄本、蜡封、巴黎大学、博洛尼亚、学位、公司概念、法人、行会、修道院…） | 86 | doc 80 · data 5 · code 1 | **0 / 16** |
| 英文 | 12（gothic cathedral、rose window、medieval manuscript、wax seal、bologna、corporation、guild、book of hours…） | 120 | doc 83 · **photo 35** · font 1 · image 1 | **8 / 12** |

库里带中文的 tag 只有 **46 个**（3,281 条 asset_tags），photo 的 tag 全是英文（`rose-window` `church` `gothic` `quebec`…）。`--query 公司概念` 只回 2 个 doc；`--query company concept` 回 9 张 photo。
**修复验证**（临时库 `real16c.db`）：给 95 张 photo 加一个中文 tag `玫瑰窗` + `refresh_fts` → `--query 玫瑰窗` 立刻回 photo；再写入中文描述正文（模拟 caption）→ `--query "哥特 教堂"` 的 top-5 全是 photo。**即：只要描述/标签里有用户语言的词，检索就能命中——缺的是内容，不是能力。**

### R12-3【P2】文本压倒素材：bm25 默认列权，长正文把图片挤出去

英文查询的 top-10 里 doc 仍占 83/120（`wax seal`/`abbey`/`illuminated`/`gothic cathedral` 全是 doc）。`bm25(assets_fts)` 未给列权重（`search.py:366`），`text_body` 又长又全，天然压过只有几个 tag 的图片。
**建议**：`bm25(assets_fts, w_path, w_tags, w_facets, w_body)`（如 5/8/2/1），或加 `--media` 预设（`--kind photo,plate,vector,image` + 排序偏向有 tag 的可视资产），或把「找素材」与「找文本」拆成两个入口。

### R12-4【P2】可视素材没有「描述」：最值钱的检索文本在清单里，但没进引擎

`ae get` 一张 photo：tags（英文短词）+ rights（CC0 + credit）+ `meta.extract`/`manifest_id`/`dhash`，**没有任何自然语言描述**。
而 `临时的测试/assets/images/manifest.jsonl` 里每张都有 `title` / `description` / `suggested_use`（中文、含文章段落映射）—— 但 ① `adopt-manifest` 只认 `sha256/path/archive_path/source_path`（**R11-2**：这份清单 matched 0）；② 即使匹配上，`adopt_manifest` 也**不读** `title/description/suggested_use`（`adopt.py` 只取 category/kind/subtype/topic/project/width/height/license/credit/attribution/publishable/source_path/tags）。
**建议**：`adopt-manifest` 把 `title`/`description`/`suggested_use`（以及 `assets_manifest.json` 的同名段）写进 `texts.body`（+ `meta.manifest_desc`），并补 R11-2 的 manifest-id 解析 → 这批中文描述立刻变成可检索文本。

### R12-5【P2】没有「词表/分面」入口，agent 只能靠猜

`ae --help` 没有 `facets`/`topics`；`--kind` 只收单值；topic 是 `rules.py` 里的**闭集**（geometry 10,643 / math 6,142 / analysis_dynamics 4,761 / physics 3,784 / sacred_geometry 2,620 / … 共 15 个），project 是路径派生的（`8`、`5`、`重整化`、`4/Doctor Euler`…）。agent 不知道这些值就无法用 `--topic/--project` 过滤；只有 `ae tags --query company` 这类**猜词**才偶然发现 `company-concept-asset`（96 个）——「浏览式」能命中，「自由文本式」命中不了。
**建议**：`ae facets [--field topic|project|kind|category|subtype|tag] [--json]`（值 + 计数，~25 行），并在 `SKILL.md` 的 Find 配方里写「先 `ae facets` 看有哪些 topic/project/tag，再 `--query`」。

### R12-6【P2】语义/相似检索缺位（对照附录 E）

没有「找和这张图像的」入口（`--near` 只做 dHash 近似重复，不是语义相似），也没有 caption/OCR。对 116 个 hero 资产（photo+plate）做一次 VLM caption（L0，写进 `texts.body`）成本极低、收益最大。

## G.3 诊断结论：agent 为什么用得少

1. **合适素材本来就少**（3.8%）——真实约束；
2. **中文查询既召回低（R12-1，漏 70–90%）又跨不过语言（R12-2，0/16）**，所以 agent 看到的多是 doc 而不是 photo/plate；
3. **即使英文命中，top-10 也被 doc 占满**（R12-3），agent 以为「没有图」；
4. **图片没有描述**（R12-4）、**没有分面入口**（R12-5）→ agent 不知道该搜什么词；
5. 于是 agent 退回到「自己生成/去别处找」，符合观察到的现象。

## G.4 OKF（Open Knowledge Format）评估

**事实核对**（v0.3，2026-11-18 Google Cloud Blog 发布；规范在 `open-knowledge-format/open-knowledge-format`；v0.1 2026-06、v0.2 2026-07 加入信任信号；DataHub 等已出文档）：
- bundle = **一个目录的 Markdown + YAML frontmatter**；**concept = 一个 `.md` 且 frontmatter 有非空 `type`**；非 `.md` 文件是 asset；`index.md`（目录清单/bundle 元数据）与 `log.md`（变更史）是保留名；以 `.` 开头的文件不属于 bundle。
- frontmatter：`type`（必需）、`title`、`description`（一句话摘要）、`resource`（底层资产的规范 URI）、`tags: [...]`；四个家族：**provenance**（`sources[]`：`resource/title/author/usage_count/last_modified/usage_window`）、**trust**（`verified[]` 事件 → unverified / machine-confirmed / human-reviewed）、**freshness**（`stale_after`）、**lifecycle**（`status: draft|stable|deprecated`、`superseded_by`）；**attested computation**（executor / attester / receipt）；扩展键允许；时间戳 RFC 3339。
- **Non-goals 明确写了**：不定义类型分类法、**不规定存储/服务/查询基础设施**、不替代领域 schema。

**判断**

| 问题 | OKF 能解决吗 | 为什么 |
|---|---|---|
| R12-1 CJK 召回 | ❌ | OKF 不管索引/查询（明确 non-goal）；这是 FTS 探针逻辑 |
| R12-2 跨语言 | ⚠️ 间接 | OKF 不做翻译/同义；但它把 `description` 标准化了——**描述用用户语言写**，检索自然命中（已验证：写中文正文后 `哥特 教堂` 回 photo） |
| R12-3 排序 | ❌ | 无检索层 |
| **R12-4 缺描述** | ✅ **最大价值** | 「每个 concept 一句话 `description` + `tags` + `resource` 指向资产」正是引擎缺的那层；标准形状、可 git diff、agent 可写 |
| R12-5 缺入口 | ✅ 部分 | `index.md` = 给 agent 的导航页（有哪些 topic/project/hero 集合、怎么搜）——「library guide」 |
| 溯源/信任/新鲜度/生命周期 | ✅ 映射良好 | `sources[]` ↔ `provenance`+`rights`；`status`/`superseded_by` ↔ `lifecycle`；`verified[]`/`stale_after` ↔ 现在没有的「谁核过/何时过期」 |
| 互操作 | ✅ | `.ae/*.json` 是私有格式；OKF 是公开标准，别人能读 |

**代价与风险**：① 32k 个 concept = 32k 个 `.md`（每个 1–2 KB ≈ 50 MB，可接受），**真正的成本是生成描述**（L0：VLM/LLM 批量；先做 116 个 hero + 1,116 个 SVG 就够）；② 会变成**第二个磁盘镜像**——必须和 sidecar 一样「DB 是真相源，OKF 只是镜像」，写回只走显式 `adopt-okf`（幂等）；③ `type` 分类法 OKF 不管，引擎要自己定（`type: Asset` + 扩展键 `kind/category/subtype`）；④ 不解决排序与召回，别把它当检索方案。

**建议（按性价比）**

1. **先修 R12-1**（P1，检索正确性）：CJK 词始终 OR LIKE（或 bigram 列）。~5 行 + 测试。
2. **R12-4**：`adopt-manifest` 读 `title/description/suggested_use` 写 `texts.body` + 修 R11-2（manifest-id 解析）。~15 行。
3. **R12-2**：给 hero 集合补中文 tag/描述（L0 一次性）+ `--query` 的同义扩展（复用 `tag_aliases`：`--expand`）。~20 行。
4. **R12-5**：`ae facets`（值+计数）+ `SKILL.md` Find 配方改成「先 facets 再 query」。~25 行 + 文档。
5. **R12-3**：`bm25` 列权 + `--media` 预设。~10 行。
6. **OKF**：作为**描述层的进出口形状**，不做存储——`ae export-okf [--root R] [--only-tagged]`（每资产一个 `.md`：`type: Asset`、`title`、`description`、`tags`、`resource: <path>`、`sources[]` ← rights/provenance、`status` ← lifecycle）+ `ae adopt-okf`（读回 `description`/`tags` → `texts.body`/tags，幂等）+ 一个手写的 **library guide bundle**（`index.md` + 每个 topic/project 一页：有什么、怎么搜、哪些是 hero）。~120 行，纯文本、零依赖。
7. **R12-6**：对 116 个 hero 做 VLM caption（L0，`annotate --text-file`），立刻让「找一张玫瑰窗的图」变成可能。

## G.5 一句话

**agent 用不上素材，7 成是检索问题（中文召回漏 70–90%、中英跨语言 0/16、doc 压倒图片、图片无描述、无分面入口），3 成是库里真的只有 3.8% 适合直接用。OKF 值得采用，但它的价值在「给每个资产一段标准化的、可交换的描述 + 给 agent 一个 index.md 导航」，不在检索本身——检索要先修 R12-1/R12-2/R12-3。**

## G.6 附：本轮数据与复现

```sh
export AE_DB=/tmp/aetest/real16.db          # data/assets.db 的副本
uv run ae search --query 石头 --json        # vs sqlite3 … "select count(*) from texts where body like '%石头%'"
uv run ae search --query 玫瑰窗 --json      # 只回 doc；--query "rose window" 回 4 张 photo
uv run ae tags --query company --json       # company-concept-asset (96)  ← 浏览式才看得到
# 受控复现：/tmp/aetest/r17.db（a.md 句中含「石头」、b.md 句首含「石头」）
# 修复验证：/tmp/aetest/real16c.db（95 张 photo 加中文 tag + 中文描述后，中文查询回 photo）
```

---

# 附录 H：结合一线 agent 实操反馈的改进方向

> 反馈来源：`<project>/asset-engine使用反馈.md`（2026-12-25，做完第 01 集后写的，7 条摩擦 + 1 张优先级清单 + 自我批评）。
> 我把每条都在真实库副本上核对了一遍，结论：**方向基本正确，但有两条诊断被「表格输出截断」误导了**；再与附录 G 的实测合并成 8 个改进方向。

## H.1 反馈逐条核对

| # | agent 的说法 | 实测 | 结论 |
|---|---|---|---|
| 1 | 默认全库 `--query` 被 1 万条 DLM 文档淹没（`oxford`/`university`/`seal` 首屏全是文档） | `ae search --query oxford --limit 5` → 5/5 都是 `docs`（`07-bibliography.md`…）；`--category photos --query seal` → 5 张 photo（79/81/80/83/82） | ✅ 属实（= 附录 G 的 R12-3） |
| 2 | 「photos 缺少主题标签，现有标签几乎只有 `style:gothic/…`」 | photo **平均 14.1 个 tag**；79 号有 `seal municipal middelburg impression guild city`，32 号有 `rose-window church quebec roch saint window`，54 号有 `university paris doctors meeting` | ⚠️ **不属实**——是**非 JSON 表格只显示前几个 tag**（`style:editorial-print,style:gothic,…`）造成的误判（→ **R13-2**）。真正缺的是**中文/同义词**（R12-2）与库里没有的题材 |
| 3 | 没有 `ae sheet`/`preview`，浏览 95 张要自己写 PIL 联系表 | 属实（引擎无任何出图命令） | ✅ 属实，视觉选材最大摩擦 |
| 4 | 取用→裁切→署名没有闭环（`ae path` → `cp` → 手写 CREDITS） | 属实；引擎有 `export-sidecars`/`import`，没有 checkout | ✅ 属实 |
| 5 | CLI 不在 PATH；默认 DB 相对 cwd | `which ae` → 无；`DEFAULT_DB = "data/assets.db"`（`cli.py:30`）；**在别的目录跑 `ae stats` 会静默新建空库并返回 0** | ✅ 属实且比反馈更严重（→ **R13-1**） |
| 6 | `--json` 输出结构未写明（实际是 list） | 属实（`search` 返回数组） | ✅ 属实，小 |
| 7 | 本地库没有英国/巴黎校徽与大学古印，只能上 Wikimedia Commons；建议 `ae fetch` | 路径含 oxford/cambridge 的有 897 条（全是文档），tag 里 `oxford/cambridge/coat/arms/crest/shield` 只有 1 个 → 确实没有纹章题材 | ✅ 属实（库覆盖问题 + 需要外部获取入口） |
| — | 自我批评：没先 `--category photos` 过滤、没先翻既有素材包（`临时的测试/assets/art` 里有 `seal_universitas.png`/`ornament_divider.png`） | 与 `SKILL.md` 的 Find 配方对照：配方只写 `search --query … [--category …]` → `get` → `path` → 复制，**没有「先看有什么类别 / 先看已有资产包 / 先出联系表」** | ✅ 流程问题，但**配方本身也该把这些写成第一步**（skill 改动零成本） |
| — | 「32,476 assets / 6.5 GB / 95 photos / 1,716 images / 1,119 svg / 6,870 animations」 | `sum(bytes)`=6.57 GB ✓；95 photos ✓；1,719 `category=images` ✓；1,116 svg ✓；6,781 `category=animations` ✓ | ✅ 数字对，但 **kind 与 category 计数不同**（`kind=image` 12,755 ≠ `category=images` 1,719）→ 命名重叠易混（→ **R13-3**） |

## H.2 合并诊断：三个层次

1. **库里没有**（真实约束）：纹章/校印/古印这类题材本地确实缺；能直接用的画面素材只有 3.8%（附录 G.1）。
2. **找不到**（检索）：中文召回漏 70–90%（R12-1）、中英跨语言 0/16（R12-2）、文档压倒图片（R12-3）、图片无自然语言描述（R12-4）、无分面入口（R12-5）。
3. **看不见 / 用不顺**（呈现与流程，本次反馈的重点）：表格截断（R13-2）、无联系表/预览、无 checkout、CLI 不在 PATH、默认 DB 相对 cwd 会静默建空库（R13-1）、kind/category 命名重叠（R13-3）、`--json` 形状没写、skill 配方没把「先看类别、先看已有包、先出联系表」写成第一步。

## H.3 八个改进方向与方法

### D1 检索默认「素材优先」（对应反馈 #1、R12-3）— P0
- `ae search --media`（预设：`kind IN (photo,plate,image,vector,animation,video,font,music)`，并把 `tags_text/path` 的 bm25 列权调高：`bm25(assets_fts, 5.0, 8.0, 2.0, 1.0)`）——~10 行。
- `--kind` 支持多值（逗号/重复）；`--exclude-kind doc`。
- 当 `--query` 有值且未指定 category/kind、结果里可视资产为 0 时，输出加一行 `hint: 0 media hits — try --media or --category photos|plates|svg`（JSON 里放 `hints` 数组）——~6 行。
- 验证：`oxford`/`seal`/`university` 在 `--media` 下首屏含 photo；黄金集测试。

### D2 召回正确性（对应 R12-1、R12-2、反馈 #2 的真实缺口）— P0
- **R12-1**：CJK 词始终 OR LIKE（或 bigram 列）；`--substring` 可关。~5 行 + 召回黄金集测试（「body 含该词的资产必须出现」）。
- **同义/多语言 `--expand`**：把查询词经 `tag_aliases`（已存在）扩展成 OR；再附一份可编辑的中英词表（`rules.py` 或 `skill/references/synonyms.md`：`校徽↔coat of arms/arms/crest/shield`、`印章↔seal/matrix/bulla/sigil`、`玫瑰窗↔rose window`、`手抄本↔manuscript/codex`、`大学↔university/studium`…）——~25 行。
- 验证：加中文 tag 后 `--query 玫瑰窗` 命中（已验证）；`--query 校徽 --expand` 命中 `seal`/`arms` 类。

### D3 可发现性（对应 R12-5、反馈 #1/#6 与自我批评）— P0
- **`ae facets [--field category|kind|subtype|topic|project|tag] [--json]`**：值 + 计数（+ 每类一个样例 id）——~30 行。
- **kind/category 命名重叠**（R13-3）：`--kind` 接受 category 别名（`--kind photos` ≡ `--category photos`），或在 `facets`/help 里并列展示两套并注明差异。
- **`SKILL.md` 的 Find 配方重写**（零代码，最高性价比）：
  1. `ae facets` 看有哪些 category/kind/topic/project；
  2. 找画面：`ae search --media --query … --limit 20 --json` → `ae sheet` 出联系表 → 选中 id；
  3. `ae get <id> --json` 看 rights/lifecycle → `ae checkout <id> --to assets/historical --credits CREDITS.md`；
  4. 库里没有 → 外部获取（见 D8），并把新素材 `ae import` 回去；
  5. 开工前先列已有资产包（`ae works list` / 项目里的 `assets/`、`assets_manifest.json`）。
- 可选：OKF 的 `index.md` 当 library guide（附录 G.4）。

### D4 视觉浏览（对应反馈 #3）— P0
- **`ae sheet <refs…> | --category photos [--query …] --out sheet.jpg [--cols N] [--thumb 256]`**：Pillow 拼联系表，每格标 `asset_id` + license + 短标题（basename 去前缀）——~70 行，零新依赖（Pillow 已在）。
- **`ae preview <ref> [--json]`**：打印主路径 + 尺寸 + rights（脚本可读）；可选 `--open` 调系统查看器。
- 验证：`ae sheet --category photos --out /tmp/s.jpg` 生成 95 格联系表；id 可直接回填 `ae get`。

### D5 取用闭环（对应反馈 #4）— P1
- **`ae checkout <ref…> --to <dir> [--credits CREDITS.md] [--work <id> --role reference] [--link copy]`**：`copy`（不是 hardlink）+ 写 `rights` 段（Markdown 表格追加：文件、标题、license、credit、source_url、asset_id、sha256）+ 记 work part（消费记录）——~70 行。
- 与 `ae import` 互为逆操作：`import` 收进来、`checkout` 取出去，都带 rights。

### D6 元数据补齐（对应 R12-4、R11-2、反馈 #2）— P1
- `adopt-manifest` 读 `title`/`description`/`suggested_use` 写 `texts.body`（+ `meta.manifest_desc`）；resolve 补 `meta.manifest_id`（R11-2）——~15 行。立刻让 `临时的测试/assets/images/manifest.jsonl` 的中文描述可检索。
- hero 集合（95 photo + 21 plate）补 `subject:*`/中文 tag：L0 一次性（用那份 manifest 的 tags + 人工/模型补中文）——不需要改引擎。

### D7 工程可用性（对应反馈 #5/#6）— P1
- **R13-1**：默认 DB 解析改为 `AE_DB` → `~/.config/asset-engine/config`（`db = …`）→ 向上查找含 `pyproject.toml`+`data/assets.db` 的仓库根；**都找不到就报错**（只有 `ae init` 建库），杜绝「在项目目录跑出空库」。
- 全局 `ae`：`uv tool install -e .`（或 `pipx`）/ 在 `~/bin` 放 wrapper；README 写一行。
- `--json` 形状写进 `--help`/README（`search`/`tags` 返回**数组**；`get`/`stats` 返回对象）。
- **R13-2**：表格输出改 basename + `tags(+N)`（或 tags 全列），path 不再左截断；README 提醒 agent 用 `--json`。

### D8 外部获取（对应反馈 #7）— P2
- 轻量版（零代码）：`SKILL.md` 给配方——`curl -L <url> -o tmp/x` → `ae import tmp/x --root R --license "CC BY-SA 4.0" --credit "<作者/来源 URL>" --tag …` → rights/provenance 自动入库。
- 引擎版（可选，~60 行，stdlib `urllib`）：`ae fetch <url> --root R --license L --credit C [--source-url U] [--filename N]`：下载 → sha256 去重 → 复用 import 管线 → 写 `rights` + `provenance(source_path=url)`。**边界**：不做爬虫、不做 Commons API 客户端（API 由 agent 自己调），只做「给定 URL + 许可声明 → 入库并留痕」。

## H.4 优先级与排期

| 优先级 | 项 | 量 | 风险 |
|---|---|---|---|
| **P0** | D2 R12-1（CJK OR LIKE）+ 黄金集测试 | ~5 行 + 测试 | 低 |
| **P0** | D1 `--media` + bm25 列权 + `--kind` 多值 + hint | ~20 行 | 低（改默认排序，需回归） |
| **P0** | D3 `ae facets` + `SKILL.md` Find 配方重写 | ~30 行 + 文档 | 低 |
| **P0** | D4 `ae sheet` / `ae preview` | ~90 行 | 低（Pillow 已在） |
| **P1** | D6 adopt 读描述 + R11-2 | ~15 行 | 低 |
| **P1** | D5 `ae checkout --credits` | ~70 行 | 低 |
| **P1** | D7 R13-1 默认 DB + 全局 shim + `--json` 文档 + R13-2 表格 | ~30 行 + 文档 | 低（R13-1 改默认行为，要迁移说明） |
| **P2** | D2 `--expand` 同义词 + 词表 | ~25 行 | 低 |
| **P2** | D8 `ae fetch`（或先只写 skill 配方） | ~60 行 / 0 | 中（引入网络） |
| **P2** | R13-3 kind/category 别名 | ~5 行 | 低 |

## H.5 与前面附录的关系

- 附录 G 的 R12-1/R12-2/R12-3/R12-4/R12-5 = 本附录 D2/D1/D6/D3 的技术根因；一线反馈补上了**呈现与流程**层（R13-1/R13-2/R13-3 + sheet/checkout/shim）。
- 附录 D 的 Deposit triage 解决「怎么把素材收进来」，本附录 D5/D8 解决「怎么把素材取出去 / 从外部补进来」——三者合起来才是闭环：**fetch → import（triage）→ search（media-first + facets）→ sheet → checkout（credits）**。
- 附录 E 的 `--near` 是「找相似」的基础；`ae sheet` 让「看」成为可能，两者结合可做「看图选相似」。

## H.6 一句话

**一线 agent 的反馈与我的实测高度吻合，但两条诊断（"照片没有主题标签""默认检索没问题"）其实是呈现层误导：表格截断了 path/tags，而默认 DB 相对 cwd 会静默建空库。改进方向按「召回正确性 → 素材优先的默认检索 → 可发现性（facets + skill 配方）→ 看得见（sheet）→ 取用闭环（checkout）→ 元数据补齐 → 工程可用性 → 外部获取」排，前四项都是几十行、零新依赖。**

---
