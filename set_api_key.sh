#!/usr/bin/env bash
# 安全更换 DeepSeek API Key：交互式输入、不回显、不落到聊天记录/命令行历史
# 用法: ./set_api_key.sh
set -e
cd "$(dirname "$0")"

read -rsp "粘贴新的 DeepSeek API Key（输入不显示）: " NEW_KEY
echo
if [ -z "$NEW_KEY" ]; then
  echo "未输入，已取消。"
  exit 1
fi

python3 - "$NEW_KEY" <<'PY'
import json, sys, os
new_key = sys.argv[1]
p = "astrbot/data/cmd_config.json"
with open(p, encoding="utf-8") as f:
    d = json.load(f)
for src in d.get("provider_sources", []):
    if src.get("provider") == "deepseek":
        src["key"] = [new_key]
for prov in d.get("provider", []):
    if prov.get("provider") == "deepseek":
        prov["key"] = [new_key]
with open(p, "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False, indent=2)
os.chmod(p, 0o600)
print("已更新 Key，正在重启 AstrBot ...")
PY

docker restart qq-astrbot >/dev/null
sleep 12
docker logs qq-astrbot 2>&1 | grep -iE 'Loading model|default chat model provider' | tail -3
echo "完成。配置文件权限 600，Key 不会出现在日志里。"
