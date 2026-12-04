#!/usr/bin/env bash
# 应用 AI 人格设定：修改 persona.txt 后重跑本脚本即可换名字/改人设
# 用法: ./set_persona.sh
set -e
cd "$(dirname "$0")"

# 容器默认以 root 运行，写出的 data_v4.db 可能属于 root，
# 导致宿主机普通用户（无 root 权限）无法写库。检测到不可写时免密修正属主；
# 没有 sudo 的环境会静默跳过，由 Python 报出明确错误。
if [ -d astrbot/data ]; then
  if [ ! -w astrbot/data ] || { [ -f astrbot/data/data_v4.db ] && [ ! -w astrbot/data/data_v4.db ]; }; then
    echo "检测到数据目录/数据库属主非当前用户，尝试修正 ..."
    sudo -n chown -R "$(id -u):$(id -g)" astrbot/data 2>/dev/null || true
  fi
fi

set +e
python3 set_persona.py
rc=$?
set -e

if [ "$rc" -eq 2 ]; then
  echo "人格应用失败，请检查上面的提示。" >&2
  exit 2
fi

if [ "$rc" -eq 1 ]; then
  echo "重启 AstrBot 使人格生效 ..."
  docker restart qq-astrbot >/dev/null
  sleep 12
  docker logs qq-astrbot 2>&1 | grep -iE 'Loaded .* personas|default chat model provider|error|traceback' | tail -6 || true
fi

echo "当前生效的人格设定："
python3 - <<'PY'
import sqlite3
from pathlib import Path
p = Path("astrbot/data/data_v4.db")
con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
r = con.execute("select system_prompt from personas where persona_id='custom'").fetchone()
con.close()
lines = [l.strip() for l in r[0].splitlines()
         if l.strip() and not l.strip().startswith(("#", ">"))]
print("  " + (lines[0] if r and lines else "未设置（请自行创建 persona.txt）"))
PY
echo "完成。在群里 @机器人 问「你叫什么名字」即可验证。"
