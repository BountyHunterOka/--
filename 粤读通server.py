# app.py
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import threading, time, json, hashlib, requests, re
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qsl
import logging
logger = logging.getLogger(__name__)

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# === 你的原始常量/配置（尽量保留） ===
base_id = 1449
base_date = datetime(2025,11,12).date()
today = datetime.today().date()
dif = str(today - base_date)
dif_in_num = int(re.search(r"\d*", dif)[0])
base_id_evening = base_id + dif_in_num*3
base_id_morning = base_id_evening - 2
base_id_afternoon = base_id_evening - 1

seat_numbers = [25,26,28,31,32,33]
header_appid = "wx95bfc214f17f55ce"
secret = "C98949F1DDAAA46BE7771284F29EE485"
BASE_HEADERS = {
    'OpenId': 'oTgbY5RAqvufTWFgUXD1T75783mQ',
    'appid': header_appid,
    'timestamp':'' ,
    'sign': '',
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36',
    'Content-Type': 'application/json;charset=UTF-8',
    'Accept': '*/*',
    'xweb_xhr': '1',
    'Sec-Fetch-Site': 'cross-site',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Dest': 'empty',
    'Referer': f'https://servicewechat.com/{header_appid}/296/page-frame.html',
    'Pragma': 'no-cache',
    'Cache-Control': 'no-cache',
}

# === session 时间映射（默认）===
# 可按需修改为别的时间
SESSION_TIMES = {
    "morning": {"hour": 9, "minute": 0},
    "afternoon": {"hour": 15, "minute": 0},
    "evening": {"hour": 21, "minute": 0},
}

# === 状态存储与锁 ===
# scheduled_jobs: key=session -> dict { "timer": Timer, "status": "scheduled/running/done/cancelled", "start_at": datetime or None }
scheduled_jobs = {}
jobs_lock = threading.Lock()

# 一个 session -> 对应的 today_id 映射（保留你原来的计算）
SESSION_ID_MAP = {
    "morning": base_id_morning,
    "afternoon": base_id_afternoon,
    "evening": base_id_evening,
}

# === 工具函数（沿用你原实现） ===
def md5_upper(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest().upper()

def generate_sign(url: str, body: dict, header_appid: str, timestamp: str, secret: str, debug=False):
    parsed = urlparse(url)
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))

    body_params = {}
    if isinstance(body, str):
        body_params = {"customKey": json.loads(body)}
    elif isinstance(body, list):
        body_params = {"customArray": json.dumps(body)}
    elif isinstance(body, dict):
        body_params = body

    entries = {**query_params, **body_params, "appId": header_appid, "timestamp": timestamp}

    kv_list = []
    for k, v in entries.items():
        if v is None or v == "":
            continue
        if isinstance(v, (dict, list)):
            v = json.dumps(v, separators=(",", ":"))
        kv_list.append(f"{k}={v}")

    kv_list_sorted = sorted(kv_list)
    joined = "&".join(kv_list_sorted)
    str_to_hash = joined + secret
    sign = md5_upper(str_to_hash)

    return sign, str_to_hash

def generate_sign_from_url(url: str, header_appid: str, timestamp: str, secret: str, debug=False):
    parsed = urlparse(url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    entries = list(params.items()) + [("appId", header_appid), ("timestamp", timestamp)]

    kv_list = []
    for k, v in entries:
        if v == "" or v is None:
            continue
        kv_list.append(f"{k}={v}")

    kv_list_sorted = sorted(kv_list)
    joined = "&".join(kv_list_sorted)
    str_to_hash = joined + secret
    sign = md5_upper(str_to_hash)

    return sign, str_to_hash

# === 抢座 / 查询 请求函数（保持原逻辑） ===
def grab_remaining(seat_Num, today_id):
    url_post = "https://subhpapi.gzhplib.cn/api/reservationRecord/apply"
    timestamp = str(int(datetime.now().timestamp() * 1000))
    body_post = {"UserKeyType": 1, "UserKey": "445102198908130624", "UserName": "柯钰泳", "IPhoneNo": "15521333997",
                 "SeatNum": seat_Num, "VenueId": "1", "SessionIdList": [today_id]}
    sign, str_hash = generate_sign(url_post, body_post, header_appid, timestamp, secret, debug=True)
    local_headers = BASE_HEADERS.copy()
    local_headers["sign"] = sign
    local_headers["timestamp"] = timestamp
    try:
        reply = requests.post(url_post, json=body_post, headers=local_headers, timeout=6)
        logger  and logger.info(f"[grab_remaining] reply: {reply.text}")
        return reply.text
    except Exception as e:
        logger  and logger.error(f"[grab_remaining error] {e}")
        return None

def check_check(today_id):
    # 单次查询进程：查询座位并尝试抢占
    check_seat = {
        "VenueId": "1",
        "SessionIdList": [today_id]
    }
    timestamp = str(int(datetime.now().timestamp() * 1000))
    url_post = "https://subhpapi.gzhplib.cn/api/venue/getSeating"
    sign, str_hash = generate_sign(url_post, check_seat, header_appid, timestamp, secret, debug=True)
    local_headers = BASE_HEADERS.copy()
    local_headers["sign"] = sign
    local_headers["timestamp"] = timestamp
    try:
        reply = requests.post(url_post, json=check_seat, headers=local_headers, timeout=6)
        text = reply.text
        logger and logger.info(f"[check_check] {text}")
        ok = reply.json()
    except Exception as e:
        logger and logger.error(f"[check_check error] {e}")
        return {"ok": False, "error": str(e)}

    # 优先判断 seat 30，再判断 seat_numbers
    for i in ok.get('Data', {}).get('SeatingViewModels', []):
        if i.get('IsCanSelect') and i.get('SeatNum') == 30:
            # grab_remaining(i['SeatNum'], today_id)
            return {"ok": True, "seat": i['SeatNum']}

    for i in ok.get('Data', {}).get('SeatingViewModels', []):
        if i.get('IsCanSelect') and i.get('SeatNum') in seat_numbers:
            # grab_remaining(i['SeatNum'], today_id)
            return {"ok": True, "seat": i['SeatNum']}

    return {"ok": False, "seat": None}

# === 调度/运行器 ===
def compute_next_run_seconds(hour: int, minute: int):
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target = target + timedelta(days=1)
    delta = (target - now).total_seconds()
    return delta, target

def _worker_run_session(session_name: str):
    # 实际到点执行：将状态 -> running，执行 check_check once，然后把状态设为 done
    with jobs_lock:
        job = scheduled_jobs.get(session_name)
        if not job:
            return
        job["status"] = "running"
        job["started_at"] = datetime.now()

    try:
        today_id = SESSION_ID_MAP.get(session_name)
        result = check_check(today_id)
        # 记录结果
        with jobs_lock:
            job = scheduled_jobs.get(session_name)
            if job:
                job["status"] = "done" if result.get("ok") else "done_no_seat"
                job["result"] = result
                job["finished_at"] = datetime.now()
    except Exception as e:
        with jobs_lock:
            job = scheduled_jobs.get(session_name)
            if job:
                job["status"] = "error"
                job["result"] = {"error": str(e)}
                job["finished_at"] = datetime.now()

def schedule_session(session_name: str):
    if session_name not in SESSION_TIMES:
        raise ValueError("unknown session")

    h = SESSION_TIMES[session_name]["hour"]
    m = SESSION_TIMES[session_name]["minute"]
    delay, target = compute_next_run_seconds(h, m)

    t = threading.Timer(delay, lambda: threading.Thread(target=_worker_run_session, args=(session_name,), daemon=True).start())

    with jobs_lock:
        # 如果已有 job，先取消旧的 timer（但是不强制中断正在运行的线程）
        existing = scheduled_jobs.get(session_name)
        if existing and "timer" in existing:
            try:
                existing["timer"].cancel()
            except:
                pass
        scheduled_jobs[session_name] = {
            "timer": t,
            "status": "scheduled",
            "scheduled_for": target,
            "start_scheduled_at": datetime.now(),
            "started_at": None,
            "finished_at": None,
            "result": None
        }
    t.start()
    return scheduled_jobs[session_name]

def cancel_session(session_name: str):
    with jobs_lock:
        job = scheduled_jobs.get(session_name)
        if not job:
            return False
        timer = job.get("timer")
        try:
            if timer:
                timer.cancel()
        except:
            pass
        job["status"] = "cancelled"
        job["cancelled_at"] = datetime.now()
    return True

def cancel_all_sessions():
    with jobs_lock:
        for k, job in scheduled_jobs.items():
            try:
                t = job.get("timer")
                if t:
                    t.cancel()
                job["status"] = "cancelled"
                job["cancelled_at"] = datetime.now()
            except:
                pass
    return True

# === API 路由 ===

@app.post("/start")
def start_selected(sessions: dict):
    """
    JSON body: {"sessions": ["morning","afternoon"] }
    启动多个时段（最多 3 个）
    """
    selected = sessions.get("sessions", [])
    if not isinstance(selected, list) or not selected:
        raise HTTPException(status_code=400, detail="sessions 列表不能为空")

    started = {}
    for s in selected:
        if s not in SESSION_TIMES:
            continue
        started[s] = schedule_session(s)

    return {"started": list(started.keys())}

@app.post("/start/{session_name}")
def start_single(session_name: str):
    if session_name not in SESSION_TIMES:
        raise HTTPException(status_code=404, detail="Unknown session")
    job = schedule_session(session_name)
    return {"session": session_name, "scheduled_for": job["scheduled_for"].isoformat()}

@app.post("/stop/{session_name}")
def stop_single(session_name: str):
    if session_name not in SESSION_TIMES:
        raise HTTPException(status_code=404, detail="Unknown session")
    ok = cancel_session(session_name)
    if not ok:
        raise HTTPException(status_code=404, detail="Session not scheduled")
    return {"stopped": session_name}

@app.get("/status")
def status():
    """
    返回当前所有 session 的状态：
    {
      "morning": {...},
      "afternoon": {...},
      "evening": {...}
    }
    """
    with jobs_lock:
        resp = {}
        for s in SESSION_TIMES.keys():
            job = scheduled_jobs.get(s)
            if not job:
                resp[s] = {"status": "idle"}
            else:
                # serialize datetimes
                j = job.copy()
                for k in ("scheduled_for","start_scheduled_at","started_at","finished_at","cancelled_at"):
                    if j.get(k) and isinstance(j.get(k), datetime):
                        j[k] = j[k].isoformat()
                # remove timer object from response
                j.pop("timer", None)
                resp[s] = j
    # 统计已启用的线程数
    enabled = sum(1 for v in resp.values() if v.get("status") not in ("idle",))
    return {"enabled_sessions_count": enabled, "sessions": resp}

@app.post("/cancel_all")
def cancel_all():
    cancel_all_sessions()
    return {"cancelled_all": True}
