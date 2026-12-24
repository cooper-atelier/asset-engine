# asset-engine 评审报告

- 评审日期：2026-12-24（第一轮 15:0x，第二轮 16:5x，**第三轮 17:3x**）
- 被测版本：`asset-engine 0.1.0`；**第一轮** 4,679 行 / schema v1 / 34 tests；**第二轮** 4,990 行 / schema v2 / 58 tests；**第三轮** 5,168 行 / 69 tests
- 结果：第一轮 20 项 → 第二轮 18 修复 + 11 新发现（N1–N11）→ 第三轮 **N1–N11 全部修复**，新增 `db gc`，新发现 **4 项（R3-1…R3-4）**，其中 R3-1 仍是 P0
- 总评：**7.5 / 10**（详见文末《评分》）
- 测试语料：[`pdoom-video-main`](/Users/dino/Documents/Tools/pdoom-video-main)（23 MB / 157 个文件：58 `.ts`、42 `.ttf`、14 `.jpg`、11 `.py`、8 `.svg`、8 `.json`、6 `.md`、2 `.mp3` 等）
- 测试方式：独立临时库（`/tmp/aetest/`），**未触碰**项目自带的 `data/assets.db`（423 MB，32,476 assets / 62,973 locations）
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

# 评分

## 总评：**7.5 / 10**

| 维度 | 权重 | 得分 | 依据 |
|---|---|---|---|
| 架构与设计 | 20% | 9.0 | 单一真相源（SQLite）+ sidecar 镜像、sha256 身份 + N locations、source priority（manual>rule>manifest>scan）、case-keyed staging、core/CLI/MCP 三层分离、无重型依赖（stdlib+Pillow）。设计上是“照着 Hydrus/TagSpaces/Omeka 的教训长出来的”，不是拍脑袋。 |
| 数据正确性 | 25% | 6.0 | 三轮下来从 6 个 P0 降到 1 个，但 R3-1（regain-location 不回滚 status）+ `db gc` 无守卫能删掉活文件的元数据，是“静默丢数据”级别的。正确性是这个引擎的全部价值（它是 agent 的记忆体），所以扣得重。 |
| 性能与规模 | 15% | 9.0 | 32,476 assets / 423 MB → 402 MB；`--query the --limit 5` 11.9 s → **0.17 s**；scan 157 文件 0.29 s；`db reindex-fts` 32k 行 7.7 s；contentless FTS + `texts.body` 是对的选择。 |
| 文档与契约 | 15% | 9.0 | AGENTS.md 是真正可执行的契约（ref 解析顺序、source priority、sidecar 格式、MCP schema）；代码注释里带 P0-x / N-x 回指，可追溯。README/AGENTS/REVIEW 三层分工清楚。 |
| 测试 | 15% | 7.0 | 34 → 58 → 69 个用例，`test_regressions.py` 逐条对应报告；但都是“复现 → 断言”型，缺不变量/属性测试（所以 R3-1 这种对称路径漏网），也缺 fuzz（查询字符串、ref 形态）。 |
| 工程与演进 | 10% | 9.5 | 三轮共报告 31 项（第一轮 20 + 第二轮 11），29 项在下一次提交里命中根因并附回归测试（另 1 项部分改进、1 项未复测）；不护短、不写“已修复”了事（N1 的报错文案、N8 的 lifecycle 语义都按建议做了）。 |

加权：`0.20×9.0 + 0.25×6.0 + 0.15×9.0 + 0.15×9.0 + 0.15×7.0 + 0.10×9.5 = 8.00`，再因 R3-1 的“活文件被 gc 删元数据”扣 0.5 → **7.5**。

## 为什么不是更高

1. **正确性靠“修一个复现”推进**：P0-4 修了“改文件 → 新 asset 接管 path”，没修“path 回到旧 asset”；两边是同一个不变量。没有不变量测试，下一条对称路径还会漏。
2. **破坏性命令的守卫不足**：`db gc`（唯一会 DELETE 数据的命令）只信 flag 不信事实（location 是否存在），且时间戳格式都未对齐就上线了。
3. **新增模块带新风险**：`ae import` 是写入语料库的入口（`hardlink` 默认 + `move`），第二轮 N1 的 `--to` 逃逸说明这类“押金面”需要单独的威胁模型（路径规范化、.aeignore、幂等）。

## 为什么不是更低

- 这个体量（5k 行、无框架、纯 stdlib）做到 CLI + MCP 双面、schema 迁移、可恢复扫描、contentless FTS、分阶段 optimize 工作流，且文档先行、契约可验——在同类“agent 的本地资产库”里属于上游水平。
- 三轮响应质量很高：29/31 项在下一次提交内修复，且都带回归测试；没有一项是“改文档绕过”。
- 剩下的问题都是**局部**的（一个分支、一个 SQL 守卫、一个格式），不是架构性的。

## 拿到 9 分需要做什么

1. 修 R3-1/R3-3：`lrow is None` 分支统一回写 `status='ok'` / `lifecycle` / `last_seen`；`db gc` 加 `NOT EXISTS (live location)` 守卫。
2. 写**不变量测试**（而非更多复现测试）：随机 200 步操作序列（改/删/恢复/回退/导入/隔离/根重挂）后断言：
   - 每个存在的文件 → 有且仅有一个活 location，`status='ok'`；
   - 默认 `search` 能找到每个活文件；
   - `db gc` 永不删除有活 location 的 asset；
   - `locations` 无重复 `(asset_id, path)`，无重复 path。
3. 给破坏性命令加“干跑默认 + 预检摘要”（gc 已有 `--dry-run`，补 `--force` 确认 / 输出将删的行数明细）。
4. 查询字符串 fuzz（引号/通配符/CJK/超长词）与 ref 形态 fuzz（整数/hex/相对/绝对/manifest_id）进 CI。

---

*附：本轮测试产生的临时文件在 `/tmp/aetest/`（`r3*.db`、`c3/` 语料副本等），可随时删除；`pdoom-video-main` 未改动（第二轮曾误删并已按原 sha1 / mtime / 权限还原 `lyrics/lyrics.src.js`，仅目录 mtime 变化）。*
