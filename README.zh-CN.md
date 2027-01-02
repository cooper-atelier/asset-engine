# asset-engine

[![CI](https://github.com/cooper-atelier/asset-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/cooper-atelier/asset-engine/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![License](https://img.shields.io/badge/license-MITNC--1.1-orange)
![Tests](https://img.shields.io/badge/tests-519-brightgreen)
![Deps](https://img.shields.io/badge/deps-Pillow%20%2B%20numpy%20%2B%20SQLite-lightgrey)

**一个本地、无头的素材库——AI agent 真的搜得到，也用得安全。**

指向任意文件夹。每个文件获得一个 sha256 身份（硬链接镜像合并为同一个
资产），引擎提取它能提取的（尺寸、时长、文本、近重复哈希），把版权、
来源和生命周期存在资产旁边，并提供一个 CLI 加一个 MCP server，让 agent
能查找、预览、取出、存回素材，全程带着署名痕迹。没有 Docker、没有数据库
服务、没有模型权重——Python 3.12 + SQLite + Pillow + numpy（可选的向量层，
embedder 住在自己的 venv 里）。

许可证：[MITNC-1.1](LICENSE)——MIT 加一条 No Capture 条款，提取 API
就不能被拿来对你的语料训练一套捕获系统（[详情](#许可证)）。

**[English](README.md) · 中文**——宣传与故事页：
[中文](https://cooper-atelier.github.io/asset-engine-ad-web-cn/) ·
[EN](https://cooper-atelier.github.io/asset-engine-ad-web-en/)。

```console
$ ae search --media --query "rose window" --limit 3
id  kind   category  name                                                             tags                                                      score
--  -----  --------  ---------------------------------------------------------------  --------------------------------------------------------  ------------------
32  photo  photos    03_rose-window-of-saint-roch-church-in-quebec-city-jpg.jpg       style:editorial-print,style:gothic,style:manuscript(+16)  -53.41980994979594
30  photo  photos    01_gothic-architecture-in-france-england-and-italy-1915-147.jpg  style:editorial-print,style:gothic,style:manuscript(+11)  -46.39855066386408
31  photo  photos    02_gothic-architecture-in-france-england-and-italy-1915-147.jpg  style:editorial-print,style:gothic,style:manuscript(+11)  -46.39855066386408

$ ae sheet --query gothic --kind photo --limit 16 --out /tmp/sheet.jpg
$ ae checkout 32 30 31 --to assets/historical --credits CREDITS.md
```

![联系表 — ae sheet --query gothic --kind photo](assets/sheet.jpg)

## 为什么

- **Agent 找得到东西。**路径/标签/facet/正文上的加权 bm25；CJK 词
  经 bigram 正文索引 + 描述索引句中也命中（不只在句首）——没有
  语料规模级扫描（1.45 亿字符的库答 数学/几何/玫瑰窗 只要
  0.2–0.4 秒），自然语言提问也能命中装着它内容词的那几篇文档。
  `--expand` 跨语言桥接、`--media`/`--hero` 预设挡住书内插图和
  渲染缓存淹没真素材——bge-m3 向量层（`--vec K`）把词法索引漏掉的
  cosine 近邻接进来——外加每次搜索后的一条 hint，告诉 agent
  结果*为什么*长这样（媒体被埋、语料缺这个题材、索引过期、有个
  待补的覆盖缺口，或者这次查询走了贵的 LIKE 兜底）。
- **Agent 用得安全。**版权与来源就存在每个资产旁边；`optimize` 把
  保留/降级决定做成 agent 逐条应用的 *proposals*；隔离只移动文件、
  永不删除；`checkout` 把素材拷出去，**连同 license/credit/sha256
  痕迹**写进 CREDITS 文件；`import` 把项目产出的新资产收回来，带去重、
  落位和可审阅的入库报告。
- **它记得为什么。**会话日志——pi harness 风格——逐条记录什么动过、
  为什么动：提取、入库、目的，一个会话接一个会话。`import`/`checkout`/
  `get` 自动记账（事件时刻还带 tag 快照）；`--purpose` 在写入时盖章
  意图；没人记录的时候，`session gaps` 把「问用户补全」排进队列。
  对话留在 harness 保存它的地方，日志只指向它。
- **它推荐该拿什么。**推荐梯子（decision 0011/0012）：引擎召回（可选
  `--vec K`，bge-m3 配额并集）→ R0 规则（RRF 融合 + 按项目历史收缩
  门控的复用项）→  house render（25 候选 + none，种子洗牌控位置
  偏置）→ 路由到的本地 SLM 按字母 logits 读出 → 会话开着时记
  recommend 事件（存渲染字节、cand_order、R0 对照向量）；checkout 按批
  解析（一个决策时刻平均 7.4 个接受）。`ae session export --for-train`
  出训练池；`ae doctor` 打覆盖率探针（recall-first 门）。ε-coin 控制臂
  （10%，种子入事件）让 R0 对照可解释。
- **零基础设施。**一个 Python 包、两个依赖（Pillow、numpy）、一个
  SQLite 文件。整个引擎约 14k 行（25 个模块），一个下午能读完。

## 快速上手（60 秒）

```sh
uv sync                                     # Python 3.12+、Pillow、pytest
uv run ae init --db data/assets.db
uv run ae root add corpus /path/to/your/asset-dir    # 任意目录
uv run ae scan --all                        # 可续扫；6 万文件也就几分钟
uv run ae search --media --query your-subject --limit 5
uv run ae sheet --category photos --out sheet.jpg
uv run ae checkout <ids…> --to assets/picked --credits CREDITS.md
```

分类自带一套**起步规则包**（主题正则、目录约定、中英同义词表）——是
地板，不是天花板。诚实说明：主题正则、目录约定（`fig/`、`zh/`、
`media/videos/`……）和 hero 集合是某一个示例语料的画像。不写 Python
也能动它：一份 **profile.toml**（`--profile` / `AE_PROFILE`）在内置
规则之上追加主题、目录约定和 hero 种类，`ae doctor` /
`ae report synonyms` 会点名在你自己的库里 0 命中的词表。不写 Python
的界面还有 `synonyms.json`、`ae tag alias add`、`ae tag parent add`
和 `formats.d/` 插入件（见[扩展](#扩展)）。

## Agent 接入

**MCP**（20 个工具：scan / search / recommend / similar / get / tag / rate /
relate / annotate / works / import / optimize_report / optimize_apply /
stats / export_sidecars / db / doctor / fetch / session / vec）：

```json
{
  "mcpServers": {
    "asset-engine": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/asset-engine", "ae", "mcp"]
    }
  }
}
```

**Skill**——操作契约（命令形态、ref 形式、查询界面、optimize + 入库
工作流、坑），以 agent skill 的形式发布：

```sh
ln -s <repo>/skill/asset-engine ~/.agents/skills/asset-engine
```

它标准化的三个工作流：

```sh
# fetch —— agent 为项目找素材
ae search --media --query subject --limit 10   →  ae sheet  →  ae checkout --credits

# deposit —— 用户审完项目产出之后
ae import out/*.png out/*.mp4 --root corpus --work <id> \
    --dry-run            # 计划：什么会落在哪、什么会被去重
ae import out/ ... --to <work>/<origdir> --keep-tree --report deposit.json

# journal —— 会话自动记录什么动过、为什么
ae session open --project <cwd> --purpose "the rose-window chapter"
ae import out/ ... --purpose "slot: motif rose-window"
ae session close         # 或者让下一次入库自己开下一个会话
```

## 它能做什么

| 问题 | 答案 |
|---|---|
| 「这个我有了吗？」 | sha256 身份；硬链接镜像合并为一个资产、N 个位置；`report duplicates --near`（dHash，只报告） |
| 搜索被文档淹没；CJK 召回只有 10–30% | 加权 bm25 + bigram 正文/描述索引 + `--any` + `--media`/`--hero` 先验 + 零媒体 hint |
| 「这个能用吗？」 | 版权（license/credit/publishable）、来源（源 root、采纳者、时间戳）、生命周期（active/superseded/generated/quarantined） |
| 批量导出污染库 | `optimize report` 按规则给出保留/降级提案；apply 分批执行；隔离只移动、永不删除；`--curated` 过滤到已打标签/已描述/已评分 |
| 没有 UI 怎么逛 | `facets`（词表 + 计数）、`sheet`（每格带 #id + license 的联系表）、`preview`（一个资产的全部信息） |
| 把素材取出去 | `checkout <refs> --to DIR --credits CREDITS.md`——拷贝/硬链接出去，带着权利痕迹 |
| 把素材收回来 | `import`——去重、落位、标签/作品/版权、dry-run 计划、`--keep-tree`、入库报告、`--dropped` 清单 |
| 「什么动过、什么时候、为什么？」 | `session` 日志——import/checkout/get 自动记录 deposit/extract/read 事件（事件时刻的 tag 快照）；`session touched <ref>` 反查，`gaps` 排队「问用户补目的」 |
| 语料缺这个题材 | `fetch --query`——Commons 搜索 → 缓存 + 退避 → 按文件带权利 + 来源入库；零行 hint 点名缺口 |
| 我在哪个库？ | `doctor`——库身份 + 解析来源、roots、策展覆盖、FTS 漂移、配置内容、shim 状态；每个 `--json` 负载都带 `db_path` |
| Agent 需要一份契约 | 18 个 MCP 工具 + 一个 CLI + 一份随附 skill；CLI↔MCP 平价有测试守着 |
| 格式不断长 | 一个格式注册表驱动所有扩展名集合；`formats.d/` 插入件加格式不动核心 |
| 描述写在别处 | `export-okf` / `adopt-okf`——描述层镜像（每个资产一个 `.md` + 导航索引）；真相始终在 DB |

## 横向对比

| | 本地优先 | 无头 / agent | CJK + 全文 | 联系表 | 版权与来源 | 依赖 |
|---|---|---|---|---|---|---|
| **asset-engine** | ✅ | ✅（CLI + MCP + skill） | ✅（bigram 正文 + 描述索引） | ✅ | ✅（license/credit/生命周期/署名痕迹） | Pillow + SQLite |
| Hydrus | ✅ | ✅（HTTP API） | 部分 | ✅ | 部分（有标签，没版权） | 重型客户端 |
| TagStudio | ✅ | 部分 | ✅ | 部分 | 部分 | Electron/UI |
| TagSpaces | ✅ | 部分（sidecar） | ✅ | 部分 | 部分 | Electron/UI |
| Immich / PhotoPrism | ✅ | 部分 | 部分 | ✅（UI） | 部分（人脸/EXIF） | Docker + 服务 |
| czkawka | ✅ | 部分 | — | — | — | GUI/CLI 工具 |
| DVC | ✅ | ✅ | — | — | ✅（git 跟踪） | git + 远端 |

诚实的缺口：向量层是**暴力余弦**（没有 ANN 索引 —— 38k 规模下它是
毫秒级，用不上），嵌的是路径+标签+描述文本（图像编码器是下一个天花板）、
**没有缩略图服务或浏览器 UI**、单用户，且 LIKE 兜底随语料规模线性
增长。面向人的照片浏览器，Immich/PhotoPrism 赢；面向 agent 的、带署名
痕迹的工作记忆，就是这个形状。

## 边界——它不做什么

- **语义搜索是 vec 层的事，不是引擎的事。**`--vec K` 按 bge-m3 余弦
  召回，嵌的是根相对路径 + 标签 + 描述（索引可移植、逐行带版本戳；
  权重只走本地）。它的天花板就是被嵌的文本 —— 补写配方的做法在
  skill 里：agent 写描述（`ae annotate <ref> --text-file desc.md` 或
  manifest/OKF 采纳），描述进描述索引，词法与向量两层都够得着它们。
- **没有 UI。**`sheet` 把联系表渲染到文件；`preview` 转储一个资产的
  完整 bundle。
- **没有守护进程。**watcher 形状的工作流是 skill 里的 cron 配方
  （`scan --all` 在没变化时是 2 秒的空跑）。
- **没有删除。**optimize 做隔离（移动）；`root remove` 解除位置链接；
  资产变 `missing`，永不消失。

## 扩展

- **格式**——`asset_engine/formats.py`：每个扩展名一行
  （kind/category/subtype/extractor）；引擎里所有扩展名集合都从它派生。
  `formats.d/`（或 `$AE_FORMATS_D`）不改核心就能插入新格式；坏掉的
  插入件在加载时被隔离。
- **词表**——`~/.config/asset-engine/synonyms.json`（扩展内置的中英
  起步表）、`ae tag alias add`、`ae tag parent add`。
- **描述**——OKF bundle（`export-okf`/`adopt-okf`，`--overwrite`
  重新同步）或逐资产 `annotate --text-file`。
- **主题规则**——一份 **profile.toml**（`--profile` / `AE_PROFILE`：
  `[topics]`/`[dirs]`/`[hero]`，在 `asset_engine/rules.py` 的随附默认
  之上追加；schema 错误带文件 + 行号）。没有 profile 文件 = 内置
  规则（语料塑形，可改）。

## 状态

v0.1.0 + 推荐梯子 + v2 embedding 召回基建。519 个测试（fixture 语料
黄金排序集、写→读回矩阵、格式注册表守卫、不变量序列、CLI↔MCP 平价、
格式 + 协议 fuzz、梯子套件、向量召回套件）。
经二十多轮对抗性复审构建并反复打磨；QA 账本留在公开仓库之外，语料驱动
的基准测试 —— 公开语料上的检索指标、五模式 CJK 延迟基准、任务指标、
梯子的日志原生回测、已记录成绩 —— 住在单独的仓库：
[asset-engine-benchmark](https://github.com/cooper-atelier/asset-engine-benchmark)。
已知限制：单字与 `--substring` 的 CJK 词仍走 LIKE 兜底（正文 bigram
索引覆盖 ≥2 字的连续段）、hero 先验要有策展信号才出彩。

### 梯子走到哪了（2027-01）

梯子目前停在 **v0** —— 第一级带模型的台阶：引擎召回 → R0 规则（永远
是对照臂）→ 25+none 的自家渲染 → 路由到的本地 SLM（带字母读出的决策
模型）吐出一个字母，每次调用连同冻结的候选集一起写入日志。会话日志已经在记录
什么动过、为什么（搜索、联系表、推荐、checkout、deposit、说出来的
目的），`ae session export --for-train` 负责拼训练池。**v2 的召回基建**
随它一起交付：`asset_vecs`（schema v6；v7 给每条向量打上文本公式版本、
权重身份与 max_len 的戳 —— 同一标签下换了公式会被**检测**出来，而不是
悄悄混入两代向量）、bge-m3 1024 维向量（`ae vec build`，增量，权重
只走本地）、search/sheet/recommend 上的 `--vec K` 配额并集，以及
MCP 的 `vec` 工具。CLI 的一次性 `--vec` 每次调用都付一次模型加载
（本机约 4 秒）；批量评测走长驻进程，加载完成后单次查询的成本看
`stats.vec.embed_ms`。

覆盖率探针 —— 决定 v1 的 LoRA 何时配得上它的数据的闸门 —— 读数是
**5.4%**：日志里被取资产落在它们自己陈述的目的的 top-25 召回内的
比例；vec 层把它抬到 **16.4%**（k=10）和 **21.8%**（k=25）—— 14 个
moment、排除测试会话、可移植的根相对索引。查询侧也跑了 A/B：模型的
检索指令在目录式文档上比裸查询**差约 1.5×**（k=10 时 10.9% 对
16.4% —— 指令是为段落检索调的，这些文档是短的 路径+标签+描述 行），
所以 `AE_VEC_QUERY_PREFIX` 默认为空。≥50% 的闸门仍然卡着，所以召回
仍是活的实验（k 旋钮、描述回填、同义词）：重排修不好召回，喂它的就是
embedder。

刻意还没建的：

- **v1 —— journal LoRA。** 日志攒够约 200 个已解决的 moment 之前没有
  训练数据（目前 3 个推荐会话；观测速率约 2.5 moment/天，即约 8–10
  周）。闸门是覆盖率探针，不是日历。
- **语义生成。** bge-m3 现在会生成候选了（全库 cosine，`ae vec search`
  是纯形态）；SLM 的偏好读出仍然只负责重排。词法侧承载 bm25、CJK
  bigram 索引、LIKE、dHash 近重，以及日志的 tag/profile 亲和。

两条值得知道的边界：梯子的**模型路径**（路由到的 SLM 上场时）踩着
**CC BY-NC 4.0 权重** —— R0（规则）才是 license-clean 路径，
`ae model` 显示当前是哪条；**prompt 内容来自语料** —— 候选行把路径/tag/
描述/正文带进渲染，做过清洗（控制字符、状态块仿冒）但不被信任。

## 安装

```sh
git clone https://github.com/cooper-atelier/asset-engine
cd asset-engine && uv sync
```

可选的全局 `ae`：`uv tool install -e .`，或者用 `bin/ae`——shim 保持
你的 cwd（相对的 `--to`/`--credits`/`--db` 落在你运行它的地方），并把
`AE_DB` 默认指向 checkout 里的 `data/assets.db`，所以从任何目录都能
用；命令可能写库时会在 stderr 打一行提醒，一次手滑的 `import` 不会
悄悄落进 checkout。库的解析顺序：`--db` > `AE_DB` >
`~/.config/asset-engine/config`（`db = <路径>`，绝对路径）> 最近的
上级仓库根；只有 `ae init` 会创建库（随机目录里会报错，而不是默默
建一个空库），并把选定的路径写进配置文件。

测试：`uv run pytest tests/ -q`——几秒钟，不联网，不需要真库（黄金
排序集自建 fixture 语料）。

贡献者指南（schema、scan 不变量、模块地图、被否掉的设计）：
[AGENTS.md](AGENTS.md)。Agent 契约：
[skill/asset-engine/](skill/asset-engine/SKILL.md)。

## 许可证

[MITNC-1.1](LICENSE)——MIT 加一条 No Capture 条款。Source-available，
**非 OSI 认证**：可自由使用、修改、再分发，对 Excluded Parties 保留
文本与数据挖掘权（许可证文本第 2 节）——这条条款的存在，是为了让未来
某套训练捕获系统不能经由这个引擎自己的提取 API 吞掉一整个语料。
SPDX：`LicenseRef-MITNC-1.1`。