#!/usr/bin/env bash
# QQ 登录二维码有时效(约 2 分钟), 过期后执行本脚本重新取一张
set -e
cd "$(dirname "$0")"
echo "重启 NapCat 以生成新二维码..."
docker restart qq-napcat >/dev/null
sleep 15
docker cp qq-napcat:/app/napcat/cache/qrcode.png ./qrcode.png
echo "新二维码: $(pwd)/qrcode.png"
echo
echo "WebUI 地址与 Token:"
docker logs qq-napcat 2>&1 | grep -iE 'WebUi Token|User Panel Url|二维码解码' | tail -5 || true
echo
echo "若二维码图片扫不出, 把上面的『二维码解码URL』贴到任意二维码生成网站再扫。"
