#!/usr/bin/env python3
"""丰巢 → Bark 云端轮询（无第三方依赖，供 GitHub Actions 定时调用）。

为什么需要它：iOS 不允许 App 后台常驻轮询，所以「没打开 App 也能收到提醒」
只能把轮询搬到云端。每分钟都不跑，间隔由 workflow 的 cron 决定。

环境变量：
  FCBOX_AUTH        必填，登录响应头里的 Authorization
  FCBOX_UID         必填，登录响应体里的 userId（同时作为 FC_USER_FLAG）
  FCBOX_FC_USER_AUTH 选填
  BARK_KEY          必填，Bark 推送 key
  BARK_SERVER       选填，默认 https://api.day.app，自建服务器填自己的
  STATE_PATH        选填，默认 state/state.json（由 Actions cache 持久化）

用法：
  python poller.py              # 正常轮询
  python poller.py --test-push   # 只发一条测试推送
  python poller.py --self-test   # 纯本地逻辑自检，不联网
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://consumer.fcbox.com"
LIST_URL = f"{BASE_URL}/post/express/toPickList"
LIST_BODY = "pageNo=1&pageSize=50&channelCode=ANDROID_FC_APP"
USER_AGENT = (
    "channel=xiaomi,ip=192.168.100.179,os=17,deviceType=25098PN5AC,"
    "platform=Android,resolution=1220*2441,versionCode=6011000"
)
TIMEOUT = 25
ALERT_INTERVAL = 12 * 3600  # 登录失效提醒，12 小时内最多一次


# ---------------------------------------------------------------- 丰巢

def list_headers(auth: str, uid: str, fc_user_auth: str = "") -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded",
        "FC_USER_AUTH": fc_user_auth or "",
        "Authorization": auth,
        "FC_USER_FLAG": uid,
    }


def fetch_items(auth: str, uid: str, fc_user_auth: str = "") -> list[dict]:
    req = urllib.request.Request(
        LIST_URL,
        data=LIST_BODY.encode("utf-8"),
        headers=list_headers(auth, uid, fc_user_auth),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read().decode("utf-8", "replace")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"响应不是 JSON：{raw[:120]}") from e

    if not payload.get("success") and str(payload.get("code")) not in ("030100000",):
        raise AuthError(payload.get("msg") or f"接口返回失败（code={payload.get('code')}）")

    inner = payload.get("data") or {}
    items = inner.get("data") or []
    return [i for i in items if isinstance(i, dict)]


class AuthError(RuntimeError):
    """登录态失效 / 被风控，需要重新登录换 token。"""


def parcel_id(item: dict) -> str:
    """与 App 内 Parcel.id 保持同一规则，方便两边对得上。"""
    express_id = str(item.get("expressId") or "").strip()
    if express_id:
        return express_id
    return f"{item.get('code') or ''}-{item.get('boxId') or ''}"


# ---------------------------------------------------------------- Bark

def bark_push(server: str, key: str, title: str, body: str,
              group: str = "丰巢取件", level: str = "timeSensitive") -> tuple[bool, str]:
    server = (server or "https://api.day.app").rstrip("/")
    url = f"{server}/{urllib.parse.quote(key, safe='')}"
    payload = json.dumps(
        {"title": title, "body": body, "group": group, "level": level},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
        reply = json.loads(raw) if raw.strip().startswith("{") else {}
        code = reply.get("code", 200)
        return code == 200, str(reply.get("message") or "ok")
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)


# ---------------------------------------------------------------- 文案

def short_time(s: str) -> str:
    s = (s or "").strip()
    if len(s) < 16:
        return s
    return f"{s[5:10]} {s[11:16]}"


def compose(items: list[dict]) -> tuple[str, str]:
    if len(items) == 1:
        p = items[0]
        lines: list[str] = []
        code = str(p.get("code") or "").strip()
        if code:
            lines.append(f"取件码 {code}")
        meta = [x for x in (p.get("companyName"), p.get("address")) if x]
        if meta:
            lines.append(" · ".join(str(x) for x in meta))
        rt = short_time(str(p.get("retentionTm") or ""))
        if rt:
            lines.append(f"免费期至 {rt}")
        return "📦 新包裹到柜", "\n".join(lines) or "有 1 件新包裹已到柜"

    lines = []
    for p in items[:5]:
        name = p.get("companyName") or "包裹"
        code = str(p.get("code") or "").strip()
        lines.append(f"{code} · {name}" if code else str(name))
    body = "\n".join(lines)
    if len(items) > 5:
        body += f"\n…另有 {len(items) - 5} 件"
    return f"📦 {len(items)} 件新包裹到柜", body


# ---------------------------------------------------------------- 状态

def load_state(path: str) -> dict:
    default = {"seeded": False, "known": [], "alert_at": 0, "last_ok": 0}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            default.update(data)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return default


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 主流程

def run() -> int:
    auth = os.environ.get("FCBOX_AUTH", "").strip()
    uid = os.environ.get("FCBOX_UID", "").strip()
    fcua = os.environ.get("FCBOX_FC_USER_AUTH", "").strip()
    bark_key = os.environ.get("BARK_KEY", "").strip()
    bark_server = os.environ.get("BARK_SERVER", "").strip() or "https://api.day.app"
    state_path = os.environ.get("STATE_PATH", "").strip() or "state/state.json"

    if not auth or not uid:
        print("缺少 FCBOX_AUTH / FCBOX_UID，无法查询", file=sys.stderr)
        return 2

    state = load_state(state_path)

    try:
        items = fetch_items(auth, uid, fcua)
    except AuthError as e:
        print(f"登录态失效：{e}", file=sys.stderr)
        now = int(time.time())
        if bark_key and now - int(state.get("alert_at") or 0) > ALERT_INTERVAL:
            ok, msg = bark_push(
                bark_server, bark_key,
                "⚠️ 丰巢登录已失效",
                "云端轮询拿不到包裹了，需要在 App 里重新登录，再更新 FCBOX_AUTH。",
                level="timeSensitive",
            )
            print(f"失效提醒推送：{'成功' if ok else '失败'} {msg}")
            if ok:
                state["alert_at"] = now
        save_state(state_path, state)
        return 0  # 不让 workflow 变红，避免误报
    except Exception as e:  # noqa: BLE001
        print(f"查询失败（网络/接口）：{e}", file=sys.stderr)
        return 0

    state["last_ok"] = int(time.time())
    ids = [parcel_id(i) for i in items]
    current = set(ids)

    # 首次运行只播种：绝不把已在柜里的历史包裹全推一遍
    if not state.get("seeded"):
        state["seeded"] = True
        state["known"] = sorted(current)
        save_state(state_path, state)
        print(f"已初始化基线：当前在柜 {len(current)} 件，本次不推送")
        return 0

    known = set(state.get("known") or [])
    newcomers = [i for i in items if parcel_id(i) not in known]

    # 只保留仍在柜中的 id：取走后同一单号再投递还能再提醒
    state["known"] = sorted(current)
    save_state(state_path, state)

    if not newcomers:
        print(f"无新包裹（在柜 {len(current)} 件）")
        return 0

    title, body = compose(newcomers)
    print(f"发现 {len(newcomers)} 件新包裹：{', '.join(parcel_id(i) for i in newcomers)}")

    if not bark_key:
        print("没有配置 BARK_KEY，跳过推送", file=sys.stderr)
        return 0

    ok, msg = bark_push(bark_server, bark_key, title, body)
    print(f"Bark 推送：{'成功' if ok else '失败'} {msg}")
    return 0


# ---------------------------------------------------------------- 自检

def self_test() -> bool:
    ok = True

    def eq(label, got, want):
        nonlocal ok
        if got != want:
            print(f"[FAIL] {label}\n  got : {got!r}\n  want: {want!r}")
            ok = False
        else:
            print(f"[PASS] {label}")

    eq("list url", LIST_URL, "https://consumer.fcbox.com/post/express/toPickList")
    eq("list body", LIST_BODY, "pageNo=1&pageSize=50&channelCode=ANDROID_FC_APP")

    h = list_headers("AUTH", "UID", "FCUA")
    eq("header auth", h["Authorization"], "AUTH")
    eq("header flag", h["FC_USER_FLAG"], "UID")
    eq("header fcua", h["FC_USER_AUTH"], "FCUA")

    eq("id uses expressId", parcel_id({"expressId": "SF123", "code": "1-2-3"}), "SF123")
    eq("id falls back", parcel_id({"code": "1-2-3", "boxId": "B9"}), "1-2-3-B9")

    eq("short_time", short_time("2026-12-13 18:00:00"), "12-13 18:00")
    eq("short_time passthrough", short_time("bad"), "bad")

    t, b = compose([{"code": "100234", "companyName": "顺丰",
                     "address": "江畔花园", "retentionTm": "2026-12-13 18:00:00"}])
    eq("single title", t, "📦 新包裹到柜")
    eq("single body", b, "取件码 100234\n顺丰 · 江畔花园\n免费期至 12-13 18:00")

    t2, b2 = compose([{"code": f"9{i}", "companyName": "中通"} for i in range(7)])
    eq("multi title", t2, "📦 7 件新包裹到柜")
    eq("multi truncates", b2.endswith("…另有 2 件"), True)
    eq("multi line", b2.split("\n")[0], "90 · 中通")

    # diff 逻辑：新增才提醒
    known = {"A", "B"}
    items = [{"expressId": "A"}, {"expressId": "B"}, {"expressId": "C"}]
    new = [i for i in items if parcel_id(i) not in known]
    eq("diff finds only new", [parcel_id(i) for i in new], ["C"])

    print("\nSELF-TEST:", "PASS" if ok else "FAIL")
    return ok


def main() -> int:
    if "--self-test" in sys.argv:
        return 0 if self_test() else 1

    if "--test-push" in sys.argv:
        key = os.environ.get("BARK_KEY", "").strip()
        server = os.environ.get("BARK_SERVER", "").strip() or "https://api.day.app"
        if not key:
            print("缺少 BARK_KEY", file=sys.stderr)
            return 2
        ok, msg = bark_push(server, key, "📦 丰巢清爽版",
                            "云端轮询已连通，有新包裹到柜会推给你。", level="active")
        print(f"测试推送：{'成功' if ok else '失败'} {msg}")
        return 0 if ok else 1

    return run()


if __name__ == "__main__":
    raise SystemExit(main())
