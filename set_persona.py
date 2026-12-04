#!/usr/bin/env python3
"""把 persona.txt + persona_examples.json 写入 AstrBot 数据库的人格表（幂等）。

AstrBot v4 的人格存在 data_v4.db 的 personas 表里，不在 cmd_config.json 中，
因此换机器 / 重新解压后需要重新应用一次。本脚本由 start.sh 自动调用。

- system_prompt  <- persona.txt（角色设定）
- begin_dialogs  <- persona_examples.json（示范对话，AstrBot 会作为真实
                    user/assistant 消息历史注入，比写在设定里干净得多）

返回值: 0 = 已是最新无需改动, 1 = 已写入(需重启 AstrBot), 2 = 失败
"""
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB = HERE / "astrbot" / "data" / "data_v4.db"
PERSONA_FILE = HERE / "persona.txt"
EXAMPLES_FILE = HERE / "persona_examples.json"
PERSONA_ID = "custom"


def wait_for_db(timeout: int = 90):
    """等待 AstrBot 首次启动把库和 personas 表建好。"""
    deadline = time.time() + timeout
    while True:
        if DB.exists():
            try:
                con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
                cols = [r[1] for r in con.execute("pragma table_info(personas)")]
                con.close()
                if cols:
                    return cols
            except sqlite3.Error:
                pass
        if time.time() > deadline:
            return None
        time.sleep(2)


def main() -> int:
    if not PERSONA_FILE.exists():
        print("未找到 persona.txt，已跳过（角色设定由使用者自行创建）。")
        return 0
    prompt = PERSONA_FILE.read_text(encoding="utf-8").strip()
    if not prompt:
        print("persona.txt 为空，已跳过；写入你自己的设定后再运行本脚本。")
        return 0

    # 示范对话必须是偶数条（user / assistant 交替）
    examples = json.loads(EXAMPLES_FILE.read_text(encoding="utf-8")) if EXAMPLES_FILE.exists() else []
    if len(examples) % 2 != 0:
        print("persona_examples.json 条数必须为偶数（user/assistant 成对）", file=sys.stderr)
        return 2
    begin_dialogs = json.dumps(examples, ensure_ascii=False)

    cols = wait_for_db()
    if cols is None:
        print("等待 AstrBot 初始化数据库超时，请先运行 ./start.sh。", file=sys.stderr)
        return 2

    con = sqlite3.connect(DB, timeout=20)
    try:
        row = con.execute(
            "select system_prompt, begin_dialogs from personas where persona_id = ?",
            (PERSONA_ID,),
        ).fetchone()
        if row and row[0] == prompt and (row[1] or "[]") == begin_dialogs:
            print(f"人格 {PERSONA_ID} 已是最新，无需改动。")
            return 0

        now = datetime.now().isoformat(sep=" ", timespec="microseconds")
        if row:
            con.execute(
                "update personas set system_prompt = ?, begin_dialogs = ?, updated_at = ? "
                "where persona_id = ?",
                (prompt, begin_dialogs, now, PERSONA_ID),
            )
        else:
            values = {
                "persona_id": PERSONA_ID,
                "system_prompt": prompt,
                "begin_dialogs": begin_dialogs,
                "created_at": now,
                "updated_at": now,
            }
            if "tools" in cols:
                values["tools"] = "null"
            if "skills" in cols:
                values["skills"] = "null"
            if "sort_order" in cols:
                values["sort_order"] = 0
            names = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            con.execute(
                f"insert into personas ({names}) values ({marks})",
                list(values.values()),
            )
        con.commit()
        print(f"已写入人格 {PERSONA_ID}（设定 {len(prompt)} 字符 / 示范 {len(examples)//2} 组）")
        return 1
    except sqlite3.Error as e:
        print(f"数据库写入失败: {e}", file=sys.stderr)
        return 2
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
