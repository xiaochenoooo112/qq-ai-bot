#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
QQ Bot 统一控制台 —— 零第三方依赖，仅用 Python 标准库。

通过 Docker Engine API(Unix socket) 读取容器状态 / 日志 / 二维码，
直接读写项目配置与人格数据库，把原本分散在 NapCat WebUI、AstrBot WebUI、
命令行里的操作集中到一个手机友好的页面。

路由:
  GET  /                     控制台页面
  GET  /api/state            总览状态
  GET  /api/qr               实时 QQ 登录二维码(png)
  GET  /api/logs             容器日志
  GET  /api/persona          人格设定文本
  GET  /api/links            外部管理页链接
  POST /api/action           快捷操作(重启 / 应用人格 / 刷新二维码)
  POST /api/config           修改运行规则
  POST /api/persona          保存并应用人格设定
  POST /api/apikey           更换 API Key
  POST /api/chat             走 AstrBot WebUI 发起一次对话
"""
import io
import json
import os
import socket
import sqlite3
import struct
import tarfile
import time
import http.client
import urllib.request
import urllib.error
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

PROJECT = Path("/project")
CONSOLE = Path("/app")
DOCKER_SOCK = "/var/run/docker.sock"
PORT = 8080
ASTRBOT_BASE = "http://astrbot:6185"      # compose 服务名
ASTRBOT_C = "qq-astrbot"
NAPCAT_C = "qq-napcat"
PERSONA_ID = "custom"

CFG = PROJECT / "astrbot/data/cmd_config.json"
DB = PROJECT / "astrbot/data/data_v4.db"
PERSONA = PROJECT / "persona.txt"
EXAMPLES = PROJECT / "persona_examples.json"
ONEBOT = PROJECT / "napcat/config/onebot11_2457626906.json"
LINKS = CONSOLE / "links.json"
CRED = CONSOLE / "credentials.json"

_balance_cache = {"at": 0, "value": "未查询"}


# ---------------------------------------------------------------- Docker API
class UnixConn(http.client.HTTPConnection):
    def __init__(self, path, timeout=30):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def docker(method, path, body=None, timeout=60):
    c = UnixConn(DOCKER_SOCK, timeout)
    payload = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if payload else {}
    try:
        c.request(method, path, body=payload, headers=headers)
        r = c.getresponse()
        data, status = r.read(), r.status
    finally:
        c.close()
    return status, data


def demux(data: bytes) -> bytes:
    """去掉 Docker logs 的 8 字节多路复用帧头。"""
    out = bytearray()
    i = 0
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i + 4:i + 8])[0]
        if length > len(data) - i - 8:
            break
        out += data[i + 8:i + 8 + length]
        i += 8 + length
    if i < len(data):
        out += data[i:]
    return bytes(out)


def docker_logs(name, tail=80):
    st, data = docker(
        "GET", f"/containers/{name}/logs?stdout=1&stderr=1&tail={tail}&timestamps=0"
    )
    if st != 200:
        return f"(读取日志失败 HTTP {st})"
    if len(data) >= 8 and data[0] in (0, 1, 2):
        data = demux(data)
    return data.decode("utf-8", "replace")


def container_states():
    st, data = docker("GET", "/containers/json?all=1")
    if st != 200:
        return {}
    out = {}
    for c in json.loads(data):
        for n in c.get("Names", []):
            out[n.lstrip("/")] = {
                "state": c.get("State"),
                "status": c.get("Status"),
                "image": c.get("Image"),
            }
    return out


def restart(name):
    st, _ = docker("POST", f"/containers/{name}/restart", timeout=90)
    return st in (204, 200)


def qrcode_bytes():
    st, data = docker(
        "GET", f"/containers/{NAPCAT_C}/archive?path=/app/napcat/cache/qrcode.png"
    )
    if st != 200:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            for m in tf.getmembers():
                if m.isfile():
                    f = tf.extractfile(m)
                    return f.read() if f else None
    except Exception:
        return None


# ---------------------------------------------------------------- 配置读写
def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def write_json(path, obj):
    """原子写入，并把属主还原成项目目录属主（避免宿主机普通用户不可写）。"""
    st = path.parent.stat()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)
    os.chown(path, st.st_uid, st.st_gid)


def write_text(path, text):
    st = path.parent.stat()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)
    os.chown(path, st.st_uid, st.st_gid)


def apply_persona():
    """把 persona.txt / persona_examples.json 写进 AstrBot 的 personas 表。"""
    if not PERSONA.exists():
        return False, "尚未创建 persona.txt，角色设定请自行编写"
    prompt = PERSONA.read_text(encoding="utf-8").strip()
    if not prompt:
        return False, "persona.txt 为空"
    examples = read_json(EXAMPLES, [])
    if len(examples) % 2 != 0:
        return False, "示范对话条数必须为偶数"
    begin = json.dumps(examples, ensure_ascii=False)
    try:
        con = sqlite3.connect(DB, timeout=20)
        cols = [r[1] for r in con.execute("pragma table_info(personas)")]
        if not cols:
            con.close()
            return False, "personas 表尚未初始化，请先启动 AstrBot"
        row = con.execute(
            "select system_prompt, begin_dialogs from personas where persona_id = ?",
            (PERSONA_ID,),
        ).fetchone()
        changed = not (row and row[0] == prompt and (row[1] or "[]") == begin)
        now = datetime.now().isoformat(sep=" ", timespec="microseconds")
        if row:
            con.execute(
                "update personas set system_prompt=?, begin_dialogs=?, updated_at=? "
                "where persona_id=?", (prompt, begin, now, PERSONA_ID),
            )
        else:
            values = {
                "persona_id": PERSONA_ID, "system_prompt": prompt,
                "begin_dialogs": begin, "created_at": now, "updated_at": now,
            }
            for k, v in (("tools", "null"), ("skills", "null"), ("sort_order", 0)):
                if k in cols:
                    values[k] = v
            con.execute(
                f"insert into personas ({', '.join(values)}) "
                f"values ({', '.join('?' for _ in values)})",
                list(values.values()),
            )
        con.commit()
        con.close()
        return True, f"设定 {len(prompt)} 字符 / 示范 {len(examples) // 2} 组" + (
            "（有变更）" if changed else "（无变更）"
        )
    except Exception as e:
        return False, f"数据库写入失败: {e}"


# ---------------------------------------------------------------- 状态汇总
def qq_state():
    log = docker_logs(NAPCAT_C, 60)
    recent = "\n".join(log.splitlines()[-25:])
    if "二维码已保存" in recent or "请扫描下面的二维码" in recent:
        return "等待扫码"
    if "登录成功" in log or "接收 <-" in log or "自动快速登录成功" in log:
        return "在线"
    return "未知"


def adapter_state():
    return "已连接" if "适配器已连接" in docker_logs(ASTRBOT_C, 60) else "未连接"


def balance():
    if time.time() - _balance_cache["at"] < 60:
        return _balance_cache["value"]
    cfg = read_json(CFG, {})
    try:
        key = cfg["provider"][0]["key"][0]
        req = urllib.request.Request(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": "Bearer " + key},
        )
        d = json.load(urllib.request.urlopen(req, timeout=10))
        infos = d.get("balance_infos") or []
        val = f"¥{infos[0].get('total_balance', '?')}" if infos else "查询失败"
    except Exception:
        val = "不可用"
    _balance_cache.update(at=time.time(), value=val)
    return val


def build_state():
    cfg = read_json(CFG, {})
    ps = cfg.get("platform_settings", {})
    ar = cfg.get("agent_runner", {}).get("config", {})
    models = [p.get("id") for p in cfg.get("provider", []) if p.get("id")]
    onebot = read_json(ONEBOT, {})
    ws = ""
    try:
        ws = onebot["network"]["websocketClients"][0]["url"]
    except Exception:
        pass
    links = read_json(LINKS, {})
    return {
        "time": datetime.now().strftime("%H:%M:%S"),
        "containers": container_states(),
        "qq": qq_state(),
        "adapter": adapter_state(),
        "balance": balance(),
        "persona": ar.get("persona", {}).get("persona_id", "?"),
        "model": ar.get("model", {}).get("provider_id", "?"),
        "models": models,
        "max_turns": ar.get("compression", {}).get("max_turns", 0),
        "wake_prefix": cfg.get("wake_prefix", []),
        "ignore_at_all": ps.get("ignore_at_all"),
        "friend_needs_prefix": ps.get("friend_message_needs_wake_prefix"),
        "white_list": ps.get("enable_id_white_list"),
        "ws": ws,
        "links": links,
    }


# ---------------------------------------------------------------- 对话测试
def chat(message):
    cred = read_json(CRED, {})
    if not cred.get("password"):
        return "（未配置 WebUI 凭据，无法发起对话）"

    def post(path, payload, token=None):
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        req = urllib.request.Request(
            ASTRBOT_BASE + path, data=json.dumps(payload).encode(), headers=h
        )
        return json.load(urllib.request.urlopen(req, timeout=20))

    try:
        login = post("/api/auth/login",
                     {"username": cred.get("username", "astrbot"),
                      "password": cred["password"]})
        token = login["data"]["token"]
        req = urllib.request.Request(
            ASTRBOT_BASE + "/api/chat/new_session",
            headers={"Authorization": "Bearer " + token},
        )
        sid = json.load(urllib.request.urlopen(req, timeout=20))["data"]["session_id"]
        req = urllib.request.Request(
            ASTRBOT_BASE + "/api/chat/send",
            data=json.dumps({"message": message, "session_id": sid}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token},
        )
        buf = []
        with urllib.request.urlopen(req, timeout=75) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data: "):
                    continue
                try:
                    ev = json.loads(line[6:])
                except Exception:
                    continue
                if ev.get("type") == "plain":
                    buf.append(ev.get("data", ""))
                if ev.get("type") in ("run_finished", "complete", "done"):
                    break
        return "".join(buf).strip() or "（无回复内容）"
    except Exception as e:
        return f"调用失败: {type(e).__name__} {str(e)[:120]}"


# ---------------------------------------------------------------- HTTP
HTML = (CONSOLE / "index.html").read_text(encoding="utf-8")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                self._send(200, HTML, "text/html; charset=utf-8")
            elif u.path == "/api/state":
                self._json(build_state())
            elif u.path == "/api/qr":
                png = qrcode_bytes()
                if png:
                    self._send(200, png, "image/png")
                else:
                    self._send(404, b"", "image/png")
            elif u.path == "/api/logs":
                name = q.get("name", [ASTRBOT_C])[0]
                if name not in (ASTRBOT_C, NAPCAT_C, "qq-console"):
                    name = ASTRBOT_C
                lines = min(max(int(q.get("lines", ["80"])[0]), 10), 400)
                self._json({"name": name, "text": docker_logs(name, lines)})
            elif u.path == "/api/persona":
                self._json({"text": PERSONA.read_text(encoding="utf-8") if PERSONA.exists() else ""})
            elif u.path == "/api/links":
                self._json(read_json(LINKS, {}))
            elif u.path == "/api/cred":
                c = read_json(CRED, {})
                self._json({"username": c.get("username", "astrbot"),
                            "password": c.get("password", "")})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            body = {}
        try:
            if u.path == "/api/action":
                a = body.get("action")
                if a == "restart_astrbot":
                    ok = restart(ASTRBOT_C)
                    self._json({"ok": ok, "msg": "AstrBot 已重启" if ok else "重启失败"})
                elif a == "restart_napcat":
                    ok = restart(NAPCAT_C)
                    self._json({"ok": ok, "msg": "NapCat 已重启（QQ 可能需要重新扫码）" if ok else "重启失败"})
                elif a == "apply_persona":
                    ok, msg = apply_persona()
                    if ok:
                        restart(ASTRBOT_C)
                    self._json({"ok": ok, "msg": msg})
                elif a == "refresh_qr":
                    ok = restart(NAPCAT_C)
                    self._json({"ok": ok, "msg": "NapCat 已重启，二维码即将刷新" if ok else "重启失败"})
                else:
                    self._json({"ok": False, "msg": "未知操作"}, 400)

            elif u.path == "/api/config":
                cfg = read_json(CFG)
                if cfg is None:
                    self._json({"ok": False, "msg": "读取配置失败"}, 500)
                    return
                ar = cfg["agent_runner"]["config"]
                ps = cfg["platform_settings"]
                if "model" in body:
                    ar["model"]["provider_id"] = body["model"]
                if "max_turns" in body:
                    ar["compression"]["max_turns"] = int(body["max_turns"])
                if "group_only_at" in body:
                    cfg["wake_prefix"] = [] if body["group_only_at"] else ["/"]
                    cfg["provider_settings"]["wake_prefix"] = ""
                if "ignore_at_all" in body:
                    ps["ignore_at_all"] = bool(body["ignore_at_all"])
                if "friend_all" in body:
                    ps["friend_message_needs_wake_prefix"] = not bool(body["friend_all"])
                if "white_list" in body:
                    ps["enable_id_white_list"] = bool(body["white_list"])
                write_json(CFG, cfg)
                ok = restart(ASTRBOT_C)
                self._json({"ok": True, "msg": "配置已保存并重启 AstrBot" if ok else "已保存，但重启失败"})

            elif u.path == "/api/persona":
                text = body.get("text", "")
                if not text.strip():
                    self._json({"ok": False, "msg": "设定不能为空"}, 400)
                    return
                write_text(PERSONA, text)
                ok, msg = apply_persona()
                if ok:
                    restart(ASTRBOT_C)
                self._json({"ok": ok, "msg": msg})

            elif u.path == "/api/apikey":
                key = (body.get("key") or "").strip()
                if not key.startswith("sk-"):
                    self._json({"ok": False, "msg": "Key 格式看起来不对（应以 sk- 开头）"}, 400)
                    return
                cfg = read_json(CFG)
                cfg["provider"][0]["key"] = [key]
                write_json(CFG, cfg)
                _balance_cache.update(at=0, value="未查询")
                ok = restart(ASTRBOT_C)
                self._json({"ok": True, "msg": "API Key 已更新，余额缓存已清空"})

            elif u.path == "/api/chat":
                msg = (body.get("message") or "").strip()
                if not msg:
                    self._json({"ok": False, "reply": "请输入内容"}, 400)
                    return
                self._json({"ok": True, "reply": chat(msg)})

            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)


if __name__ == "__main__":
    print(f"[console] 启动于 0.0.0.0:{PORT}，项目目录 {PROJECT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
