# asset-engine 评审报告

- 评审日期：2026-12-24（15:0x → 16:5x → 17:3x → 18:1x → 19:1x → 20:56 / 21:1x → 21:39 / 21:5x → **第八轮 22:24 / 22:3x**）
- 被测版本：`asset-engine 0.1.0`；34 → 58 → 69 → 75 → 89 → 100 → 101 → **111 tests**；`asset_engine/` **6,139 行**；schema v2；`formats.py` 注册表 + `formats.d/` + `tests/test_dead_names.py` + 真 FLAC/OGG fixture（`tests/fixtures/`）+ `scan --reextract`
- 结果：R5-1…R5-5 全修 + 附录 A/B → 附录 C 的 C.1/C.2/C.3（−250 行 + AST 守卫）→ **第八轮：R6-1…R6-7 全修 + R7-1 修（render 集合钉回 4 个）+ 新增 `scan --reextract`（真库回填 1,116 个 SVG 尺寸 / 12 个 MIDI 时长）**，新发现 **R8-1/R8-2（均 P3）**
- 总评：**9.0 / 10**（详见文末《评分》；附录 A 素材格式覆盖 / 附录 B 可扩充性 / 附录 C 精简空间 / **附录 D Deposit triage prompt 与实测**）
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

# 评分

## 总评：**9.0 / 10**（第八轮）

| 维度 | 权重 | 第八轮 | 依据 |
|---|---|---|---|
| 架构与设计 | 20% | 9.5 | 单一来源化保持（`formats` 注册表 + `RENDER_EXTS` 钉死 + `db.primary_path`）；新增 `scan --reextract`（不改 schema、不改 `scan_state` 结构，只在 hit 路径补一次 `extract_asset` + FTS 刷新，~10 行）—— 小改动解决「加格式后旧资产回填」这个大问题。依赖仍只有 Pillow。 |
| 数据正确性 | 25% | 9.0 | R6-1/R6-2/R6-4/R6-5/R6-6/R6-7 + R7-1 **7/7 全修**并全部实测通过（SVG 5 变体、真 FLAC 2000 ms、真 OGG 2001 ms、opus pre-skip 2000 ms、MIDI tempo map 750 ms、`.yml→yaml`、ipynb v3）；真库 `--reextract` 62,973 文件 57.8 s、dhash 保留、infer-relations/optimize 逐项不变；40 步混合 fuzz 0 违规。扣分只剩 R8-1（`.opus` 没在注册表挂 extractor → 扫 `.opus` 仍 NULL）与 R8-2（`--rehash` 吞 `--reextract`），均 P3。 |
| 性能与规模 | 15% | 8.5 | 不变（`--near` 42.9 MB / 3.8 s、搜索 0.17 s、reindex 7.7 s）；`--reextract` 全量 57.8 s（分钟级，可接受但文档未标）。 |
| 文档与契约 | 15% | 8.5 | `formats.d/README.md` 改成 `meta.extract.error`（与实现一致）；AGENTS/README/contract/commands 同步了 `--reextract`；扣分：`formats.py:95` 注释仍写 "L0 (ffprobe)"（函数已支持 opus）；`--rehash --reextract` 组合语义未写明。 |
| 测试 | 15% | 9.0 | 101 → **111**：`test_svg_dims_variants`（5 变体）、`test_flac_duration_synthetic_and_real` + 真 FLAC/OGG fixture（36 KB / 10.6 KB 入库）、`test_ogg_duration_{vorbis,opus}_synthetic` + 真 fixture、`test_ipynb_v3_and_yml_subtype`、`test_midi_tempo_map`、`test_extractor_error_recorded_and_cleared`、`test_scan_reextract`、`test_render_exts_set`（集合钉死）。扣分：`test_ogg_duration_opus_synthetic` 直接调函数，没走注册表 → 漏了 R8-1 那一格。 |
| 工程与演进 | 10% | 9.5 | 上一轮 7 项全部一次交付，还多修出真 fixture 才暴露的 vorbis 30 字节判断 bug；主动给 `--reextract` 做真库回填并验「提案中性」；`REVIEW.md` 也随 commit 更新。 |

加权：`0.20×9.5 + 0.25×9.0 + 0.15×8.5 + 0.15×8.5 + 0.15×9.0 + 0.10×9.5 = 9.00` → **9.0**。

## 为什么不是 9.5

1. **R8-1 `.opus` 没接线**：`ogg_duration_ms` 明明支持 Opus（pre-skip/48 kHz），注册表却 `extractor=None` 且注释还写 "L0 (ffprobe)" —— 函数级测试绕过了注册表，所以扫 `.opus` 仍 NULL。
2. **R8-2 `--rehash --reextract` 组合静默失效**（`reextracted:0`，无警告）：`reextract` 只在 hit 快路径处理，而 hit 含 `not rehash`。
3. 文档没标 `--reextract` 的量级（真库 62,973 文件 57.8 s），运维上容易以为是即时操作。

## 为什么不是更低

- 上一轮 7 项全修且质量超预期：SVG 两处正则都处理、真 ffmpeg vorbis fixture 暴露并修掉了 `> 30` 的第二个 bug、opus pre-skip、尾页 end-match 防 `OggS` 误判、坏掉的 `max_block` 回退直接删掉并写理由；`render=True` 回到 4 个并把集合钉进测试。
- 新增 `scan --reextract` 是这次最实用的增量（加格式后旧资产回填），且做了真库验证（1,116 SVG 尺寸 / 12 MIDI 时长、提案中性、dhash 保留）。
- 无 P0/P1/P2；剩两个 P3 都是几行的「接线」问题。

## 拿到 9.5 需要做什么

1. **R8-1**：`formats.py:95` 改成 `Format(kind="audio", subtype="opus", extractor="ogg_pages")`，删掉 "L0 (ffprobe)" 注释；加一条「遍历注册表里所有 `extractor != None` 的 audio ext，各跑一个真 fixture 断言 `duration_ms` 非空」的断言（别只测函数）。
2. **R8-2**：`scan.py` 慢路径 `if is_new:` → `if is_new or reextract:`（1 行）或 `--rehash`+`--reextract` 组合时提示；`commands.md` scan 行补一句回填量级（分钟级）。
3. 收尾小项（可选）：`--reextract` 是否顺带重算 facets（目前只重算 extract，文档写明即可）；REVIEW 归档（82→~15 KB）仍待你定。
4. 导入侧（《附录 D》D-1/D-2/D-3）：`ae import --dry-run`（先出拟收/拟弃再落盘）、`--keep-tree`（`--recursive` 目前拍平目录）、`--work` 默认 role 由 `supplement` 改 `asset`；并在 `SKILL.md` 加 **Deposit triage** 一节（附录 D.2 的 prompt）。

---

# 附录 A：素材格式覆盖（SVG / three.js / WebGL / MIDI / Strudel）

测试方式：合成语料 —
`webgl/{logo.svg, shader.vert, plasma.frag, lens.wgsl, scene.ts(three.js), index.html, model.gltf, model.glb, model.obj, shader.spv}`、
`music/{waltz.mid(手写 SMF：track name + text + tempo + 音符), groove.strudel, pattern.mjs, song.tidal, cover.jpg, notebook.ipynb}`。
scan → 看 `kind/category/subtype/width/height/duration_ms/mime` + `texts` + 搜索命中。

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
> 实测对象：`/Users/dino/Downloads/公司概念anime`（701 个文件 / 1.4 GiB），两个独立库 `/tmp/aetest/depo2a.db`（A 无 prompt）、`depo2b2.db`（B 有 prompt）。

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

