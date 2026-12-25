# asset-engine 评审报告

- 评审日期：2026-12-24（15:0x → … → 22:24 → 22:51 / 23:19 → **第十轮 23:5x（检索质量专项）**）
- 被测版本：`asset-engine 0.1.0`；tests 34 → … → 111 → **117**；`asset_engine/` **6,260 行**；schema v2；新增 `ae import --dry-run / --keep-tree / --dropped`、`SKILL.md` Deposit triage、真 opus fixture；许可证 MIT → **MITNC-1.1**
- 结果：R5-1…R5-5 → 附录 C → R6/R7 + `--reextract` → R8-1/R8-2 + 附录 D（D-1…D-6）→ **第十轮（检索专项）：新发现 R12-1【P1】CJK 召回只到 10–30%、R12-2【P1】中英跨语言缺口、R12-3…R12-6【P2】；评估 Google OKF v0.3 → 建议只作「描述层」的进出口形状，不作存储**
- 总评：**8.5 / 10**（第十轮：代码未变（HEAD `67408ff`，117 tests），新增「检索质量」维度后下调；详见文末《评分》、**附录 G：为什么 agent 找不到素材 + CJK 召回 P1 + OKF 评估**、**附录 H：结合一线 agent 实操反馈的改进方向**）
- 测试语料：[`pdoom-video-main`](/Users/dino/Documents/Tools/pdoom-video-main)（23 MB / 157 个文件：58 `.ts`、42 `.ttf`、14 `.jpg`、11 `.py`、8 `.svg`、8 `.json`、6 `.md`、2 `.mp3` 等）
- 测试方式：独立临时库（`/tmp/aetest/`）或真实库副本，**未改动**项目自带的 `data/assets.db`（现 513 MB，32,476 assets / 62,973 locations）
- 复现命令均假设 `export AE_DB=/tmp/aetest/test.db`（原因见 P1-7）

---

## 0. 结论摘要

| 级别 | 数量 | 摘要 |
|---|---|---|
| P0 数据正确性 | 6 | 查询语义错误、FTS 崩溃/脏数据、原地改文件后 `get` 返回旧 asset、`root remove` 永久脱根、打标签后搜不到 |
| P1 契约 / 可用性 | 5 | `--db` 位置不一致、`.aeignore` 文件规则失效、非交互崩溃、quarantine 流程不可达、错误处理裸 traceback |
| P2 语料适配 / 性能 | 9 | 代码文件不可检索、mp3 无时长、DB 300 MB 重复存储、常见词搜索 12 s、断点续扫名不副实 |
| 测试缺口 | 1 | 34 个用例全绿，但 6 个 P0 一个都没覆盖 |

**运行正常的部分**（供对照）：34 个单测全绿；157 个文件 scan 0.16 s、重扫 100% `unchanged`；硬链接合并为 1 asset / N locations；中文与空格路径、`.DS_Store` 过滤、零字节跳过、悬空符号链接计入 `unreadable` 均正确；MCP 13 个工具、`tools/list` schema、`isError`、`-32601` 符合 AGENTS.md；sidecar 导出格式与 `direction: in/out` 正确；quarantine 的搬运 + `scan_state` 清理机制实测可用。

---

## P0 — 数据正确性

### P0-1 多词查询在 LIKE 回退时静默退化为 OR

**证据**

```sh
uv run ae search --query "timeline zzqqxy" --json    # zzqqxy 在整个库里不存在
# → 8 条结果（docs/ENGINE.md、app/src/timeline.ts、README.md …）
```

**原因** `asset_engine/search.py:230-276`：每个词先做一次 `MATCH` 探针（238 行），命中进 `toks`（拼成 AND），未命中进 `like_terms`。随后 FTS 查询与 LIKE 查询**并集**合并（274 行 `if r["asset_id"] not in fts_rows`），因此落进 `like_terms` 的词完全不参与过滤 —— 只要一个词没进 FTS，AND 语义就丢了。

**影响** agent 的"多词精确定位"会返回大量无关结果，且没有任何提示。

**建议** 把 LIKE 条件作为 `EXISTS` 子查询并入同一个 WHERE（与 FTS 并列 AND），而不是结果集 union；或在 AGENTS.md 里明确写 OR 语义并支持 `-term` 排除。补测试。

---

### P0-2 查询词含双引号 → FTS 语法错误崩溃

**证据**

```sh
uv run ae search --query 'ab"cd' --json
# sqlite3.OperationalError: unterminated string   (CLI 打出完整 traceback，exit 1)
# MCP 同样: {"content":[{"text":"OperationalError: unterminated string"}],"isError":true}
```

**原因** `search.py:238` `f'"{tt}"*'`，`tt` 只做了 `strip('"')`，中间出现的 `"` 未转义。

**影响** 任何含引号的检索（比如搜 SQL、引用原文）都会失败；CLI 侧是未捕获异常。

**建议** `tt = tt.replace('"', '""')` 后再包引号，或直接过滤掉 `"`；在 `main()` 里兜底异常。

---

### P0-3 LIKE 回退未转义 `%` / `_`

**证据**

```sh
uv run ae search --query "100%" --json
# → 5 条，全是含 "100" 的文件；"%"/"_" 被当通配符
```

**原因** `search.py:264-268` `f"%{t}%"`，无 `ESCAPE`。

**建议** `t.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")` + `LIKE ? ESCAPE '\'`。

---

### P0-4 原地修改文件后，新旧 asset 争抢同一 path，`get` 返回旧 asset

**证据**（在语料副本上追加一行到 `docs/ENGINE.md` 后重扫）

```text
scan: hashed 1 / new 1  → 新 asset 160

sqlite> select l.location_id, l.asset_id, l.note, a.status, a.bytes
        from locations l join assets a using(asset_id) where l.path like '%ENGINE.md';
155|154||ok|16748      ← 旧内容，note 仍是 NULL
163|160||ok|16758      ← 新内容

uv run ae get docs/ENGINE.md --json  →  asset_id 154（旧内容！）
uv run ae report missing --json      →  missing_assets: 0
```

**原因** `scan.py:213-235`（existing-location 分支 216-228 行只做 `UPDATE inode/size/mtime`）：路径已有 location 且 sha 变了 → 用新 sha 建新 asset + 新 location 行，旧 location 原样保留（注释里标为 "v1 known edge"）。

**影响** AGENTS.md 的 ref 契约（`get <ref>` 返回完整 bundle）失效：路径 ref 解析到**过期** asset 的元数据、FTS 文本、标签关系和 sidecar；`report missing` 也不报；同一 path 在 `locations` 里有多行，`resolve_ref` 用 `LIMIT 1` 取到哪条不确定。这是本次最容易咬到 agent 的问题。

**建议** 在 `_process_file` 里，当 `sha` 命中已有 asset 且 `locations` 中同 path 属于**另一个** asset 时：把旧 location 标 `note='superseded'`（或删除）、必要时把旧 asset 置 `status='missing'`，再插新 location。并补断言：同一 path 只允许一条活 location。

---

### P0-5 `root remove` 之后重扫无法恢复，root 永久脱根

**证据**

```text
ae root remove pdoom           → {"removed": "pdoom"}
ae root add pdoom <path>       → root_id=3
ae scan --all                  → scanned 314, unchanged 314

sqlite> select coalesce(root_id,-1), count(*) from locations group by 1;
-1|157                          ← 全部 root_id = NULL

ae search --root pdoom --limit 1 → 0 条（永远是 0）
删除 lyrics/lyrics.src.js 后重扫 → missing: 0（missing pass 失效）
```

**原因** `cli.py:98-101` 把 `locations` / `scan_state` / `works` 的 `root_id` 置 NULL；而 `scan.py:180-191`（快路径）在 `scan_state` 命中时直接 return，即使不走快路径，`scan.py:224-228` 的 `UPDATE locations …` 也不含 `root_id`。`_missing_pass` 按 `root_id` 查 `scan_state`（`scan.py:290-294`），NULL 行永远看不到。

**影响** root 一旦删过，该 root 的 `--root` 过滤、`stats.by_root`、`export-sidecars --root`、缺失文件检测全部静默失效，且没有任何 CLI 手段修复（只能手工 UPDATE）。

**建议** 二选一：
1. `root remove` 时若还有 locations 就拒绝（`--force` 才级联清理 `assets`/`locations`）；
2. `_process_file` 的 `hit` 分支和 existing-location 分支都补 `UPDATE locations SET root_id=?`，让重扫自愈。

---

### P0-6 打标签 / 改 facet 后，`--query` 搜不到（FTS 镜像不刷新）

**证据**

```sh
uv run ae tag add app/public/plates/fig02.jpg "uniquewordzebra"
uv run ae search --query uniquewordzebra      → 0
uv run ae search --tag  uniquewordzebra       → 1
# 手动 db reindex-fts 之后 --query 才能搜到
```

**原因** `upsert_fts_row` 只有 `scan.py:235` 一处调用；`assets_fts` 的 `tags_text` / `facets_text` 只在扫描时写。标签、评分、lifecycle、relation 的变更都不会刷新 FTS 行。

**影响** "打标签 → 马上按标签词检索"这条最常见的 agent 工作流静默失败。

**建议** 在 `db.add_tag` / `remove_tag` / `set_rating` / lifecycle 更新 / `_write_relation` 之后调用 `upsert_fts_row(conn, asset_id)`（无 `text_body` 参数即保留原正文）。若担心写放大，可加 `ae.db.reindex_fts` 触发器式批量刷新，但至少 CLI 写命令要同步。

---

## P1 — 契约与可用性

### P1-7 `--db` 对两级子命令无效（且失败会落到生产库）

```sh
uv run ae root list --db /tmp/aetest/test.db   → error: unrecognized arguments: --db
uv run ae tag add 1 foo --db /tmp/aetest/test.db → 同上
uv run ae db info --db /tmp/aetest/test.db     → 同上
uv run ae --db /tmp/aetest/test.db root list   → error: invalid choice: '/tmp/…'
uv run ae root --db /tmp/aetest/test.db list   → 唯一能用的写法
```

**原因** `cli.py:593` 的 `common`（含 `--db`）只挂在 group parser 上，`cli.py:599-628、702-770` 的叶子 parser（`root add|list|remove`、`tag add|remove`、`works …`、`collections …`、`optimize …`、`report …`、`db info|reindex-fts`）没有继承；`_open_db` 用 `getattr(args,"db",None)`，取不到就回落到 `AE_DB` / `data/assets.db`（423 MB 生产库）。同时 `root list`、`db reindex-fts` 还缺 `--json`，与"每个读命令都有 `--json`"的契约不符。

**建议** 所有叶子 parser 加 `parents=[common]`（保留 `--db` 在叶子），或把 `--db` 提到顶层 parser；若检测到命令行里出现过 `--db` 而解析结果不是它，直接报错，避免误写生产库。

---

### P1-8 `.aeignore` 只对目录生效，文件规则完全失效

```sh
printf 'ignored.txt\n' > <root>/.aeignore
uv run ae scan --all
sqlite> select path from locations where path like '%ignored.txt';  → 命中（不该入库）
```

**原因** `scan.py:263` 只在裁剪 `dirnames` 时调用 `ignore.ignored(rel, True)`；文件循环（`scan.py:267-283`）没有 `ignore.ignored(rel, False)`。`Ignore` 类本身的匹配逻辑是对的（单测过 `Ignored.txt` → True），只是文件分支没接上。

**建议** 文件循环里加 `if ignore.ignored(rel, False): continue`；补一个 `.aeignore` 单测（当前 `tests/` 完全没有）。

---

### P1-9 `ae optimize apply` 非交互直接 EOFError

```sh
uv run ae optimize apply 3 --rule render-orphan < /dev/null
# EOFError: EOF when reading a line   （cli.py:408 完整 traceback）
```

**原因** `cli.py:405-411` 在 `--yes` 缺失时无条件 `input()`，不检查 tty。

**影响** agent / cron / CI 里跑这条命令必然崩。

**建议** `if not sys.stdin.isatty(): print("run: N proposals; non-interactive, pass --yes", file=sys.stderr); return 2`；MCP 通道本来就是非交互，行为保持一致。

---

### P1-10 文档描述的 quarantine 流程走不通

AGENTS.md 写："`ae optimize apply <run-id> --quarantine-dir D` moves the file…"，但 v1 六条规则（`optimize.py:38-150`）没有任何一条产出 `action='quarantine'` 的 proposal，`tests/test_optimize.py:66` 也是**手写 SQL 插的 proposal**才测到 `_quarantine`。也就是说 agent 按文档只能走到 `tag`/`lifecycle` 动作，quarantine 只能靠直接改库。

**建议** 给需要物理降级的规则加 quarantine 动作（例如 `ocr-noise` 在带 `--quarantine-dir` 时产出 `action='quarantine'`，否则只打标签）；或者把 AGENTS.md 的措辞改回"手工构造 proposal"。

---

### P1-11 错误处理裸 traceback / 静默空结果

```sh
uv run ae optimize report --rule nope   → ValueError traceback, exit 1
uv run ae search --root nosuch --json  → [] , exit 0   （无法区分"无结果"与"条件写错"）
```

`main()`（`cli.py:774-782`）没有任何异常兜底。`get`/`works show` 用的是干净的消息（`unresolved ref: …`、`no such work: 999`），但 `ValueError`/`OperationalError` 全是 traceback；`--root` / `--category` / `--license` / `--topic` 的值非法时返回空列表。

**建议** `main()` 捕获 `ValueError`/`sqlite3.Error` → `print(f"error: {e}", file=sys.stderr); return 2`；对已知枚举型 filter（root 名、category、license）在查询前校验，未命中任何值时报错；同时补 `SIGPIPE` 处理（`ae report duplicates --json | head` 现在会抛 `BrokenPipeError`）。

---

## P2 — 语料适配与性能

### P2-12 代码文件完全不抽取正文，代码库不可检索

`extract.py:26` 的 `TEXT_EXTS = {.md .txt .tex .csv .log .json .yaml .yml}`，不含 `.py .ts .js .css .sh .toml …`。pdoom 有 70 个 `kind=code` asset（58 `.ts` + 11 `.py`），`texts` 表里 0 条代码正文：

```sh
uv run ae search --query Demucs   # analysis/align.py 里明明有 demucs，但搜不到
# 只命中 README.md / LLM-ROLE-ANALYSIS.md / lyrics.json / audio.json
uv run ae search --query segment  # 只命中一个 md
```

**建议** 扩展 `TEXT_EXTS`（`.py .ts .tsx .js .jsx .css .html .rs .go .c .h .sql .sh .toml .ini .cfg`），并对标识符做 camelCase / snake_case 拆分后写入 FTS，这样 `timeline` 能命中 `getTimeline()`。

### P2-13 音频没有 `duration_ms`

只支持 mp4/mov 的 box walk（`extract.py:39-93`）。pdoom 的两个 mp3（3.4 MB / 857 KB）`duration_ms` 均为 `null`，`mime` 有值。音乐/视频语料里这是核心元数据。

**建议** 纯 stdlib 解析 MP3 帧头 + Xing/Info 头算时长；或探测 `ffprobe` 是否存在，有则用、无则保持 `null`。

### P2-14 真实库 423 MB 中 323 MB 是 FTS 重复存储

```text
dbstat 前 3 名（/tmp 副本，只读统计）
assets_fts_content  208 MB   ← 正文原文（每行 ≤1 MB）
assets_fts_data     115 MB   ← 倒排索引
scan_state           14 MB
```

`texts` 表（`db.py:108-110`）只有 `kind/chars/truncated/extracted_at`，**正文只在 FTS 里存一份**；`reindex_fts`（`search.py:77-91`）还要靠 `CREATE TEMP TABLE _ae_fts_snap AS SELECT … FROM assets_fts` 对自身做快照才能重建 —— 一旦 FTS 表损坏或被清空，正文永久丢失。

**建议** 正文落到 `texts.body`（或独立 `blobs` 表），FTS 改成 `content=''` 的 contentless 或 `content='texts'` 的 external-content 表；`reindex_fts` 从 `texts` 重建；加 `INSERT INTO assets_fts(assets_fts) VALUES('optimize')` 定期压缩索引。预计能省 200-300 MB。

### P2-15 常见词搜索 12 秒（limit 5）

```sh
time uv run ae search --query the --limit 5 --json   # 11.87 s
```

**原因** `search.py:254-275`：FTS 查询没有 `LIMIT`，`snippet()` 对所有命中行求值，全部拉进 Python dict，最后才 `merged[offset:offset+limit]` 切片。32k asset / 208 MB 正文下代价极高。

**建议** SQL 里直接 `LIMIT ? OFFSET ?`（先按 `bm25` 排序取页，再只对这一页算 `snippet`）；`--query` 时把 `snippet()` 从 SQL 里拿出来，对最终页按 asset_id 二次查询。

### P2-16 "断点续扫"名不副实

`scan.py:286` 只在每个 root 走完时 `conn.commit()` 一次。走 62k 文件的大 root 中途被打断，整个 root 的 `scan_state` 全部回滚 —— 而 AGENTS.md 写的是 "interrupted scans resume"。

**建议** 每 N 个文件（或每 500 ms）commit 一次（保留 WAL），或把 `_scan_root` 拆成批提交，保证 `scan_state` 已落盘。

### P2-17 `export-sidecars` 默认写进用户仓库

`ae export-sidecars` 在 pdoom 根目录写出 157 个 `.ae/**/*.json`（628 KB），包含 `.gitignore.json`、`.lock.json`、42 个字体、58 个 ts 的 sidecar；没有 `--dry-run`，也没有按 category 排除。

**建议** 默认要求显式 `--out` 或 `--root`；提供 `--dry-run`；默认跳过 `kind=code/font` 等无元数据价值的文件侧车（或提供 `--only-tagged`）。

### P2-18 `scan` summary 把新文件同时计入 new 和 updated

```text
首次扫描: {"scanned":157,"hashed":157,"new":157,"updated":157}
```

`scan.py:229` 无条件 `summary.updated += 1`（`summary.new += 1` 在 209 行）。建议 `updated` 只统计已有 asset 的新增/变更 location（`if not is_new`），否则监控/日志无法判断增量。

### P2-19 `report duplicates` 在真实库无上限输出

真实库返回 `multi_location_count: 14843`，`multi_location_assets` 全量展开（约 105 KB JSON）。建议加 `--limit`（默认 50）+ `--count-only`。

### P2-20 杂项

| 项 | 现象 | 位置 |
|---|---|---|
| `works merge` 允许自合并 | `ae works merge 1 1` → `{"kept":1,"merged":1}` | `adopt.py` |
| `collections asset add` 只收整数 id | 文档写 `<coll>`，但 `ae collections asset add music-video X` → `invalid int value` | `cli.py:735` |
| `root add` 允许同路径注册多个 root | `scan --all` 扫描量翻倍：`scanned 314`（157×2） | `cli.py:80-92` |
| `norm_tag` 无 Unicode 归一 | `café` 的 NFC / NFD 形式是两个不同 tag | `model.py:15-17` |
| MCP 非法 JSON 静默丢弃 | 收到 `not json` 不回 `-32700`，直接忽略 | `mcp.py:369-370` |
| `adopt-manifest` 单行坏 JSON 整批崩 | `json.loads(line)` 无 try/except | `adopt.py:54` |
| quarantine 文件已不存在仍标记 | `if os.path.exists` 跳过 move，却照样 `lifecycle='quarantined'` | `optimize.py:266-299` |
| quarantine 多 location 只搬一个 | 硬链接对里另一半仍存在于原位，asset 却标 quarantined | `optimize.py:280-297` |
| `BrokenPipeError` | `ae report duplicates --json \| head` → traceback | `cli.py:60` |
| `uv.lock` 被 `.gitignore` | 应用项目锁文件不入库，环境不可复现 | `.gitignore:5` |

---

## 测试缺口

`tests/`（34 用例）未覆盖以上任何一个 P0/P1：

- `.aeignore` 文件规则（`grep -rn aeignore tests/` → 无）
- `--db` 参数位置（`grep -rn '\-\-db' tests/` → 无）
- 查询含引号 / `%` / `_`
- 多词 AND 语义（含 FTS 未命中的词）
- 打标签后 `--query` 检索
- CLI 路径的 `optimize apply --quarantine-dir`（现在测试是手插 proposal + 直接调 `optimize_apply`）
- `root remove` → 重扫 → `missing` pass
- 原地改文件后 `get <path>` 指向哪个 asset

建议补齐为一个 `tests/test_regressions.py`，每条对应上面一个编号（P0-1 … P1-11），先红后绿。

---

## 修复顺序建议

**第一批（都是几行，当天可做）**

1. 查询词清洗（P0-2）+ LIKE 转义（P0-3）
2. 多词 AND 改为 WHERE 内 AND（P0-1）
3. 叶子 parser 补 `parents=[common]`、补 `--json`（P1-7）
4. 文件分支加 `ignore.ignored(rel, False)`（P1-8）
5. `input()` 前检查 tty（P1-9）
6. `main()` 兜底异常 + SIGPIPE（P1-11）
7. 写操作后 `upsert_fts_row`（P0-6）
8. `updated` 只统计非新建（P2-18）

**第二批（结构性）**

9. 原地改文件时作废旧 location（P0-4）—— 数据正确性，优先级最高
10. `root remove` 拒绝/自愈（P0-5）
11. 正文挪到 `texts.body` + external-content FTS，`reindex_fts` 从 `texts` 重建（P2-14）
12. 搜索加 SQL `LIMIT`、snippet 后置（P2-15）
13. scan 分批 commit（P2-16）

**第三批（语料适配）**

14. 代码文件入 `TEXT_EXTS` + 标识符切分（P2-12）
15. mp3 时长（P2-13）
16. quarantine 规则化（P1-10）、sidecar 默认更保守（P2-17）、其余杂项 P2-20

---

---

# 第二轮复审（修复后）

代码在 16:14–16:28 之间被修改：新增 `asset_engine/importer.py`（`ae import`）、schema v2（contentless FTS + `texts.body`）、`ae works add`、CLI 错误处理与 `--db` 修复、`tests/test_regressions.py`（58 个用例全绿）。以下全部为复测结果。

## 1. 第一轮问题复测表

| 编号 | 状态 | 复测证据 |
|---|---|---|
| P0-1 多词 OR 泄漏 | ✅ 已修 | `search --query "timeline zzqqxy"` → 0 条（原 8 条） |
| P0-2 引号崩溃 | ✅ 已修 | `search --query 'ab"cd'` → `[]`，无 traceback |
| P0-3 LIKE 通配符 | ✅ 已修 | `--query "zzz100%"` → 0；`--query "timeline_engine_zzz"` → 0 |
| P0-4 原地改文件 | ✅ 已修 | 改 `README.md` → `superseded:1`；`get README.md` 指向新 asset；旧 asset `status='missing'` 且无 location（副作用见 N3/N8） |
| P0-5 root remove 脱根 | ✅ 已修 | `root remove` 有 location 时拒绝（提示 `--force`）；`--force` 分离后再 `root add`+scan → `root_id` 重新关联、`search --root` 有结果、删文件后 `missing:1` |
| P0-6 tag 后搜不到 | ✅ 已修 | `tag add X` → `--query X` 命中 1；`tag remove X` → 0 |
| P1-7 `--db` 位置 | ✅ 已修 | `root list --db`、`db info --db --json`、`tag add … --db` 均生效 |
| P1-8 `.aeignore` 文件规则 | ✅ 已修 | `ignored.txt` 不入库；`docs/` 目录规则剪掉 4 个 md |
| P1-9 非交互 apply | ✅ 已修 | 无 tty 时打印 `non-interactive, pass --yes to apply`，exit 2 |
| P1-10 quarantine 不可达 | ✅ 已修 | `render-orphan` 现在产出 `action='quarantine'` proposal；无 `--quarantine-dir` 时 `deferred_quarantine:1` 且保持 `proposed`；带目录时两个硬链接 location 都搬走 |
| P1-11 错误处理 | ✅ 已修 | 坏 rule/root/category → `error: …` + exit 2（不再是 traceback / 空列表） |
| P2-12 代码不可检索 | ✅ 已修 | `texts` 含 `.ts`×58、`.py`×11；新增 `split_identifiers()` camelCase/snake_case 拆分 |
| P2-13 mp3 无时长 | ✅ 已修 | `pdoom.mp3` 156720 ms、`YTDown-40s.mp3` 40071 ms |
| P2-14 FTS 重复存储 | ✅ 已修 | `assets_fts` 改 contentless（只余 index 105 MB），正文进 `texts.body`；真实库 423 MB → 402 MB；v1→v2 迁移自动回填 11,659 行 / 147,967,721 字符；`db reindex-fts` 7.7 s 后正文无损 |
| P2-15 常见词搜索 12 s | ✅ 已修 | `--query the --limit 5` 11.87 s → **0.17 s**；`椭圆` 0.07 s；分页 `--offset` 正确 |
| P2-16 断点续扫 | ✅ 已修 | `scan.py` 新增 `COMMIT_EVERY` 分批提交；`--limit 5` 后再扫 `unchanged:5` |
| P2-17 sidecar 写进仓库 | ✅ 改进 | 新增 `--dry-run` / `--only-tagged` / `--skip-kinds`；默认行为未变 |
| P2-18 new/updated 双计 | ✅ 已修 | 首扫 `new:157, updated:0` |
| P2-19 duplicates 无上限 | ✅ 已修 | `--limit` / `--count-only` 已加 |
| P2-20 杂项 | ✅ 已修 | `works merge` 自合并被拒；`collections asset add <name>` 接受名字；同路径 root 被拒；`norm_tag` NFC 归一；MCP 非法 JSON 回 `-32700`；`adopt-manifest` 坏行 → `bad_lines:1, bad_line_numbers:[2]` 不崩 |

> 未复测：BrokenPipe（`| head` 场景难以稳定构造）。

## 2. 新增功能验证

`ae import`（14 个 MCP 工具之一）在 pdoom 副本上跑通：3 个文件入 `imports/loose/`（hardlink），重名自动 `-2`；重复导入 → `already_present`；零字节跳过；`--report` 落盘 JSON；`--work/--role` 建 work_part；`--tag` 写入 manual tag 并刷新 FTS；MCP `import` 调用正常。

`ae works add` 正常；schema v1→v2 迁移在真实库副本（423 MB / 32,476 assets）上验证：`db_version 2`、标签/关系/正文/FTS 全部可用。

并发（`scan --rehash` 与 20 次 `tag add` 并行）无 `database is locked`，标签全部落库（27 条）。

## 3. 新发现问题（N1–N11）

### N1 `ae import --to` 可以写到 root 之外（相对 `..` 与绝对路径都行）【P1】

```sh
uv run ae import /tmp/aetest/src/evil.txt --root ci --to "../../../../tmp/aetest/escape" --json
# dest_dir /tmp/aetest/ci/../../../../tmp/aetest/escape
# imported /tmp/aetest/ci/../../../../tmp/aetest/escape/evil.txt     ← 实际落在 /tmp/aetest/escape/

uv run ae import /tmp/aetest/src/abs.txt --root ci --to /tmp/aetest/absdest --json
# imported /tmp/aetest/absdest/abs.txt                              ← os.path.join 吞掉 root
```

后果：
- `locations.path` 存的是**未规范化**路径 `/tmp/aetest/ci/../../../../tmp/aetest/escape/evil.txt`；`ae get /tmp/aetest/escape/evil.txt` → `unresolved ref`，只能靠原样字符串解析到。
- 该 location 仍挂 `root_id=1`（ci），但文件不在 root 下：rescan 走不到它、`stats.by_root` 把它算进 ci；`export-sidecars` 的 `rel.startswith("..")` 守卫（`sidecars.py:135`）会静默跳过它（未写出越界 sidecar，这点是对的）。

**原因** `importer.py:90` `if to: return os.path.join(root["path"], to)`，没有 `realpath` 归一 + `startswith(root)` 校验；AGENTS.md 写的是 `--to RELDIR`。

**建议** `to = os.path.normpath(os.path.join(root["path"], to))` 后校验 `to == root_path or to.startswith(root_path + os.sep)`，否则 `raise ValueError("--to escapes the root")`；存入 `locations.path` 前统一 `os.path.realpath`。

---

### N2 `already_present` 静默丢弃全部投递元数据，但报告仍声称已写入【P1】

```sh
uv run ae import /tmp/aetest/src/invoice.md --root ci --work 2 --role draft --json
# items: [{'status': 'already_present', 'dest': None, 'role': 'draft'}]  ← 报告说 role=draft
sqlite> select * from work_parts where work_id=2;   → 空
```

`--tag / --topic / --project / --license / --credit / --work / --role` 在 `already_present` 分支（`importer.py:150-167`）全部跳过；而 item 里仍写着 `work_id` 和 `role`，`--report` JSON 也一样。

**影响** agent 依据押金报告认为元数据已落库，实际什么都没写；同一文件第二次导入（例如换了 work/角色/版权）也不会补上。

**建议** 对 `already_present` 也执行元数据写入（`add_tag` / `work_part_add` / rights / facet、FTS 刷新）；若有意不写，则把 item 的 `role/tags` 置空并加 `"metadata_skipped": true`，让报告不说谎。

---

### N3 `search` 默认返回被原地修改顶掉的 missing asset（path 为空字符串）【P1】

```sh
# 原地改 README.md 触发 supersede 后
uv run ae search --query "version" --json
# asset 1  status=missing  path=''     ← 幽灵命中，正文是旧版本
# asset 2  status=ok       path=/tmp/aetest/cf/doc.md
```

P0-4 修复后旧 asset 失去全部 location → `_fts_fields()` 取不到 path 写 `""`，但 FTS 行仍保留旧正文。默认检索（`--status` 未指定）会把这些行排在前面，agent 拿到的结果是**没有路径、无法打开**的。

**建议** `search()` 默认加 `a.status != 'missing'`（除非显式 `--status missing`）；或在删除旧 location 时同时清掉该 asset 的 `texts.body`/FTS 行；或保留最后已知 path 并标 `note='superseded'`。

---

### N4 `annotate --meta` 传非对象 → AttributeError traceback【P2】

```sh
uv run ae annotate audio/pdoom.mp3 --meta '[1,2,3]' --json
#   File ".../cli.py", line 337, in _merge_meta
#     for k, v in src.items():
# AttributeError: 'list' object has no attribute 'items'   (exit 1)
```

`cli.py:336-337` 假设 `--meta` 是 JSON object，没做 `isinstance(parsed, dict)` 校验。建议校验后报 `error: --meta must be a JSON object`。

---

### N5 `relate` 不校验关系类型，拼错就写入垃圾关系【P2】

```sh
uv run ae relate app/src/timeline.ts audio/pdoom.mp3 bogus-type --json
# {"src":91,"dst":147,"type":"bogus-type","changed":true}
sqlite> select type,source from relations;  → bogus-type|manual
```

AGENTS.md 列了 7 种固定类型（`generated-by / version-of / translation-of / part-of / duplicate-of / variant-of / source-of`），`relations._write_relation` 不校验（`relations.py:39-58`），三处规则/优化都只认白名单里的类型 → 拼错的关系既进库又永远不被任何逻辑看到，还会出现在 sidecar 的 relations 里。

**建议** 在 `_cmd_relate` 与 `relations._write_relation` 校验 `type in RELATION_TYPES`（可留一个 `--force`/`custom:` 前缀逃生口）。

---

### N6 `rate` 不校验取值范围【P2】

```sh
uv run ae rate audio/pdoom.mp3 99 --json   → {"rating": 99.0}
```

`cli.py:316-323` 直接 `UPDATE assets SET rating=?`；`--rating-min` 等查询随之被污染（我测试库里 `--rating-min 3` 返回 2 条，其中一条就是 99）。建议限定 `0..5`（或 `0..1` 归一）并在越界时报错。

---

### N7 空标签入库【P2】

```sh
uv run ae tag add audio/pdoom.mp3 "" --json   → {"added":[""]}
sqlite> select name,namespace,norm from tags;  → | |      (tag_id=2, norm='')
```

`db.ensure_tag` 没有对 `norm == ''` 的拦截，`ae tag add` / MCP `tag` 都能造出空标签行。建议 `ensure_tag` 里 `if not norm: raise ValueError("empty tag")`。

---

### N8 原地修改会无限累积 `missing` asset（无 GC）【P2】

同一文件连续改 4 次后：

```text
new 1 / superseded 1   ×4
sqlite> select status,count(*) from assets group by 1;
missing|4      ← 每次编辑永久留下一个 missing asset
ok|154
assets_fts: 158（含 4 条幽灵行）
```

每次编辑都新建一个 asset，旧的降级为 `missing` 且没有任何回收途径；`ae report missing` 因此永远在增长（真实库目前 `missing=0`，但这个语义会让「missing」等于「曾经改过」，而不是「文件丢了」）。

**建议** 加 `ae db gc --missing-before <days>`（或 `report missing` 里排除 `note='superseded'`），并让 supersede 走 `lifecycle='superseded'` 而非 `status='missing'`，与用户可感知的「文件丢了」区分开。

---

### N9 `import` 绕过 `.aeignore`；`.aeignore` 自己被当成 asset 收进库【P2】

```sh
printf 'imports/\n' > <root>/.aeignore
uv run ae import newfile.md --root cj        → imported，落在 imports/loose/
uv run ae scan --all
# scanned 2 (seed.md + .aeignore)，imports/ 被剪掉
sqlite> select path from locations;  → .aeignore | seed.md | imports/loose/newfile.md
```

后果：`ae import` 直接调 `scan._process_file`，不读 root 的 `.aeignore` → 押金放进了扫描器永远跳过的目录，此后不再被 rehash/extract（半追踪状态）；`.aeignore` 自身（和 `.gitignore`）作为 `ext=''` 的 asset 入库（第一轮也如此），建议加进 `SKIP_FILES` 或至少不提取/不索引。

---

### N10 `import --link move` 对已在库文件是静默 no-op；hardlink 押金与源文件共享 inode【P2】

```sh
uv run ae import /tmp/aetest/ci/imports/loose/newplot.png --root ci --to archive --link move --json
# already_present 1, imported 0   ← 文件没被移动，也没有任何提示
```

- 想把文件挪进 `archive/` 的意图被 dedupe 短路；建议 `--link move` + `already_present` 时执行 relocate 并更新 location.path（或至少 `note` 提示）。
- 默认 `--link hardlink` 意味着**之后修改源文件会就地改写语料副本**（我实测：重写 `/tmp/aetest/src/fig01.jpg` 后，`ci/imports/loose/fig01.jpg` 内容随之改变，重扫触发 supersede、旧 asset 变 missing）。这是有意行为（docstring 写了 "in-place edits propagate on rescan"），但应在 `ae import --help` / AGENTS.md 里加明显警告，或对生成物默认 `copy`。

---

### N11 `ae tags --query` 仍是未转义的 LIKE（P0-3 同类，漏改的第二处）【P2】

```sh
uv run ae tags --query "%" --json   → 3（全部标签）
uv run ae tags --query "_" --json   → 2
```

`cli.py:290-291` `t.name LIKE ? OR t.norm LIKE ?`，`f"%{args.query}%"` 未转义。第一轮只修了 `search`。建议统一用一个 `_like_escape` + `ESCAPE '\'` 复用（`ae works list`、`ae collections` 若有同类查询一并改）。

---

## 4. 第二轮建议

**先修（小改动）**
1. N1 `--to` 逃逸校验 + `realpath` 归一（安全/正确性，最重要）
2. N3 默认检索过滤 `status='missing'`（或在 supersede 时清 FTS/正文）
3. N2 `already_present` 补齐元数据写入或让报告说实话
4. N4 校验 `--meta` 为 object；N7 拒绝空标签；N6 校验 rating 范围；N5 关系类型白名单
5. N11 `ae tags --query` 转义

**排期**
6. N8 missing asset 回收 + 用 `lifecycle='superseded'` 区分「被新版本取代」与「文件丢失」
7. N9 `import` 读 `.aeignore`；`.aeignore/.gitignore` 不作为 asset 入库
8. N10 `--link move` 的 relocate 语义；hardlink 押金警告

**回归测试建议**（加进 `tests/test_regressions.py`）
- `--to ../escape` 与 `--to /abs` 必须报错
- 原地改文件后 `search` 不返回 missing 行
- `import --work` 对 `already_present` 文件仍建 work_part（或报告不写 role）
- `relate bogus-type` / `rate 99` / `tag add ""` 必须被拒

---


*附：本轮测试产生的临时文件在 `/tmp/aetest/`（`test.db`、`edge.db`、`corpus/` 语料副本、`real-ro.db` 生产库只读副本），可随时删除；`pdoom-video-main` 已恢复原状（测试中删除的 `lyrics/lyrics.src.js` 已按原 sha1 / mtime / 权限还原，仅目录 mtime 变化）。*

---

# 第三轮复审（第二次修复后）

17:16–17:26 又一轮修改：5,168 行、69 tests 全绿。`ae db gc` 新增（N8），N1–N11 均修复。

## 1. N1–N11 复测

| 编号 | 状态 | 复测证据 |
|---|---|---|
| N1 `--to` 逃逸 | ✅ | `--to "../../../../tmp/aetest/escape3"` → `error: --to escapes the root …` exit 2；绝对路径同样拒；目标目录未创建 |
| N2 already_present 丢元数据 | ✅ | 对已在库的 `README.md` 重导 `--work 1 --role draft --tag value:dep` → `work_parts` 与 `asset_tags` 均有行 |
| N3 search 幽灵行 | ✅ | 原地改 `ENGINE.md` 后 `--query` 只返回新 asset；`--status missing` 显式可查 |
| N4 annotate 非对象 | ✅ | `error: --meta must be a JSON object` exit 2 |
| N5 relate 类型 | ✅ | `error: unknown relation type: 'bogus-type' (valid: …; --force to …)` exit 2；`--force` 可选逃生口 |
| N6 rate 范围 | ✅ | `error: rating out of range 0..5: 99.0` exit 2 |
| N7 空标签 | ✅ | `error: empty tag name` exit 2 |
| N8 missing 累积 | ✅ 部分 | 新增 `ae db gc [--days N] [--dry-run]`；supersede 改为 `lifecycle='superseded'`、`report missing` 分 `superseded` / `truly_missing`（但见 R3-1/R3-2） |
| N9 .aeignore | ✅ | `.gitignore`/`.aeignore` 不再入库（pdoom 扫 155 个而非 157）；`import` 进忽略目录 → `error: destination 'imports' is ignored by .aeignore — pass --force …` |
| N10 move/relocate | ✅ | `--link move` 对已在库文件 → `status: relocated`，location 更新 |
| N11 tags LIKE 转义 | ✅ | `ae tags --query "%"` → 0，`"_"` → 0 |

**新增能力验证**：`db gc` 能级联清 `locations/texts/asset_tags/work_parts/…` + 显式清 `scan_state`/`assets_fts`（实测删除某 missing+superseded asset 后各表无残留）。并发、迁移、搜索性能、smoke 扫全部命令（stats/tags/works/collections/db/report/infer-relations/optimize/export-sidecars）均正常。

## 2. 第三轮新发现

### R3-1【P0】资产重新获得 location 时不回滚 `status`/`lifecycle`（删了再恢复、改回旧版本都会命中）

`_process_file` 的快路径（`scan.py:197-208` `hit` 分支）会 `status='ok'`，但走完整个流程的分支（`scan.py:272-285` `lrow is None` 插入 location）**不重置** `status`/`lifecycle`，也不更新 `last_seen`。而删了再恢复 / 改回旧内容必然走慢路径（inode/mtime 变了）。

**复现 A：删除后恢复**

```text
drop.md 已入库并打 tag → 删文件 → scan（status=missing, note=gone）
→ 重新写回同内容 → scan: {'new': 0, 'updated': 1, 'missing': 0}
sqlite> select asset_id,status,lifecycle from assets;
1|missing|active          ← location.note 已清（NULL），但 status 还是 missing

uv run ae search --query drop       → 0 条（活文件！）
uv run ae get drop.md               → status=missing, lifecycle=active
uv run ae report missing            → missing_assets 1, truly_missing 1   ← 文件就在那儿
```

**复现 B：改回旧内容（版本回退）**

```text
AAA → scan(asset1 ok) → BBB → scan(asset1 missing/superseded, asset2 ok)
→ AAA → scan: {'new': 0, 'updated': 1, 'superseded': 1}
sqlite> select asset_id,status,lifecycle from assets;
1|missing|superseded     ← 正被当前文件指向，却标 missing+superseded
2|missing|superseded
sqlite> select location_id,asset_id,path from locations;
1|1|/tmp/aetest/cr/f.md     ← 活 location 挂在 missing asset 上
```

**放大效应（数据丢失）**：`db gc` 只按 `status='missing' AND lifecycle='superseded' AND last_seen < …` 选，缺少 `NOT EXISTS (SELECT 1 FROM locations …)` 守卫。实测对一个**活文件**的 asset（已打手动 tag）执行 `db gc --days 1`：

```text
gc candidates: [1] → collected 1
select asset_id from assets;      → 只剩 2（活文件 1 被删）
select count(*) from asset_tags;  → 0（手动 tag 随级联消失）
scan --all                        → new: 1，重建为 asset 3，tag 没了
```

**根因** 不变量「有活 location ⇒ status='ok' 且 lifecycle≠'superseded'」只在 `hit` 分支维护。

**建议**
1. 在 `lrow is None` 插入后统一：`UPDATE assets SET status='ok', lifecycle=CASE WHEN lifecycle='superseded' THEN 'active' ELSE lifecycle END, last_seen=? WHERE asset_id=?`；
2. `db gc` 加 `AND NOT EXISTS (SELECT 1 FROM locations l WHERE l.asset_id=assets.asset_id AND l.note IS NOT 'gone')`；
3. 加一条不变量测试：随机做「增/改/删/恢复/回退」序列后断言 `有 location ⇒ status='ok'`、`默认 search 能看到每个活文件`。

---

### R3-2【P2】`db gc` 的时间比较混用了两种时间戳格式，同日资产永不命中

```sh
uv run ae db gc --days 0 --dry-run --json      → candidates: 0   （刚创建的 superseded 资产）
sqlite3> select last_seen, datetime('now','-0 days'), last_seen < datetime('now','-0 days');
2026-12-23T00:00:00Z | 2026-12-24 09:46:46 | 1     ← 手工回拨后就能命中
```

`now_iso()` 写的是 `%Y-%m-%dT%H:%M:%SZ`，而 `cli.py:637` 阈值是 `datetime('now', ?)`（`%Y-%m-%d %H:%M:%S`，无 `Z`）。字符串比较时第 10 位 `'T'(84) > ' '(32)`，同一天的资产永远不满足 `<` —— 实际生效的回收年龄比 `--days` 多 1 天（边界漂移）。

**建议** 统一格式：比较用 `strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)`，或把 `last_seen` 存成 `%Y-%m-%d %H:%M:%S`（与库里其它 `datetime('now')` 默认值一致）。

---

### R3-3【P2】`db gc` 缺少 `locations` 存在性守卫

见 R3-1 放大效应：只靠 `status/lifecycle` 标志选，不校验「真的没有活 location」。即使修了 R3-1，仍建议加守卫作为防御（flag 可能被 optimize/手动 SQL 改歪）。

### R3-4【P3】`db gc` 输出字段名不一致

`--dry-run` 返回 `{"candidates": n, "asset_ids": [...]}`，实际执行返回 `{"collected": n}` —— agent 需要两个分支两种字段名。建议 dry-run 也用 `collected` 或固定 `preview/result` 结构。

## 3. 第三轮结论

- 修得快、修得准：N1–N11 全部命中根因，且同步补了 `tests/test_regressions.py`（69 tests）。
- 但 R3-1 说明修复停在“报告的那个复现”：P0-4 修了「改文件 → 新 asset 接管 path」，却没把「path 回到旧 asset」这条对称路径一并覆盖；`db gc` 又把它放大成元数据丢失。
- 建议把“不变量测试”作为下一轮的主要投入（见评分）。

---

# 第四轮复审（第三次修复后）

17:57–18:01 又一轮修改：6,564 行、75 tests 全绿。新增 `test_r3_invariant_sequence`（随机操作序列）+ `test_fuzz_queries_and_refs`（查询/ref fuzz），正是上一轮建议的两项。

## 1. R3-1…R3-4 复测

| 编号 | 状态 | 复测证据 |
|---|---|---|
| R3-1 回归不变量 | ✅ | 删后恢复：`1|ok|active`，手动 tag 保留，`search drop` 命中，`report missing` → `truly_missing:0`；改回旧版本：旧 asset 回到 `ok/active`、新 asset 转 `missing/superseded`、`search AAA` 命中 2 |
| R3-2 gc 时间戳 | ✅ | 同日资产 `db gc --days 0 --dry-run` → `collected:1`（原 0） |
| R3-3 gc 活 location 守卫 | ✅ | 手工把带活 location 的 asset 改成 `missing/superseded` + `last_seen` 回拨到 2020 → `gc --days 1` → `collected:0`（不删） |
| R3-4 输出形状 | ✅ | dry-run 与实际执行同形：`{collected, dry_run, days, rows{10 张表}, asset_ids}`；真实运行 `rows` 与实际级联一致（`texts:1, assets_fts:1`） |

**独立验证**：我自己写了 40 步随机序列（write/delete/restore/touch/gc × 3 文件 × 每步 `scan --all`），每步断言：① 文件存在 ⇒ 有 location 的 asset `status='ok'`；② 无重复 `locations.path`；③ 每个活文件的 token 能被默认 `search` 命中且首条就是它 → **0 violations**。另外重跑了前两轮的全部回归点（多词 AND、引号、通配符、.aeignore、tag→FTS、mp3 时长、代码正文、各参数校验）均保持修复。

**遗留（可接受）**：`gc --days -1` / `--days 99999` 不崩但返回 0 候选（负数语义未校验）；`collected` 在 dry-run 下含义是“将收集数”（文档已说明同形）。

## 2. 第四轮新发现（均为 P2）

### R4-1 `scan` 把 `lifecycle='superseded'` 一律回滚为 `active` —— 抹掉 `version-supersede` 规则的裁定

R3-1 的修复把不变量写成“有活 location ⇒ `lifecycle≠'superseded'`”，但 `lifecycle='superseded'` 在引擎里有**两种含义**：

1. 原地改文件自动降级（`status='missing'`，应该回滚）—— `scan.py` supersede 分支写入；
2. `optimize apply --rule version-supersede` 对版本链旧版的裁定（`status='ok'` + 活 location，**不应该回滚**）—— `optimize.py:113`。

`scan.py:278-289` 的慢路径不看前一个 `status`，无条件把 `superseded → active`。而慢路径只要 mtime/size/inode 变了就会进，`scan --rehash` 更是全进：

```sh
draft_v1.md / draft_v2.md → infer-relations → optimize apply --rule version-supersede --yes
sqlite> select asset_id, lifecycle from assets;
1|superseded        ← 正确：v1 被版本链裁定为旧版

 touch draft_v1.md   # 只改 mtime，内容没变
uv run ae scan --all
sqlite> select asset_id, lifecycle from assets;
1|active            ← 裁定被抹掉
# 或直接 scan --rehash：2 个 asset 的 lifecycle 全被抹
```

副作用：`value:superseded-candidate` 标签还在，`lifecycle` 却是 `active`（状态自相矛盾）；下次 `optimize report` 又把它当候选重新提案，形成“应用 → 被扫描抹掉 → 再应用”的循环。真实库目前 `lifecycle='superseded'` 为 0（还没跑过 version-supersede），但一旦启用就会命中。

**建议** 把回滚限定在“刚重新获得 location”的情形，而不是看 lifecycle：

```sql
UPDATE assets SET status='ok',
  lifecycle=CASE WHEN status='missing' AND lifecycle='superseded' THEN 'active' ELSE lifecycle END,
  last_seen=? WHERE asset_id=?
```

更彻底的方案：把“自动降级”与“裁定”分开存（如 `lifecycle='auto_superseded'` vs `'superseded'`，或把原因写进 `meta.supersede = {reason: 'inplace-edit'|'version-chain'}`），这样不变量不再需要枚举例外；同时把 AGENTS.md:198 的不变量改写成带条件的表述。

---

### R4-2 MCP `db` 工具没有 `gc`，与 CLI 不对齐

```json
{"method":"tools/call","params":{"name":"db","arguments":{"action":"gc","days":0}}}
→ {"content":[{"text":"ValueError: unknown db action: gc"}],"isError":true}
```

`mcp.py:157-160` 的 enum 还是 `["info","reindex_fts"]`，description 也没改。AGENTS.md 把 MCP 写成主要 agent 面，这意味着 agent 无法通过 MCP 做回收，只能走 CLI（而 MCP 连接时又拿不到 CLI 的 `--db` 语境）。

**建议** enum 加 `gc`，参数 `days`/`dry_run`，并在 `_tool_db` 分支复用 CLI 的同一实现（最好抽到 `db.gc_assets()` 供两边调用）。

---

### R4-3 MCP `export_sidecars` 静默忽略 `dry_run`，要“干跑”却真写了文件

```sh
# 请求 dry_run:true
{"name":"export_sidecars","arguments":{"dry_run":true,"only_tagged":true}}
→ {"written":1,"dry_run":false}      ← 实际写出 1 个 sidecar
find <root>/.ae -type f | wc -l   → 1
```

`mcp.py:314-315` 只传了 `root`/`out`，schema 也没声明 `dry_run`/`only_tagged`/`skip_kinds`；而 JSON-RPC 层不做参数校验，未知参数直接丢弃 → 调用方以为在看预览，实际发生了写入。这类“静默降级为写”比报错更危险。

**建议**（1）`_tool_export_sidecars` 透传三个新参数、schema 同步；（2）给 `tools/call` 加最小参数校验（未知键报错或返回 `ignored_args` 提示）；（3）加一条 parity 测试：对每个工具断言“CLI 有的参数，MCP schema 里也有”。

---

## 3. 第四轮结论

- R3-1 这个 P0 修得干净，且配上了我建议的不变量序列测试和 fuzz（75 tests）；我的独立 40 步随机验证 0 违规。
- 代价是修复“过头”：不变量写得比事实强，把 `version-supersede` 的裁定也当成该回滚的状态（R4-1）。
- 新增能力（`db gc`、`export-sidecars --dry-run` 等）只落在 CLI，MCP 侧没跟上（R4-2/R4-3）；R4-3 是“要求干跑却写入”，对 agent 而言是静默副作用。

---

# 第五轮复审（提交 be0151d，19:03）

`git show --stat`：+`exporting.py`、`near.py`、`skill/asset-engine/{SKILL.md,references/*}`、`LICENSE`、`.github/workflows/ci.yml`、`dist/`；`AGENTS.md` 313 → **173 行**（贡献者指南，指向 skill）；89 tests 全绿。

## 1. 上一轮问题 + COMPARISON roadmap 复测

| 项 | 状态 | 复测证据 |
|---|---|---|
| R4-1 `version-supersede` 裁定被抹 | ✅ | `optimize apply --rule version-supersede` 后 `touch` + `scan` + `scan --rehash` → `1|ok|superseded` 保持；R3-1 不变量仍成立（我另跑 50 步混合序列 write/delete/restore/touch/gc/import/optimize/rehash → **0 违规**） |
| R4-2 MCP `db` 缺 `gc` | ✅ | `{"name":"db","arguments":{"action":"gc","days":0,"dry_run":true}}` → `{"collected":1,"dry_run":true,…}`；`days:-1` → `ValueError: days must be >= 0` |
| R4-3 MCP `export_sidecars` 忽略 `dry_run` | ✅ | `dry_run:true` → `written:1, dry_run:true` 且 **未创建** `.ae/`；未知参数 `dry_rn` → `unknown argument(s) for export_sidecars: dry_rn`（`tools/call` 现在拒未知键） |
| ① `ae tag alias/parent` + MCP | ✅ 功能 | `tag alias add goth style:gothic` / `parent add art style:gothic` / `alias list` 都工作；MCP `tag` action `alias_add/alias_remove/alias_list/parent_add/parent_remove/parent_list` 可用（参数名 `name`+`target`，documented）；parents 明写「declarative, no query-time inheritance」——诚实。**但 alias 的查询语义有 bug，见 R5-1/R5-2** |
| ② `report duplicates --near` (dHash) | ✅ 功能 | 造 `a_orig.jpg`（256×144）+ `a_small.jpg`（128×72, q70）→ 距离 1 成对；`b/c` 不误配；二次运行 `cached:4, hashed:0`；`--threshold 3` 生效。**规模问题见 R5-5** |
| ③ `ae export` + `import-sidecars` | ✅ 功能 | `--format csv/jsonl/bibtex --out` 无 `--json` 时写文件 + 摘要；`@book` 按 active book work 输出；`import-sidecars` 回灌 tags/rating（加性，不删 DB 里的现有 tag）、`--dry-run` 有效、坏 JSON + 未知 path 记 `skipped`。**输出格式 bug 见 R5-3，`--out` 行为 bug 见 R5-4** |
| ④ `ae annotate --text-file` | ✅ | 写 `texts.body`（63 字符）→ 立刻 `search --query uniquetokenxyz` 命中 → `get` 的 `text.head` 显示；`texts.kind` 记成 ext（`jpg`），小瑕疵 |
| ⑤ LICENSE + CI + build | ✅ | `LICENSE` MIT；`pyproject.toml:6 license = "MIT"`；`.github/workflows/ci.yml` = `uv sync` + `pytest` + `uv build`；`dist/` 有产物 |
| ⑥ AGENTS.md → skill 拆分 | ✅ | `AGENTS.md` 173 行贡献者指南 + 指针 + `ln -s … ~/.agents/skills/asset-engine` 安装行；`skill/asset-engine/SKILL.md` 86 行（name/description + 10 条硬规则 + 4 配方）+ references 275 行；`commands.md` 的每个 flag 抽查（`--publishable`/`--near --threshold`/`--text-file`/`--force`/`--recursive`/`--only-tagged`…）均存在；`ae path <ref>` 新增 |

其余：`db gc` 已改 `<=`（同秒可收）、负数 days 报错、输出统一 `{collected, dry_run, days, rows, asset_ids}`；`connect` 加 `busy_timeout=5000`；`tests/test_cli_mcp_parity.py` 级 parity 测试 + `test_r4_mixed_ops_invariants`；smoke 扫 14 个命令全 ok；真实库 `report duplicates --near` 可跑。

## 2. 第五轮新发现

### R5-1【P1】按 tag alias 搜索会返回**全部带任意标签的资产**（`--tag-not <alias>` 返回 0）

```sh
uv run ae tag alias add goth style:gothic
uv run ae search --tag goth            → 4 条（库里总共 4 个资产）
uv run ae search --tag style:goth      → 4 条
uv run ae search --tag-not goth        → 0 条（本应 3 条）
uv run ae search --tag style:gothic    → 1 条（对照，正确）
```

**原因** `search.py:294-306` 的 `tag_frag` 生成的片段没有把 OR 包起来：

```python
frag = "(t2.norm=?)"                      # 或 "(t2.namespace=? AND t2.norm=?)"
frag += " OR t2.tag_id IN (SELECT tag_id FROM tag_aliases WHERE alias_norm IN (?,?))"
```

拼进 `EXISTS (… WHERE at2.asset_id=a.asset_id AND {frag})` 后 SQL 解析成
`(at2.asset_id=a.asset_id AND t2.norm='goth') OR (t2.tag_id IN (SELECT …))`
—— OR 分支没有 `asset_id` 相关性，只要 alias 目标 tag 被**任何**资产使用，EXISTS 对所有资产为真（我的 8 资产库里返回 8 条；`--tag-not` 则 NOT EXISTS 恒假 → 0 条）。用 sqlite 手跑加括号版本 → 精确 3 条。

**影响** 一旦库里存在 alias（现在有管理入口了就容易建），按 alias 检索会静默给出全量错误结果，是 P0-1（多词 OR 泄漏）同族的「查询语义静默退化」。**这是 v1 起就潜伏的代码**——之前没有 alias 写入入口所以不可达，roadmap ① 把它变成可达。

**建议** `frag = f"({frag} OR t2.tag_id IN (…))"`；给 `--tag <alias>` / `--tag-not <alias>` 各加一条断言（`tests/` 里目前只有 parity 列表提到 `alias`，没有语义测试）。

---

### R5-2【P2】`ae tag add <ref> <alias>` 不解析 alias，会新建同名 tag（与 `tag remove` 不对称）

```sh
uv run ae tag add f.md goth      → {"added": ["goth"]}   # 新建 tag_id=4 name='goth'
uv run ae tag remove f.md goth   → removed 1             # 这一步会解析 alias 删掉 style:gothic
sqlite> select name,norm from tags;  → style:gothic | art | goth | value:superseded-candidate
```

`remove_tag`（`db.py:357`）查 `tag_aliases`，`ensure_tag`（`db.py:273-293`）不查 → 加标签走别名会造成标签空间分叉（同一个概念两个 tag），且 `tags --json` 里多出一条无资产引用的 `goth`。

**建议** `ensure_tag` 开头先按 `norm_tag(name)` 查 `tag_aliases` 命中则返回目标 tag_id（`tag add` 与 `tag remove` 对齐）。

---

### R5-3【P2】`ae export` 的标签列重复 namespace：`style:style:gothic`

```csv
.../a_orig.jpg,"style:style:gothic,plate",,,,
```

**原因** `exporting.py:39`（CSV/JSONL）与 `:99`（BibTeX keywords）写的是
`CASE WHEN t.namespace='tag' THEN t.name ELSE t.namespace || ':' || t.name END`，
但 `tags.name` 在 `ensure_tag` 里已经过 `tag_display(ns, local)` = `ns:local`（`model.py:35-37`）→ 拼了两次。所以**任何命名空间标签导出都会双前缀**（`value:value:superseded-candidate`、`style:style:gothic`）；BibTeX 的 `keywords` 同样。

**建议** 直接用 `t.name`（它已经是显示名），或 `CASE WHEN t.namespace='tag' THEN t.name ELSE t.namespace||':'||replace(t.name, t.namespace||':', '') END`；加一条「导出 CSV 的 tags 列等于 `ae get` 的 tag 名」断言。

---

### R5-4【P2】`ae export --format csv|jsonl --out FILE --json` 静默不写文件

```sh
uv run ae export --format csv --out /tmp/exp.csv --json
# → 打印全量 rows 数组到 stdout，/tmp/exp.csv 不存在
uv run ae export --format csv --out /tmp/exp.csv        # 不带 --json → 才写文件 + 摘要
```

**原因** `cli.py:388-391`：`rows = export_rows(...)` → `if args.json: _out(args, rows); return 0` → 后面的 `if args.out: open(...)` 永远到不了。bibtex 分支（`cli.py:377-387`）先处理 `--out` 所以没这个问题。而 `skill/references/commands.md:58` 写的是「`--out` writes the file and prints a summary」——文档与行为相反。

**建议** 把 `--out` 写入提前到 `if args.json` 之前（与 bibtex 分支同构），`--json` 只是「输出机器可读的摘要」而非「输出全部行」。

---

### R5-5【P2】`report duplicates --near` 在 13.7k 图上内存 1.0 GB / 3.9 s，缓存只省 hash 不省配对

```sh
/usr/bin/time -l uv run ae report duplicates --near   # 真实库（32k assets，13,693 张图）
"candidate_pairs": 5957994, "truncated": true
        3.86 real   1030799360 maximum resident set size   ← 1.03 GB
第二次运行结果一样（cached 13,693 但配对阶段重跑）
```

**原因** `near.py:87-107` 把 8 个 8-bit 分桶内所有 `combinations()` 塞进一个 Python `set`；真实库里 621 张图 dHash 全为 0（纯色/空白页），仅这一桶就 19 万对，总候选 596 万对全部进内存后才做 Hamming 过滤，且 `pairs` 只保留前 50 条 → 99.99% 的候选白算。

**建议**（都不加依赖）
1. 先按 `dhash` 值分组：完全相同的 hash 折叠成一个「组」，只输出组信息（`count` + 成员），不再展开 `C(n,2)`；
2. 分桶枚举时用有界堆 / 边算边过滤，或命中 `limit` 且 `distance` 已排序时提前停止；
3. 输出里补一个 `total_pairs`（截断前计数），现在只知道 `truncated:true`。

附带设计注记：`report duplicates --near` 是「读命令」但会写 `assets.meta.dhash`（缓存），严格说不是只读；文档已说明 cached，可接受。

---

### 小项

- `annotate --text-file` 后 `texts.kind` 记的是资产 ext（`jpg`），不是来源标记（`slm`/`body`）；`get` 的 `text.kind` 跟着显示 `jpg` 容易误读。
- 只读数据库 + 未缓存 dhash 的组合没验证（缓存命中路径正常）；`--near` 首次运行会对 DB 写入缓存。

## 3. 第五轮结论

- 上一轮 3 项 + roadmap 六条**全部交付并可用**：这是四轮里单次交付量最大的一次（+`exporting.py`/`near.py`/`skill/`/CI/LICENSE，+14 tests）。
- 但两个「老代码 + 新入口」的坑同时被打开：alias 有写入入口后立刻暴露 **R5-1**（query 里 OR 优先级，静默全量错误）与 **R5-2**（add 不解析 alias）；新导出功能也带出 **R5-3**（重复 namespace）与 **R5-4**（`--json --out` 不写文件）。共同点：**新功能的写路径做了，读/导出路径缺测试**。
- 性能面：核心（scan/search/reindex/gc）依旧很好；`--near` 是新增里唯一有量级风险的（1 GB RSS / 13.7k 图）。

---

# 第六轮复审（提交 953bd2b，20:56）

`git show --stat`：`formats.py` 193 行 + `formats.d/` + `extract.py` +375 行（6 个新 extractor）+ `near.py` 重构 + `tests/test_formats.py` 241 行 + `tests/test_matrix.py` 138 行；**100 tests 全绿**。

## 1. R5-1…R5-5 + 附录 A/B 复测

| 项 | 状态 | 复测证据 |
|---|---|---|
| R5-1 alias 搜索 OR 优先级 | ✅ | `tag alias add goth style:gothic` 后：`--tag goth`→1（f.md）、`--tag style:goth`→1、`--tag-not goth`→1（g.md）、`--tag style:gothic`→1、`--tag-not style:gothic`→1 |
| R5-2 `tag add <alias>` | ✅ | `tag add g.md goth` → `asset_tags` 落 `style:gothic`（tag_id 1），`tags` 表无新 `goth`、`tags --json` 只有 1 条 |
| R5-3 export 双 namespace | ✅ | CSV tags 列 `style:gothic`（不再 `style:style:gothic`），BibTeX keywords 同修 |
| R5-4 `--out` + `--json` | ✅ | `export --format jsonl --out /tmp/… --json` → 打 `{"format","out","rows"}` 且文件写入（838 B）；无 `--out` 时 `--json` 仍出 rows 数组 |
| R5-5 `--near` 内存 | ✅ | 真实库 13,693 图：**1.03 GB → 42.9 MB RSS**（3.81 s 不变）；输出 `exact_groups`（621 张同 hash 折成一组 `members_total:621`，`exact_group_assets:789`）、`total_pairs:4205`、`candidate_pairs`、`oversized_buckets:1`、`truncated:true` |
| 附录 A ①–⑧ | ✅ | 见下表 |
| 附录 B 注册表 | ✅ | `formats.py` 193 行，`rules` / `extract` / `near` 的集合全部 `formats.ext_set(...)` 派生；`MIME_OVERRIDES`；`.yml`/`.yaml` 同表 |
| 附录 B drop-in | ✅ | `AE_FORMATS_D=/tmp/…/dropin uv run ae scan` → `xyz_fmt.py` 加载并注册 `.xyz`（`3d/3d/xyz`，width 11 height 22，正文可搜）；同目录 `broken.py`（import 时 raise）被隔离；extractor 内 raise 也被吞掉 |
| Matrix 测试 | ✅ | `tests/test_matrix.py` 对 tag/alias/parent/rate/relate/annotate/…/gc 走「写→读回」；我另跑 40 步混合 fuzz → **0 违规** |

**附录 A 逐项（实测）**

| 素材 | 现在 |
|---|---|
| `.glsl/.vert/.frag/.wgsl` | `code / code_examples / shader`，正文进 FTS：`fbm`→plasma.frag、`textureSample`→lens.wgsl、`"precision highp float"`→3 个文件 |
| `.gltf` / `.glb` / `.obj` | `3d / 3d / gltf|glb|obj`；`model/gltf+json`、`model/gltf-binary`、`text/plain`；`EllipticTorus`→gltf、`TorusKnot`→obj 可搜 |
| `.ipynb` | `code / code_examples / notebook`，cells 正文入库；`elliptic_curve`、`椭圆曲线 notes` 命中 |
| `.mid/.midi` | `audio / music / midi`，**`duration_ms=250`**（waltz 240 ticks@480, 500000µs → 250 ✓）；`Grand Piano`、`elliptic curve waltz` 可搜 |
| `.strudel` / `.tidal` | `code / music / strudel|tidal`，`sometimes`→strudel、`bd*4`→strudel+tidal+mjs |
| `.svg` | `width=240,height=120` 出现，`--has-dims` 现在包含 SVG |
| `music/` 目录 | `cover.jpg` → `image / images / figure`（不再 music/midi）；`--category music` 只剩 strudel/tidal/mid（3 个） |
| `.mjs` / `.ts` | `code / code_examples / javascript`；`.ts` mime 变 `text/plain`（原 `video/mp2t`） |
| `.flac` / `.ogg` / `.m4a` | 注册了 extractor（`.m4a`→2000 ms ✓、合成 ogg→2000 ms ✓、**`.flac` 有 bug 见 R6-2**）；`.opus` 明确标 L0 |

pdoom 语料回归：155 文件入库（`.gitignore`/`.aeignore` 不入库），`code_examples` 从 11 涨到 **71**（58 `.ts` 现在有 kind），`--query makeTimeline` → ts、`yieldChannel` → engine.ts；`timeline zzqqxy`/`ab"cd`/`zzz100%` 仍 0。

## 2. 第六轮新发现（R6-1…R6-7）

### R6-1【P2】`svg_dims` 的宽度正则回溯：`width="100%"` → **10×10**、`width="240px"` → 24×12、单引号属性 → 无尺寸

```text
width="100%" height="100%" viewBox="0 0 300 150"  → {'width': 10, 'height': 10}   ← 错，且 viewBox 不再回退
width="240px" height="120px" viewBox="0 0 480 240" → {'width': 24, 'height': 12}   ← 错
width='240' height='120'                          → {}                            ← 单引号不认
width="240.5" height="120.25"                     → {'width': 240, 'height': 120} ← 正常
viewBox="0,0,320,200"                             → {'width': 320, 'height': 200} ← 正常
```

**原因** `extract.py:_SVG_ATTR_RE = r'''\s*=\s*"\s*([\d.]+)\s*(?![%a-z])'''`：
1. `[\d.]+` 遇到 `%`/`p` 会**回溯少取一位**（`100%` 取 `10`、`240px` 取 `24`），而不是失败；
2. 只有双引号；
3. 一旦 `w`/`h` 被“找到”，`if w is None or h is None` 就不走 `viewBox` 了 → 错误的 10×10 覆盖掉正确的 300×150。

**影响** 响应式 SVG（`width="100%"`）和 px 单位 SVG 是大多数导出工具的默认写法 → 尺寸错、`--has-dims` 给错值，且真实尺寸（viewBox）被遮蔽。

**建议** `rf'''{attr}\s*=\s*["']\s*([\d.]+)\s*(?:px)?\s*["']'''`（不匹配 `%` 直接失败 → 回落 viewBox），并补 4 条变体测试（`%`、`px`、单引号、`%`+viewBox）。

**补充（第七轮实测，回应「为什么没修、是否有冲突」）**

- **无冲突、无阻塞**：把两处修复打在仓库副本上（`/tmp/aetest/fixcheck`）后 **101 tests 仍全绿**，且四个变体全部正确：`100%`+viewBox → `300×150`、`240px` → `240×120`、单引号 `width='240'` → `240×120`、`width="240"` → `240×120`；真实 2 s FLAC → `2000 ms`。
- **修复要改两处正则**（上条建议只写了第一处）：`_SVG_VIEWBOX_RE` 同样只认双引号（`viewBox='0 0 300 150'` → `{}`），需把引号类改成 `["']`；`pt`/`em` 单位仍按「不支持 → 回落 viewBox」处理即可。
- **没有测试锁死旧行为**：`tests/test_formats.py::test_svg_dims` 只断言 `width="240"`（双引号）与双引号 viewBox，`grep flac tests/` 为空 —— 所以修不修都不影响现有断言，不动它的原因只能是排期（本轮提交标题/内容都是「REVIEW appendix C」，R6 的修复列在《第六轮待办》里）。
- 唯一需要拍板的小决定（不是冲突）：SVG 单位策略（`%` → 回落 viewBox、`px` 接受、`pt/mm/cm/em` → 回落或换算）、`flac` 的 `max_block` 回退公式要不要删/改对、以及 CI 里怎么放 FLAC/OGG 用例（建议直接 commit 一个 0.1 s 的小 FLAC/OGG 二进制，或合成 STREAMINFO 头，不要依赖 runner 装 ffmpeg/afconvert）。

### R6-2【P2】`flac_duration_ms` 采样率位宽取错（`si[10:14] >> 4` = 28 位而非 20 位）→ 真实 FLAC 2 秒算成 **7 ms**

```sh
afconvert -f flac -d flac tone.wav tone.flac     # 真实 2.0 s FLAC
python -c "from asset_engine.extract import flac_duration_ms; print(flac_duration_ms('/tmp/aetest/tone.flac'))"
→ 7        （预期 2000）
# int.from_bytes(si[10:14],"big") >> 4  → 11289647（44100 应为 0b1010110001000100 的 20 位）
```

STREAMINFO 里 sample rate 是 **20 位**（bits 80–99），必须 `si[10:13]` 再 `>> 4`；代码在 `total_samples` 分支和 `max_block` 回退分支都用了 `si[10:14]`，两处都错。**而且 `tests/` 没有任何 flac/ogg 测试**（`grep flac tests/` → 仅注释），所以没被挡住。

**建议** `sr = int.from_bytes(si[10:13], "big") >> 4`（两处）；用真 FLAC fixture（或合成 STREAMINFO）断言 2000 ms；顺带把 `max_block` 回退公式（`(max_block-1)*min_block` 量纲不对）删掉或改对。

### R6-3【P3】drop-in extractor 异常被静默吞掉，`unreadable` 不计数（与 `formats.d/README.md` 说法不符）
README 写「a broken module (import or call error) is skipped / counted `unreadable`」；实测：`boom()` 抛异常 → `scan` 返回 `unreadable: 0`，asset 正常入库（无 dims/正文），无任何计数或提示。建议 `extract_asset` 返回状态位（或包里 `meta.extract.error="ExtractorError: boom"`），scan 计入 `unreadable` 或 `meta`。

### R6-4【P3】`.ipynb` 只认 v4（`cells[]`），v3（`worksheets[].cells[]`）返回 `{}`
`nbformat 3` 的 notebook 是 `{"worksheets":[{"cells":[…]}]}`；实测 v3 → `{}`（v4 正常）。`for cell in (nb.get("cells") or [])` 改成 `cells = nb.get("cells") or [c for ws in nb.get("worksheets") or [] for c in ws.get("cells") or []]` 即可（1 行）。

### R6-5【P3】`.yml` 的 subtype 是 `json`
`register([".json", ".yml"], Format(kind="data", subtype="json"))` → `.yml` 归类 `data/json`，`.yaml` 是 `data/yaml`；不一致（cosmetic，facet 过滤 `--subtype json` 会带上 yml）。

### R6-6【P3】`ogg_duration_ms` 把整个文件读进内存（`f.read()`）
大 `.ogg`（几百 MB 音频/视频）会一次性读入；flac 只读头 34 字节。可改成 seek 头页 + 尾部最后若干 KB 找最后 granule。另 `.opus` 仍是 L0（`Registry` 无 extractor），其实 Opus 时长 = `last_granule/48000 - pre_skip`，在 `ogg_pages` 里多 ~10 行就能算。

### R6-7【P3】MIDI 时长用「最后出现的 tempo」乘全部 tick（已注明是 estimate）
带 tempo 变化的曲子会偏差：我构造的「前半 500000、后半 250000、共 960 ticks」真值 750 ms，输出 500 ms。文档写了"last-tempo estimate"，可接受；若要准确，按 tick 顺序累积 `Δticks * tempo` 即可（多 ~10 行）。

## 3. 第六轮结论

- 第五轮 R5-1（P1）+ R5-2…R5-5 + 附录 A 的 8 条 + 附录 B 的注册表 + drop-in，**15/15 全部交付并可用**；`formats.py` 让「加格式 = 一行 + 一个函数」成立，`AE_FORMATS_D` 隔离也实测通过；100 tests、矩阵测试、我的 40 步 fuzz 0 违规。
- 新问题集中在**新写的两个 extractor 的边界写法**（svg 正则回溯、flac 移位）——共同点还是「测试只测了 happy path」：`test_svg_dims` 只写 `width="240"`，`tests/` 里没有 flac/ogg 用例。

## 4. 第六轮待办（很小）

| # | 事项 | 来源 | 估量 |
|---|---|---|---|
| 1 | `_SVG_ATTR_RE` 支持单引号、`px`、拒绝 `%`（失败回落 viewBox）+ 4 条变体测试 | R6-1 | ~4 行 + 测试 |
| 2 | `flac_duration_ms` 两处 `si[10:13] >> 4`；删/改 `max_block` 回退；补 flac（+ogg）用例 | R6-2 | ~4 行 + 测试 |
| 3 | 真 FLAC/OGG 小 fixture 进 `tests/`（各 30–40 KB，或 0.2 s 的极短文件） | R6-2 | — |
| 4 | drop-in extractor 异常计数 / 写 `meta.extract.error` | R6-3 | ~6 行 |
| 5 | `.ipynb` v3 `worksheets[].cells`；`.yml` subtype→`yaml`；`ogg` 尾读；`opus` 时长 | R6-4/5/6 | ~15 行 |

---

*附：本轮测试产生的临时文件在 `/tmp/aetest/`（`r8*.db`、`c8*/` 副本等），可随时删除；`pdoom-video-main` 未改动。*

---

---

# 第七轮复审（提交 7b41f39，21:39 · 附录 C 落地）

`git show --stat`：`model.py` −146、`rules.py` −97、`db.py` −25、`search.py` −29、`optimize.py`/`sidecars.py`/`exporting.py`/`relations.py` 小改、新增 `tests/test_dead_names.py`（100 行）；**101 tests 全绿**；`asset_engine/` **6,299 → 6,049 行（−250，估计 −190）**。

## 1. 附录 C 交付复测

| 项 | 状态 | 证据 |
|---|---|---|
| C.1 `model.py` 死 dataclass | ✅ | 177 → **40 行**；只剩 `SOURCE_RANK`/`norm_tag`（NFC）/`split_tag`/`tag_display`；`dataclasses` import 也随之删 |
| C.1 `db.py` `asdataclass`/`row_dict` | ✅ | 已删；`db.py` 511 → 506 行（含新增 `primary_path`） |
| C.1 `rules.py` 残留 | ✅ | `parse_rel`/`normalize_license`/`md_tags` 已删；另外**自查出连带死掉的** `tokenize`/`STOP_TOKENS`/`TOPIC_STYLES`（`md_tags` 一走它们就没人用了——我上一轮「删前扫描」确实没标出来，这条自纠正是对的）；rules.py 347 → 250 行 |
| C.1 `optimize.py` `QUARANTINABLE` | ✅ | 已删 |
| C.1 `AGENTS.md` 模块表 | ✅ | `model.py` 行不再说 dataclasses、`db.py` 行不再说 `asdataclass` |
| C.1 AST 守卫 | ✅ | `tests/test_dead_names.py`：扫 `asset_engine/*.py` 模块级名 vs engine+tests+pyproject 的引用（`Name`/`Attribute`/`ImportFrom`/字符串字面量/console-script）；`ALLOWLIST` 只有 `DROPINS_LOADED`；CI 跑 `pytest` 即包含 |
| C.2 `RENDER_EXTS` 单一来源 | ⚠️ 见 R7-1 | `formats.render` 标志 + `formats.RENDER_EXTS`；`optimize.py:32`、`relations.py:23` 都改成 `formats.RENDER_EXTS`——**但集合从 4 个变 7 个** |
| C.2 `db.primary_path` | ✅ | 新增 `db.py:248`；6 处调用（`search`×2、`sidecars`、`optimize`×3、`relations`、`exporting`、`importer`、`cli`），旧 `search._rel_endpoint_path` 删除，`test_path_command` 同步改调 `dbmod.primary_path` |
| C.2 `like_escape` 公开 | ✅ | `search.py:38` 改名，`cli.py:292` 改调 |
| C.3 文档去重 | ✅ | `AGENTS.md` 179 → 172 行（`db gc` 选择条件/FTS tokenizer/MCP wire 只留 1 行指针 → `contract.md` §…），contract.md 175 → 187 行；REVIEW 保留为账本（选的是我给的 option 2） |

**行为不变性验证（我自己跑的）**

- `pytest`：**101 passed**；`test_dead_names.py` 单独 1 passed。
- 真实库副本（32,476 assets）：`infer-relations --dry-run` → `{generated-by:3918, translation-of:431, version-of:444, part-of:12120, ocr-hint:0}`；`optimize report` → `{render-generated:3918, render-orphan:2189, version-supersede:444, ocr-noise:43, generator-keep:77}`；`db gc --days 30 --dry-run` → 0；`scan --all` → `scanned 62976 / unchanged 62973`；`report duplicates --near` → `images 13693, exact_group_assets 789, total_pairs 4205`，**42.9 MB RSS**；`export --format bibtex` 正常 —— 与提交说明的数字**完全一致**。
- pdoom 语料 facet 分布（`category|subtype|topic` top-8）重构前后逐行一致（`r8p.db` vs `r9f.db`）。
- 我另跑 40 步混合 fuzz（write/delete/restore/touch/gc/rehash/import/optimize）→ **0 违规**；格式语料（`.svg/.frag/.wgsl/.gltf/.glb/.obj/.ipynb/.mid/.strudel/.tidal/.mjs/.jpg`）的分类/尺寸/时长/正文与前一轮一致；search 语义（多词 AND、引号、`%`、`makeTimeline`/`yieldChannel`）、alias 搜索与 `tag add <alias>` 全部保持。

**守卫本身的行为（实测，含其对偏置的说明）**

| 场景 | 结果 |
|---|---|
| 加一个从未引用的模块级函数 | ❌ FAIL（正确） |
| 加一个从未引用的模块级常量 `DEAD_CONST = 5` | ❌ FAIL（正确） |
| 加一个死函数，但别处函数里有同名局部变量 `shadowed_name = 42` | ✅ PASS（**遮蔽**，与你说明一致：宁漏不假阳） |
| 死函数名只作为精确字符串字面量出现（`{"str_disp": 1}`） | 该函数 PASS（字符串分派场景需要）；同文件新建的 `_MAP` 本身 ❌ FAIL（正确） |
| 死函数名只在句子里被提到（docstring 句子） | ❌ FAIL（正确，句内提及不算引用） |
| 函数只在 f-string 里被调用 `f"{fstring_used()}"` | PASS（正确，`Name` 节点被计到） |

**遮蔽在今天有没有藏东西？** 我另跑了更严的统计（把「弱引用」分离出来：无限定 `attr`、函数内同名 `Store`、字符串匹配 vs 强引用：`ast.Name(Load)`/限定属性/`ImportFrom`/pyproject）：`asset_engine/` 共 **247 个模块级名字，0 个只靠弱引用活着** —— 也就是说「局部同名遮蔽」这个偏置目前没有掩盖任何死代码，可以接受。可选的收紧办法（若以后想）：用 `symtable`/作用域解析只把 `Load` 计数，但会把「字典键/字符串分派」弄坏，需要更复杂的例外表 —— 现在这版够用。

## 2. 第七轮新发现

### R7-1【P2】C.2 的 `render=True` 把 `RENDER_EXTS` 从 4 个扩到 7 个（`.avi/.mkv/.m4v` 也成了「渲染容器」）—— 这不是「不改变功能」

```text
旧：RENDER_EXTS = (".mp4", ".mov", ".gif", ".webm")            # optimize.py:31 与 relations.py:22 两份
新：formats.RENDER_EXTS = ('.avi', '.gif', '.m4v', '.mkv', '.mov', '.mp4', '.webm')
    ← 是给整个 video 组 [".webm", ".mkv", ".avi", ".m4v"] 都打了 render=True
```

**实测后果**（合成语料 `book/media/videos/Scene/…` + `book/scripts/Scene.py`）：
- `optimize report`：`.mkv/.avi/.m4v` 现在会被提 `render-orphan` 的 3 条 proposal（lifecycle + quarantine + tag）；旧版只会提 `.mp4/.mov/.gif/.webm`（我的 4 文件样本里旧版 1 个候选、新版 2 个资产 = 3 个）。
- `infer-relations`：`generated-by` 关系从 2 条（mp4 + webm）变 **4 条**（多出 `.avi`、`.mkv`）。
- 为什么提交里“real-DB identical”没发现：真实库只有 `.gif`×836、`.mp4`×6236，**没有** `.avi/.mkv/.m4v`（`select ext,count(*) … where ext in ('.avi','.mkv','.m4v')` → 0）。

**怎么办（二选一）**：
- 要严格「不改变功能」：把 `render=True` 只留给 `[".mp4",".mov",".gif",".webm"]`（`formats.py:74`、`:80-83` 几行改动，`RENDER_EXTS` 回到 4 个）；或
- 认定这是有意的扩集：给 `optimize`/`relations` 补一条 `.mkv` 的用例（否则以后没人知道这是「有意」还是回归），并在 REVIEW/commit 里写明。

---

### 其他观察（非缺陷）

- `tests/test_dead_names.py::_defs_in` 只看模块体顶层（`if/try` 块里的定义不查）——保守，只会漏不会假阳，可接受。
- 守卫只扫 `asset_engine/*.py`（不递归子目录）；将来 `formats.d/` 真放 `.py` 时不检查，也符合「drop-in 自包含」的定位。
- R6-1（`svg_dims` 遇 `100%` → 10×10）与 R6-2（真 FLAC 2 s → 7 ms）**仍然存在**（本次提交没碰 extractor；不是回归，但这轮不能跟着涨分）。

## 3. 第七轮结论

- 附录 C 的 C.1/C.2/C.3 基本按建议落地，且比我估的多删了 ~60 行（−250 vs −190），额外自查出 `tokenize/STOP_TOKENS/TOPIC_STYLES` 的连带死亡；AST 守卫已进 CI 且行为符合说明（宁漏不假阳），**今天 0 个名字靠弱引用存活**。
- 唯一新问题是 C.2 的 `render=True` 下手过宽 → 行为变更（R7-1），且“real-DB identical”的验法天然看不到（语料里没有那三种扩展）。
- R6-1/R6-2 **不是被冲突挡住**：我在仓库副本上打上补丁后 101 tests 仍全绿且行为正确（详见 R6-1 的补充说明）——本轮只是按附录 C 的范围交付，extractor 修复仍在《第六轮待办》里待做。

---

---

# 第八轮复审（提交 17d7861，22:24 · R6/R7 修复 + --reextract）

`git show --stat`：`extract.py` +155、`formats.py`/`importer.py`/`mcp.py`/`cli.py` 小改、`REVIEW.md`+132、`tests/fixtures/{tone.flac(36 KB),tone.ogg(10.6 KB)}` 新增；**111 tests 全绿**；`asset_engine/` 6,049 → **6,139 行**。

## 1. 上一轮遗留（R6-1…R6-7、R7-1）复测

| 项 | 状态 | 复测证据 |
|---|---|---|
| R6-1 `svg_dims` 变体 | ✅ | `width="100%"`+viewBox → **300×150**；`240px` → **240×120**；单引号 `width='240'` → **240×120**；单引号 `viewBox='0 0 300 150'` → **300×150**（第二处正则也修了）；`240pt` → 回落 viewBox **480×240**；测试 `test_svg_dims_variants` 5 条变体 |
| R6-2 FLAC 采样率 | ✅ | 真 fixture（36 KB，2 s）→ **2000 ms**；合成 STREAMINFO 用例有；`max_block` 回退已删（`total_samples==0 → None`，注释写明原因） |
| R6-3 extractor 异常 | ✅ | drop-in extractor 抛 `RuntimeError` → `meta.extract.error = "RuntimeError: extractor exploded"`（`unreadable:0`）；把 drop-in 改好后 `scan --reextract` → `meta` 只剩 `text_chars:20`（旧 error 清除）、正文可搜；`formats.d/README.md` 已改成 `meta.extract.error`（不再说计 `unreadable`） |
| R6-4 ipynb v3 | ✅ | `worksheets[].cells[].source` → `texts` 入库，`notebookv3_token` 可搜 |
| R6-5 `.yml` subtype | ✅ | `.yml → yaml`、`.yaml → yaml` |
| R6-6 Ogg/Opus | ✅（函数）/ ⚠️（注册，见 R8-1） | 真 vorbis fixture → **2001 ms**；真 opus 文件直接调 `ogg_duration_ms` → **2000 ms**；opus-in-ogg（`.ogg` 里装 Opus）→ 2000 ms；241 KB 大 ogg → 3000 ms（头/尾窗口，不再整文件读入）；payload 里含 `OggS` 字节 → 仍取到尾页 granule 2000（尾页 end-match 生效）；截断文件 → None；`> 30` 那条 vorbis id 头判断改成 `>= 30`（注释：旧条件把真 ffmpeg 文件挡了） |
| R6-7 MIDI tempo map | ✅ | 480 tick@500000 + 480@250000 → **750 ms**（原 500，现按 tick 累积） |
| R7-1 `RENDER_EXTS` | ✅ | `formats.RENDER_EXTS == ('.gif','.mov','.mp4','.webm')`（回到 4 个）；`render=True` 只打在 4 个容器上；新增 `test_render_exts_set` 钉死集合（promote 某容器 = 改一行 flag + 同 commit 改测试） |

**新能力 `scan --reextract` 验证**

- c10 语料（12 文件）：`--reextract` → `unchanged:12, reextracted:12`；连跑两次结果一致（幂等）；`--reextract --limit 2` 只处理 2 个。
- 真库副本（32,476 assets / 62,973 文件）：`--reextract` → **62,973 reextracted / 57.8 s**；`meta.dhash` 保留 13,693；1,116 个 SVG 都有尺寸；随后 `infer-relations --dry-run`（3918/431/444/12120/0）与 `optimize report`（3918/2189/444/43/77）与上一轮**完全一致** → 提案中性 ✓。`scan --all` 正常重扫 `unchanged 62973`。
- 我的 40 步混合 fuzz（含 `--rehash` / `--reextract` / import / optimize / gc）→ **0 违规**；pdoom 语料搜索语义回归（多词 AND / 引号 / `%` / alias）保持。

## 2. 第八轮新发现（均 P3）

### R8-1【P3】`.opus` 注册表没接 extractor —— `ogg_duration_ms` 已能算 Opus，但扫描 `.opus` 仍然 `duration_ms = NULL`

```text
extract.ogg_duration_ms("/tmp/aetest/tone.opus")  → 2000 ms      （函数自己支持 OpusHead pre-skip）
formats.get(".opus") → Format(kind='audio', subtype='opus', extractor=None)   ← formats.py:95 还是 "# duration: L0 (ffprobe)"
c10 语料 scan:  media/tone.opus | .opus | duration_ms 空 | subtype opus
               media/tone.ogg  | .ogg  | 2001 ms
               media/tone.flac | .flac | 2000 ms
               media/tone.m4a  | .m4a  | 2000 ms
```
`tests/test_formats.py:323 test_ogg_duration_opus_synthetic` 直接调函数（绕过了注册表），所以没测出这一格。**改 1 行**：`register([".opus"], Format(kind="audio", subtype="opus", extractor="ogg_pages"))`，顺手把注释里的 "L0 (ffprobe)" 改掉；加一条「按注册表遍历每个有 extractor 的 audio ext 跑一遍真 fixture」的断言即可防同类漏接。

### R8-2【P3】`--rehash` 会静默吞掉 `--reextract`（`reextracted: 0`，无警告）

```sh
uv run ae scan --all --rehash --reextract --json
# → {'scanned': 12, 'hashed': 12, 'unchanged': 0, 'updated': 12, 'reextracted': 0}
```
原因：`reextract` 只在 `hit` 快路径里处理（`scan.py:214`），而 `hit` 定义含 `not rehash` → 带 `--rehash` 时恒 false → 走慢路径；慢路径只在 `is_new` 时抽取（`scan.py:304-305`）。两个 flag 单独用都对，组合时后者静默失效。建议慢路径改 `if is_new or reextract:`（1 行），或在 `args.rehash and args.reextract` 时打印提示。
（另：62,973 文件 `--reextract` 57.8 s 属合理；文档未给量级，可在 `commands.md` 的 scan 行标一句「全量回填是分钟级」。）

## 3. 第八轮结论

- 第七轮报告的 R6-1…R6-7 + R7-1 **7/7 全修**，且修得比我建议的更全：SVG 第二处正则、vorbis 30 字节判断（真 ffmpeg fixture 才暴露的第二个 bug）、opus pre-skip、尾页 end-match 防 `OggS` 误判、`max_block` 坏回退直接删掉并写明理由。新增 `scan --reextract` 并做了**真库回填验证**（1,116 SVG 尺寸 / 12 MIDI 时长），提案中性也验了。
- 两个 P3 都是「接线」类小口子：`.opus` 没有在注册表里挂 extractor（函数是好的）、`--rehash` + `--reextract` 组合静默失效。无 P0/P1/P2。

---

---

# 第九轮复审（提交 d75206f + 67408ff，22:51 / 23:19 · R8 修复 + 附录 D 落地）

`git show --stat`：`formats.py`（`.opus` 挂 `ogg_pages`）、`scan.py`（`is_new or reextract`）、`importer.py` **+172**（dry-run / keep-tree / dropped）、`cli.py` +22、`mcp.py` +8、`skill/SKILL.md` +41（**Deposit triage**）、`commands.md`/`contract.md` 更新、`tests/` 113 → **117**；`LICENSE` 换成 **MITNC-1.1**（MIT + No Capture，source-available，`LicenseRef-MITNC-1.1`）；`asset_engine/` **6,260 行**。

## 1. R8-1 / R8-2 + 附录 D 的 D-1…D-6 复测

| 项 | 状态 | 复测证据 |
|---|---|---|
| R8-1 `.opus` 挂 extractor | ✅ | `formats.get('.opus').extractor == 'ogg_pages'`；走 scan：`tone.opus → duration_ms 2000`（同批 `.flac 2000` / `.ogg 2001`）；新增真 `tests/fixtures/tone.opus` + registry-walk 测试（遍历有 extractor 的 audio ext 跑真 fixture） |
| R8-2 `--rehash --reextract` | ✅ | 小库 3 文件：`hashed 3 / updated 3 / reextracted 3`（原来 0）；真库副本 `--limit 50`：`hashed 50 / reextracted 50`，`db info` 仍 32476 / 62973 |
| D-1 `--keep-tree` | ✅ | 同名树 `README.md` + `srcA/{README,util}.py` + `srcB/{README,util}.py` → `T/README.md`、`T/srcA/README.md`、`T/srcA/util.py`、`T/srcB/README.md`、`T/srcB/util.py` 各就各位、**0 个 `-2`**；不带它仍是拍平（`commands.md` 明写 `--recursive FLATTENS; --keep-tree preserves`） |
| D-2 `--dry-run` | ✅ | 新库 5 文件：`dry_run:true, would_import:5` → 之后 `assets 0 / locations 0`、磁盘 0 文件；真库副本 + 公司概念anime：**696 → 539 would_import + 157 already_present**（157 = sha 已在库，如 `Almendra-Bold.ttf` 在 anime-hack `assets_lib`），**DB 32476/62973 不变**，**0.845 s**，磁盘无落盘；`--link move` 对已存在文件给 `would_relocate`；`--report` 可从计划直接写；MCP `import` 接受 `dry_run`/`keep_tree`/`dropped` |
| D-3 默认 role | ✅ | 不传 `--role` → `work_parts` 5/5 = `asset`；CLI/MCP 默认同步；`--work` help 改成 "(default role: asset)" |
| D-5 `--dropped` | ✅ | `--dropped list.json --report dep.json --dry-run` → report 里 `dropped[0]` 原样带入（path/bytes/reason/license）；坏 JSON → `error: …` exit 2；非 list → `error: --dropped must be a JSON list`；MCP 传数组 OK |
| D-4 `SKILL.md` Deposit triage | ✅ | 三问（生成者优先 / 大而低杠杆第三方只留 C / 中间缓存锁重复）+ 要收/不要收 + procedure（**dry-run first** → 分组 `--recursive --keep-tree --to <work>` → `--role generator|asset|source|licence|doc` → licence/credit → `value:review` → `--report` + `--dropped`）；`contract.md` 同步 |
| 附带 | ✅ | LICENSE MIT → **MITNC-1.1**（SPDX `LicenseRef-MITNC-1.1`，source-available 非 OSI；`pyproject`/`README` 同步）；`commands.md` 标 `--reextract` 全量分钟级 |

**回归（我另跑）**：40 步混合 fuzz（含 `import --keep-tree` / `--dry-run` / `rehash` / `reextract` / `gc` / `optimize`）→ **0 违规**，且 dry-run 的「拟导入」文件没有一条进 DB 或落盘；pdoom scan 155、search 语义（`timeline zzqqxy`/`ab"cd`/`zzz100%`/`makeTimeline`）、alias 搜索、CSV export、`--near`、`db gc`、AST 守卫全部保持；`tests/` 117 全绿。

## 2. 新发现（2 个 P3）

### R9-1【P3】`--dropped` / `--meta-file` 指向不存在的文件 → `FileNotFoundError` traceback

```sh
uv run ae import x --root r --dropped /tmp/nope.json   → FileNotFoundError: …  (traceback, exit 1)
uv run ae annotate 1 --meta-file /tmp/nope.json        → 同样（旧口子，同一原因）
```
`main()` 只 `except (ValueError, sqlite3.Error)`（`cli.py:1123`），不含 `OSError`。**加一个词** `OSError` 即可让这类「文件参数不存在」走干净的 `error: …` exit 2（坏 JSON 已经是对的）。

### R9-2【P3】dry-run 的输出形状与真实运行不对称（两处小别扭）
1. dry-run 返回 `dropped`（列表本体），真实运行返回 `dropped_count`（整数）、列表只在 report 里 → agent 要写两个分支。
2. dry-run 里 `already_present` 条目的 `category` 用的是**源文件名**（`_dry_category`），`would_import` 条目用**目的相对路径** → 对依赖目录约定的类别（`fig/`、`zh/`、`media/videos/`…）预览值可能与落盘后的真实分类不同。

建议：两处统一（两边都给 `dropped_count`，列表放 report；`_dry_category` 改传 dest-relative path）。

## 3. 第九轮结论

- R8-1/R8-2 + 附录 D 的 **D-1…D-6 全部交付并实测通过**；真库/公司概念anime 的数字一致（539+157、DB 不变、0.845 s）；`--dry-run` / `--keep-tree` / `--dropped` 三个接口正好补齐「先给方案 → 人审 → 再落盘」。
- 只剩两个 P3 小别扭（missing file 的 traceback、dry-run 形状），无 P0/P1/P2。

---

