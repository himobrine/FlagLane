---
description: 收尾归档：把本次踩坑压缩进 solves/INDEX.md 坑库（只归档坑，不归档题目信息）
---

用户指令 `/wrap`。参数 **$ARGUMENTS** = 题目目录名（可空，空则取 `solves/` 下最近修改的非 `_TEMPLATE` 目录）。

目标：把这一题踩过的坑压成**一行一条**进 `solves/INDEX.md` 的坑库，原文 gzip 归档到
`solves/_archive/`。**不要**归档题目材料、flag、writeup 正文——索引里只留坑。

步骤：

1. 确定题目目录与锚点前缀：`solves/<题目名>#<小节>`。
2. 只读两个文件，**不要读 `artifacts/`**：
   - `solves/<题目名>/journal.md`：取四字段块，`结果` 含失败/崩溃/放弃/绕路的块
   - `solves/<题目名>/submission.md`：`## ...死胡同` 或 `## 死胡同` 下的条目
3. 提炼 3–8 条，每条压成三格：

   ```text
   坑 | 触发条件 | 正确做法
   ```

   要求：单格 ≤ 60 字、不含 `|`（用 `／` 代替）、写「下次怎么避免」而不是复述过程。
4. 逐条写入（脚本是唯一写者，自带去重/上限 60/gzip 归档）：

   ```bash
   python3 scripts/index_pitfalls.py --add "<坑>|<触发>|<做法>" --src "solves/<题目名>#<小节>"
   ```

   重复条目会打印 `[=] skip dup: ...`，这是正常结果，不要为了“写进去”而改写措辞。
   每行只能三段；出处放 `--src`，正文里的 `|` 写成 `／`（四段会直接报错）。
5. 全部 `skip` 时只回报「无新增坑」；有任何 `added` 时回报脚本那一行摘要：
   `added=N skipped=M index=K/60 archive=solves/_archive/pitfalls-YYYYMM.jsonl.gz`。
   每次 `added>0` 都会追加写归档；重复执行只有 `skip`，不会再写。
6. 禁止把 flag、题目地址、附件名、解题步骤写进 `solves/INDEX.md`。

幂等：同一题重复执行不会产生重复行；`--add` 支持一次一条，批量可用 `--add-file`。
维护：`--normalize-src` 统一出处列，`--backfill` 把索引里未归档的行补进 gzip，
`--search "关键词"` 从当前索引 + 归档召回旧坑（被上限挤出的也能查到）。
自检：`python3 scripts/index_pitfalls.py --selftest`。