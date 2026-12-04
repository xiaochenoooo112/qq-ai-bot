#!/usr/bin/env bash
# 一键启动 / 沙箱休眠恢复后重新拉起
set -e
cd "$(dirname "$0")"

echo "[1/4] 启动容器..."
docker compose up -d

echo "[2/4] 等待服务就绪..."
sleep 10
docker compose ps

echo
echo "[3/4] 应用 AI 人格设定（若已自行编写 persona.txt）..."
./set_persona.sh || echo "  (人格应用失败，可稍后单独运行 ./set_persona.sh)"

echo
echo "[4/4] 管理入口"
echo "--- 统一控制台: http://127.0.0.1:8080 (状态/扫码/规则/人格/日志/集成入口) ---"
echo "--- NapCat WebUI: http://127.0.0.1:6099/webui ---"
docker logs qq-napcat 2>&1 | grep -iE 'token|密钥|webui|qrcode|http' | tail -15 || true
echo
echo "--- AstrBot WebUI: http://127.0.0.1:6185 (账号 astrbot) ---"
docker logs qq-astrbot 2>&1 | grep -iE 'password|密码|6185|initial' | tail -15 || true

echo
echo "健康检查:"
for p in 6099 6185 8080; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${p}/" || echo "000")
  echo "  端口 ${p}: HTTP ${code}"
done

echo
echo "若日志里没打印初始密码, 用这两条命令翻完整日志:"
echo "  docker logs qq-astrbot 2>&1 | tail -60"
echo "  docker logs qq-napcat  2>&1 | tail -60"
