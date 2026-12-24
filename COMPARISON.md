# asset-engine 与现有开源项目的对比

> 对比日期：2026-12-24 · 被测版本：`asset-engine 0.1.0`（5,168→6,564 行，schema v2）
> 前提：本 repo 定位是**纯 engine**（小体积、单依赖 Pillow、无服务栈）；PDF→MD 由专门的 SLM 体外完成，
> 所有「重活」（解析/OCR/缩略图/embedding/服务端/远端/UI）都不进 engine、也不作为建议。
> 说明：asset-engine 的设计明显受 Hydrus / TagStudio / Omeka S / TagSpaces 影响，
> 所以本文把「借」和「独有」分开写，并补上媒体智能类（Immich/PhotoPrism/karakeep）、去重类（czkawka）、
> 数据版本类（DVC）、文献管理类（papis）这几条它没对标过的线——这些家只作为**参照物**，不是 roadmap。

---

## 1. 对比对象一览

| 项目 | 形态 | 与 asset-engine 重合的部分 | 它明显更强的地方 |
|---|---|---|---|
| **Hydrus Network** (`hydrusnetwork/hydrus`) | 桌面 GUI（Python/Qt）+ 服务端，单用户 | sha256 文件身份、命名空间标签、重复检测、tag siblings/parents、客户端 API | 标签体系的深度（siblings/parents/tag repo）、感知级重复（visually similar 自动裁决）、下载器/订阅、客户端-服务器同步 |
| **TagStudio** (`TagStudioDev/TagStudio`) | 桌面 GUI（Rust/Python），库 = 文件夹 + `.TagStudio` SQLite | 「库盖在现有目录之上、不移动文件」、SQLite 元数据、标签 + 字段、标签继承 | 标签继承/可打标签的标签、自定义字段模板（fields）、颜色、缩略图预览、成熟 UI |
| **TagSpaces** (`tagspaces/tagspaces`) | Electron 桌面 + 移动端，离线 | 标签 sidecar（`.ts/` / 本引擎的 `.ae/`）、白名单 cleanMetaData、离线优先 | 文件名内嵌标签、编辑器/播放器集成、Web Clipper、20+ 语言、扩展模块；已知限制：>10 万文件不优化 |
| **Immich** (`immich-app/immich`) | 服务端（Postgres/Redis/ML 容器）+ Web + 移动端 | 内容寻址式存储、重复检测、全文/元数据搜索、标签/收藏 | CLIP 语义搜索、人脸识别、EXIF/地理/时间线、缩略图/转码、ML 近似重复、移动端、多用户 |
| **PhotoPrism** (`photoprism/photoprism`) | 服务端（Go + 自带 DB） | 同上，照片域 | CLIP/相似图搜索、标签+位置+色彩+质量过滤、人脸、自动分类 |
| **Karakeep**（原 Hoarder，`karakeep-app/karakeep`） | 服务端（Next.js/Postgres/Meilisearch）+ 浏览器扩展 + 移动端 | 全文 + 语义搜索、标签、LLM 自动标注、规则引擎、**CLI + 官方 agent skills** | LLM 自动打标/摘要、OCR、语义搜索（Meilisearch）、REST API、多客户端、导入器（Pocket/Linkwarden 等） |
| **czkawka / Krokiet** (`qarmin/czkawka`)、fclones、rmlint、jdupes | Rust 桌面/CLI | 重复与近似检测 | 精确重复（名字/大小/哈希）+ **相似图像/相似视频/音乐**（感知）、坏文件、错扩展名、缓存加速 |
| **DVC** (`iterative/dvc`) | CLI + Git 集成 | 「数据即资产」：哈希、缓存、版本 | 内容寻址缓存、`dvc add/checkout`、远端 push/pull（S3/SSH/…）、数据与代码的版本对应 |
| **Papis** (`papis/papis`) | CLI + 插件 + TUI/Web | 文件 + 元数据（YAML）+ 标签 + 搜索 + 导出 | 每条目可读 YAML、BibTeX/CSL/CSV/YAML 导入导出、下载器（arXiv/Crossref/DBLP）、编辑器/TUI 插件 |
| **Omeka S** (`omeka/omeka-s`) | 服务端（PHP）+ 发布 | EAV 值存储、权利/许可、受控词表、溯源 | 多用户/权限、REST API、受控词表与资源模板、展览发布 |
| **同赛道新起的小项目**（2026）<br>`broll-manager`、`FrameAtlas`、`curio`、`refrain`、`mcp-mediachips` | 本地 SQLite + **stdio MCP**（多为桌面 App 兼带） | **local-first + MCP** 这条路线 | 各自垂类（b-roll/剪辑素材、音乐播放、MediaChips），带 UI、带预览/转写；都很新、很小 |

---

## 2. 亮点（别人没有或少有的）

### 2.1 Agent-native 是产品本身，不是附加件
- 全命令 `--json` + 手写 MCP stdio（14 工具）+ `AGENTS.md` 作为**可执行的消费契约**（ref 解析顺序、query 面、source priority、sidecar 形状、optimize 工作流都写进契约）。
- 对照：成熟 DAM 里**没有一家**出 MCP server。Karakeep 在 2026 才补 CLI + agent skills（且仍是服务端书签应用）；同赛道的 `broll-manager` / `FrameAtlas` / `curio` / `refrain` / `mcp-mediachips` 都是 2026 年新起的小项目，垂类化、体量与覆盖面都远小于本引擎。
- 结论：**「给 agent 当记忆体的本地资产引擎」这个格子里，asset-engine 目前是功能面最完整的一个。**

### 2.2 内容寻址身份 + 硬链接折叠（1 asset ↔ N locations）
- sha256 身份 + 硬链接/多 root 镜像折叠成「一个资产、N 个位置」，`is_primary` 按 root 语义选主。
- Hydrus 有 sha256 身份但没有跨 root 的硬链接折叠；czkawka 只做一次性查重不建库；DVC 有哈希缓存但不认「同一 inode 的多个路径 = 同一资产」。
- 对「DLM 原稿 ↔ assets_lib 归档 ↔ library 展示」这种三处镜像的真实布局非常对症。

### 2.3 显式的来源优先级格（manual > rule > manifest > scan）
- 同一条标签/关系被不同来源写入时可解释、可复现、规则重跑幂等（强来源不被弱来源降级）。
- Hydrus 的 tag service 有优先级但不是这四层语义；TagStudio/TagSpaces/Immich 基本是「最后一次写入赢」。**这是很少见的、为「多来源汇聚」专门设计的冲突策略。**

### 2.4 Optimize 是「提案 → 审阅 → 应用」，而不是自动删
- `optimize report` 把 keep/demote 写成 case-keyed 的 proposals（有 run_id、可过滤、可只应用某条规则），`apply` 幂等；`quarantine` 只移不删。
- 对照：Immich/PhotoPrism/czkawka 的重复清理是「检测完就让你删」；Hydrus 的 duplicate auto-resolution 可配置但仍是破坏性的。**在「agent 会替你动手」的前提下这个模式更安全。**

### 2.5 零基础设施
- Python 3.12 + `Pillow` + stdlib `sqlite3`（FTS5），单文件 DB，无 Docker/Postgres/Redis/Meilisearch/ML 服务；`uv sync` 就装完，全离线。
- 对照：Immich（Postgres+Redis+ML）、Karakeep（Next.js+Postgres+Meilisearch）、PhotoPrism（自带 DB+服务）都需要服务栈；TagSpaces 要 Electron；Hydrus 要 Qt。
- 对 agent 环境（沙箱、临时机、CI）这是决定性的优势。

### 2.6 规模与性能在同量级里确实好
- 实测（真实库 32,476 assets / 402 MB）：`--query the --limit 5` 0.17 s（改造前 11.9 s）、`db reindex-fts` 32k 行 7.7 s、`scan` 157 文件 0.29 s。
- contentless FTS + `texts.body` 把 DB 从 423 MB 压到 402 MB；CJK 前缀 + LIKE 回退可用。
- 对照：TagSpaces 自己写着 >100k 文件不优化；这个量级下本引擎是舒服的。

### 2.7 消费契约写成了文档
- `AGENTS.md` 把 agent 需要知道的东西都写在纸面上：ref 解析顺序、query 面、source priority、sidecar 形状、optimize 工作流、MCP 工具 schema、不变量。写 MCP 客户端/脚本的人不必读源码。
- 同类项目里文档大多面向人类用户（安装/界面截图），把「给 agent 的契约」单独成文的很少。

### 2.8 权利/溯源是内建表，不是事后补
- `rights`（license/credit/attribution_required/publishable）+ `provenance` + works/work_parts 的角色化（source/original_md/translation/figure/render…）。
- 局部工具（TagStudio/TagSpaces/czkawka/papis）多数没有 rights/provenance；Omeka S 有但它是发布平台。

---

## 3. 不足与边界

> 前提（2026-12-24 修订）：这个 repo 的定位是**纯 engine**——保持小体积、单依赖（Pillow）、无服务栈。
> PDF→MD 由专门的 SLM 体外完成；所有「重活」（解析/OCR/缩略图/embedding/服务端/远端）都**不进 engine**。
> 所以下面把「该补的轻活」和「明确不做、交给体外」分开列。

### 3A. 真正的不足（小体量内可补，且补了划算）

#### 3.1 去重只到 sha256，没有近似重复（可轻量补）
- `report duplicates` 只能按 sha 分组；同一张图的不同分辨率/水印/裁剪、同一段音视频的两次导出，只能人肉 `ae relate`。
- 对照：czkawka（similar images/videos、music by tags/content）、Hydrus（visually similar）、Immich/PhotoPrism（ML duplicates + review UI）。
- **轻做法**：`dHash`/`pHash` 纯 Python + Pillow 约 60 行（不需要 numpy，更不需要模型），只在 `report` 里出候选、**不自动删**，沿用 optimize 的 propose/apply 形态。

#### 3.2 标签体系是半成品（可轻量补）
- `tag_parents` / `tag_aliases` 有表、读路径也在用（alias 解析），但**没有任何管理入口**（`cli.py` 没有 tag alias/parent 子命令，MCP 也没有）。
- 没有标签继承/显示标签、没有「字段模板」（field）这类结构化元数据位。
- 对照：Hydrus siblings/parents/tag repo；TagStudio tag inheritance + fields（它自己在 README 里把它列为第一卖点）。
- **轻做法**：`ae tag alias add` / `ae tag parent add`（纯 SQL + 两条 CLI，几十行）；「字段」用现成的 `annotate --meta` 就能承载，不必新建表。

#### 3.3 互操作偏窄（可轻量补）
- 只有自有 sidecar JSON；不导出 CSV/JSONL/BibTeX/CSL，也不能把 `.ae/*.json` **读回**；不写 XMP/IPTC/EXIF。
- 对照：papis 导出 BibTeX/CSL/CSV/YAML；TagSpaces 能读自己的 sidecar；digiKam/Lightroom 写 IPTC/XMP。
- **轻做法**：导出适配器是纯文本拼接（CSV/JSONL/BibTeX 各几十行，零新依赖）；sidecar 反向读回（`ae import-sidecars`）也只是 JSON 读入 + `tag add`。
- 风险不变：DB 是唯一真相源 → 没有导出/读回，「数据被锁在本引擎里」的观感就一直在。

#### 3.4 没有 watcher（可选，极轻）
- `scan` 只能手动或 cron；`scan_state` 让重扫很便宜，但没有「自动发现新文件」。
- 对照：Immich/PhotoPrism 对外部库有监听/自动索引；recoll 是 inotify 驱动；Karakeep 有 RSS/扩展入库。
- **轻做法**：文档里给一个 cron/launchd 配方（0 行代码）；真要 inotify，stdlib 没有跨平台方案，建议仍走 cron，不引 watchdog。

#### 3.5 生态与成熟度几乎为零（0 行代码，但影响采用）
- 无 `LICENSE`（`pyproject.toml` 也没写 license 字段）、无 `.github/` CI、无 release/打包、无第三方导入器；仓库 1 个 commit、0 外部用户。
- 对照：Karakeep 有 Chrome/Pocket/Linkwarden 导入 + SSO + 多客户端；Hydrus 有 downloader 生态；Papis 有插件生态。
- **轻做法**：LICENSE + 一个只跑 `pytest` 的 CI + `uv build` 验证即可。

#### 3.6 规模上限未验证
- 32,476 assets / 402 MB 是舒适区（`--query the` 0.17 s、reindex 7.7 s）；但 LIKE 回退是对 `texts.body` 的 `%…%` 全表扫描，正文再大一个量级会成瓶颈。
- 没有 100k+ 的实测或压测脚本。对照：Hydrus 自述面向 10,000+ 起步并可继续放大。
- **轻做法**：把 `scan/search/reindex` 在 100k 合成语料上跑一遍，记下数字即可（一次性脚本，不进产品）。

#### 3.7 「体外加工产物」的回填契约没写清（文档级）
- 既然 PDF→MD、OCR、caption 都由体外 SLM 做，engine 需要的是「产物怎么回来」的**明确契约**，而不是自己去解析。
- 现状：`ae import`（落盘+入库）、`ae annotate --meta`（元数据）、`ae relate`（`source-of`/`translation-of` 挂回原 PDF 资产）都能接，但 AGENTS.md 里没有把这个 pattern 写成一条推荐工作流。
- **轻做法**（纯文档 + 可选 1 条命令）：写清「SLM 产出 `book/…/ch01.md` → `ae import … --role translation/original_md` 或 `ae relate md pdf source-of`」；如果需要一个显式的「把外部正文塞进 `texts.body`」入口，`ae annotate` 加 `--text-file` 也只是十几行。

### 3B. 明确不做（重活，交给体外）

| 能力 | 谁来做（体外） | engine 侧怎么接回来 | 为什么不做 |
|---|---|---|---|
| PDF → MD / 正文抽取 | 专门的 SLM / 外部脚本 | 产出的 `.md` 直接 `ae import` 入库（FTS 自动索引），`ae relate <md> <pdf> source-of` 挂回 | 已定：不入 engine |
| OCR | 外部（tesseract/云） | 产出的文本/标签 `ae import` / `ae annotate` | 引模型/依赖 |
| 缩略图/转码 | 外部（ffmpeg/sips） | 缩略图可 `ae import` 成资产 + `ae relate thumbnail-of`；或只放 sidecar 路径 | 二进制依赖 + 体积 |
| embedding / CLIP 语义检索 | 外部（本地或云） | 检索结果的 asset_id 列表用 `ae get` 取详情；engine 只按 id 取 | 模型权重、向量库、GPU，全是重活 |
| 人脸/地理/EXIF 深度解析 | 外部 `exiftool` 等 | `ae annotate --meta '{...}'` 落 facets | 依赖外部二进制 |
| 服务端/多用户/鉴权/UI | 不做 | 别的工具读 DB/sidecar | 与「纯 engine」定位冲突 |
| 内容寻址 cache / 远端同步（DVC 式） | 外部（git-annex/DVC/rsync/Time Machine） | engine 的 sha256 与 sidecar 可供外部对齐 | 重且与单机定位冲突 |
| 插件/扩展机制 | 不做 | MCP 是扩展面 | 生态成本 |

---

## 4. 一句话定位

> **在「agent-native 的本地资产引擎」这个格子里目前最完整的一个**：契约、身份、来源优先级、提案式治理、零基础设施五件事合在一起，开源里没有第二家。
> **它不是 DAM 全栈**：解析、OCR、缩略图、语义检索、UI、服务端都刻意留在体外——这与 Immich / PhotoPrism / Karakeep 的「服务端全家桶」不构成同一赛道，也不是要追上的目标。

如果把它当「agent 的私人图书馆员」：
- 现在能做：记身份、记位置、记来源、记标签、记权利、按契约检索、按提案整理、按需导出。
- 刻意不做：读 PDF（SLM 体外转 MD）、看图/缩略图、OCR、语义检索、跨机器同步、给人类看 UI。

---

## 5. 可以借什么（只列轻的、不加依赖的）

| 来源 | 借什么 | 体量 | 为什么值得 |
|---|---|---|---|
| **Hydrus** | tag alias/parent/sibling 语义 + **管理入口** | 几十行 SQL/CLI | 直接补 3.2 的半成品标签树 |
| **TagStudio** | 标签继承 + 字段模板（fields）的数据模型 | 数据模型层，几十行 | 「字段」正好承载 rights/出处等结构化元数据；它的 UI 不借 |
| **czkawka** | `dHash` 近似图像检测的**算法**（不引它的 crate/GUI） | ~60 行 Pillow | 补 3.1；只出 report，不自动删 |
| **Papis** | BibTeX/CSV/JSONL 导出适配器 | 各几十行纯文本 | 补 3.3；学术语料直接可用 |
| **TagSpaces** | sidecar 反向读回（`.ae/*.json` → DB） | ~80 行 | 让外部工具能参与，降低「锁死」观感 |
| **Omeka S** | 受控词表 / 权利字段的定义方式 | 数据模型层 | 补 rights/provenance 的「词汇表」维度 |
| Karakeep / Immich / PhotoPrism | **不借实现**，只借「propose → review → apply」的工作流形态 | 已有（optimize） | 它们的 LLM/OCR/CLIP 是重活，与定位冲突 |
| DVC | **不借**（内容寻址 + remote 是重活） | — | 需要版本/远端时用外部工具，engine 保持单机 |

---

## 6. 一句话总结

- **亮点**：把「agent 契约 + 内容寻址身份 + 多来源冲突策略 + 提案式治理 + 零基础设施」五件事合在一起，是现有开源里唯一一个。
- **不足**（都在小体量内可补）：近似重复、标签树入口、导出/读回、LICENSE/CI、100k 压测、以及「体外 SLM 产物如何回填」的契约文档。
- **边界**：PDF 解析、OCR、缩略图、embedding、服务端、远端、UI 全部不进 engine——这是定位，不是欠债。
- **建议路线（全部轻量，目标 +500 行以内、零新依赖）**：① 标签 alias/parent 入口 → ② dHash 近似去重（只出 report）→ ③ CSV/JSONL/BibTeX 导出 + sidecar 读回 → ④ 文档写清 SLM 回填 pattern → ⑤ LICENSE + CI + `uv build` → ⑥ 把 AGENTS.md 的「消费者契约」拆成 user 级 skill（见 §7，纯 md）。

---

## 7. 附：把 `AGENTS.md` 的「消费者契约」拆成 skill

> 结论：**应该拆**——但只是「拆」，不是把 313 行整份搬成一个 skill。零代码、纯 markdown，符合「小体积、只做 engine」的定位。

### 7.1 为什么现在这份 AGENTS.md 放错了地方

1. **加载时机错位**：AGENTS.md 是 context file，只在会话 cwd 位于 `asset-engine/` 内时才自动进上下文；但真正需要契约的 agent 是**在别的项目目录里调这个 engine 的**（`uv run --directory .../asset-engine ae …`，或从任意目录连的 MCP）。它们看不到 AGENTS.md。
   - skill 装到 user 级后，**任何 cwd 都能看到 name + description**，命中再读全文 —— 正好对上这个用法。
   - 注意：项目级 `.agents/skills/` 也是 cwd-scoped（从 cwd 向上到 repo root），所以必须放 `~/.agents/skills/` 或打成 pi package 才真解决跨目录问题。
2. **体积**：AGENTS.md 现在 **313 行 / 17.5 KB**，一进 repo 就全量进上下文；而命令表、query 面、sidecar 形状、works 角色、MCP 注册这些只在用到时才需要。skill 的渐进披露（系统提示只有一行 description → 命中读 `SKILL.md` → 再按需读 `references/*.md`）就是为此。
3. **两个读者混在一份文件里**：
   - **贡献者**（改这个 repo 的 agent）：模块图、schema v2、不变量、测试、设计取舍 —— 天然 cwd-scoped，留在 AGENTS.md 正合适；
   - **操作者**（调 `ae` / MCP 的 agent）：ref 解析顺序、query 语义、source priority、optimize 工作流、坑 —— 放错了地方。
4. **MCP 客户端拿不到 skill**（Claude Desktop 之类只有 `tools/list`）→ MCP 的 tool description 必须自足（现在 `import` 那条已写了 hardlink 警告，方向对）；skill 是给有 skill 机制的 harness（pi / Claude Code）的「操作手册 + 配方」。两个面各管一层，不冲突。

### 7.2 建议的目录形状（全 md，几 KB）

```text
asset-engine/
  AGENTS.md                    # ~40 行：贡献者须知（模块图 / 测试 / schema 不变量）+ 一行指针
  skill/
    asset-engine/
      SKILL.md                 # ~120 行：what/when + 10 条硬规则 + 4 个配方
      references/
        commands.md            # 全命令/选项表（今天 AGENTS.md 的 Commands 段）
        contract.md            # ref 解析顺序 / query 面 / source priority / sidecar 格式 / 不变量
        pitfalls.md            # 从 REVIEW 沉淀的坑（hardlink import、missing vs superseded、gc 先 dry-run、--to 逃逸教训）
```

`SKILL.md` 头：

```markdown
---
name: asset-engine
description: Search, tag, and curate local file assets with the asset-engine CLI (ae) or its MCP server. Use when the user asks to find files by content or tag, tag/rate assets, ingest files into a root, run optimize reports/applies, or manage works and collections.
---
```

正文只放**规则**，不放**表**（表进 references）：

- 所有读命令加 `--json`；写操作后必须用 `search --query` 或 `get` 复核
- DB 是唯一真相源，永远不要直接编辑 `.ae/*.json`
- 只有 `optimize apply --quarantine-dir` 和 `ae import` 会移动文件，`scan` 只读
- 默认 `search` 隐藏 `status='missing'`（被顶掉的旧版本）；查它们要显式 `--status missing`
- `optimize`：`report` → 按 rule/action 过滤 → `apply --yes`；`db gc` 先 `--dry-run`
- `import` 默认 `hardlink`：之后改源文件会就地改写语料副本，生成物用 `--link copy`
- 四个配方：找文件（search→get）· 打标（tag/rate→复核）· 整理（optimize report→review→apply）· 入库（works add→import→report）

安装：README 里写一行——`ln -s <repo>/skill/asset-engine ~/.agents/skills/asset-engine`（或打 pi package）。

### 7.3 必须避免：两份真相

AGENTS.md 和 skill 各抄一遍必然漂移（R4-1 就是文档不变量没跟上代码的实例）。二选一：

- **A（推荐）**：长内容进 `skill/asset-engine/references/`，AGENTS.md 只留贡献者段 + 一行 `→ skill/asset-engine/SKILL.md`；
- **B**：长内容留 AGENTS.md / `docs/`，skill 只写路由与配方并引用绝对路径 —— **不可移植**（skill 应自包含），不推荐。

### 7.4 什么时候不值得

如果实际用法一直是「在 asset-engine 目录里开新会话干活」，AGENTS.md 就够了，拆 skill 是额外维护成本。按当前的跨目录调用与 MCP 注册方式，**skill 才是这份契约该待的地方**，AGENTS.md 应当缩成贡献者说明。
