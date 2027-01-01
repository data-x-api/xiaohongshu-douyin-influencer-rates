#!/usr/bin/env python3
"""小红书、抖音达人报价批量查询：按关键词、类目、粉丝数、报价找达人，或给一份主页链接名单，存成 CSV 和 Markdown。
Find RedNote (Xiaohongshu) and Douyin influencers by keyword, category, followers and rate, or look up a list of links.

    python3 influencer_rates.py > day1.json          无参数只输出人工离线样例
    python3 influencer_rates.py --demo-day 2 --previous day1.json
    python3 influencer_rates.py --snapshot today.json --previous day1.json

本地 JSON 数组中每项加 platform 和带时区的 observed。可用达人档案 id + ext，
或在星图商业报价原项 creator_id + currency + rates 上加 platform="douyin" 和 observed。
只比较同平台、编号、币种、单位和合作形式的固定报价。CNY 单位为元。缺价列在 missing。
    python3 influencer_rates.py xiaohongshu 咖啡 --followers-min 1万 --rate-max 8000     先报价，同意了才取
    python3 influencer_rates.py douyin 美食 --followers-min 10万 --count 100 --yes
    python3 influencer_rates.py links 名单.txt --add audience --yes                      一批主页链接，补粉丝画像
    python3 influencer_rates.py words category                                           小红书有哪些类目

不用登录蒲公英或星图。只用 Python 自带模块，3.9 以上。断了用同一条命令再跑，取过的不再花钱。
Key 自己填进 .env，或放环境变量 DATAXAPI_API_KEY。English output: add --en.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import io
import json
import os
import re
import signal
import sqlite3
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SOURCE, COMMAND = "gh-xiaohongshu-douyin-influencer-rates", "python3 influencer_rates.py"
if __package__:  # 从 PyPI 装的：命令是包名
    SOURCE, COMMAND = "pypi-xiaohongshu-douyin-influencer-rates", "xiaohongshu-douyin-influencer-rates"


# ---------- 取数和付费：每个请求发出前先记下编号和最高价。两个工具里这一段逐字相同 ----------

BASE = "https://api.dataxapi.com/v1/"
HERE = Path(__file__).resolve().parent
KEEP = 23 * 3600  # 同一个请求编号 24 小时内重发不会扣第二次；留一小时余量
ACCOUNT = {"unauthorized", "forbidden", "insufficient_balance", "account_suspended", "key_scope_denied", "key_budget_exceeded",
           "run_budget_exceeded", "cost_cap_exceeded", "uncharged_cost_limit"}  # 再问别的也一样
FINAL = {"not_found", "invalid_params", "request_not_served"}  # 再问一次也是这个回答
ENGLISH = False


def say(zh, en):
    return en if ENGLISH else zh


class Stop(Exception):
    """整次停下：Key、余额、花费上限、网络。"""


class Later(Exception):
    """这一项这次没取到，再跑一次会补。"""


class Cut(Exception):
    """隔了一个多小时，翻页接不上了。"""


class Unasked(Exception):
    """只报价的时候，碰到要花钱才知道的事。"""


class Stay(HTTPRedirectHandler):
    """不跟跳转：urllib 会带着 Key 跳到别的域名去。"""

    def redirect_request(self, *_):
        return None


OPENER = build_opener(Stay)


def http(path, key=None, headers=None, timeout=180):
    """一次请求。回答不完整、断线都当成没有回答。"""
    ask = Request(BASE + path, headers={"User-Agent": SOURCE, "X-Source": SOURCE, **({"Authorization": f"Bearer {key}"} if key else {}), **(headers or {})})
    try:
        try:
            with OPENER.open(ask, timeout=timeout) as reply:
                got = json.load(reply)
        except HTTPError as error:
            with error:
                got = json.load(error)
        return got if isinstance(got, dict) and "code" in got else {"code": "no_answer"}
    except (OSError, HTTPException, ValueError):
        return {"code": "no_answer"}


def usd(amount):
    whole, _, part = f"{Decimal(amount):.6f}".rstrip("0").partition(".")
    return f"${whole}.{part.ljust(2, '0')}"


class Store:
    """输出文件夹里的 .progress.sqlite3：问过什么、答了什么、花了多少。refresh：以前的回答都不算，重新问。"""

    def __init__(self, folder, refresh):
        self.path, self.db, self.turn = folder / ".progress.sqlite3", None, threading.RLock()
        self.since = time.time() if refresh else 0.0
        if self.path.exists():
            self.open()

    def open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.execute("create table if not exists asked(request text primary key, token text, sent real, cost text, answer text)")

    def row(self, request):
        with self.turn:
            found = self.db.execute("select token, sent, cost, answer from asked where request=?", (request,)).fetchone() if self.db else None
        return found if found and found[1] >= self.since else None

    def begin(self, request, price):
        """先记下再发。上次发出去没等到回答的，用回同一个编号。"""
        with self.turn:
            if not self.db:
                self.open()
            old = self.row(request)
            if old and time.time() - old[1] > KEEP:
                raise Later(say("上次问过、没等到回答，已经超过 23 小时；去控制台看那次扣没扣，要重新取就加 --refresh",
                                "asked over 23 hours ago with no answer; check your usage page, then add --refresh to ask anew"))
            if old:
                return old[0]
            self.db.execute("update asked set request=? where request=?", (f"old {uuid.uuid4()}", request))  # 花过的钱仍算在合计里
            token = str(uuid.uuid4())
            self.db.execute("insert into asked values(?,?,?,?,null)", (request, token, time.time(), str(price)))
            return token

    def settle(self, request, cost, answer):
        with self.turn:
            self.db.execute("update asked set cost=?, answer=? where request=?", (str(cost), json.dumps(answer, ensure_ascii=False), request))

    def free(self, request):
        """没有回答，又确定没扣钱。"""
        with self.turn:
            self.db.execute("delete from asked where request=?", (request,))

    def total(self):
        with self.turn:
            rows = self.db.execute("select cost, answer is null from asked").fetchall() if self.db else []
        return sum((Decimal(cost) for cost, _ in rows), Decimal(0)), sum(open_ for _, open_ in rows)


class Api:
    def __init__(self, key, store):
        self.key, self.store, self.known, self.turn = key, store, {}, threading.Lock()
        self.quoting, self.wanted, self.used = True, {}, {}
        self.cap = self.spent = self.earlier = self.held = Decimal(0)
        self.gap, self.next, self.lanes, self.silent, self.halt = 1.05, 0.0, 1, 0, None

    # 价格和账户，都不花钱
    def read(self, endpoints):
        """今天的价格和一页有几条。"""
        def one(endpoint):
            got = http(f"catalog/capabilities/{endpoint}", timeout=60)
            try:
                found = got["data"]["capability"]
                return endpoint, (Decimal(found["pricing"]["price"]), (found.get("page") or {}).get("typical"))
            except (KeyError, TypeError):
                raise Stop(say("读不到今天的价格，过一会儿再试", "Could not read today's prices; try again shortly")) from None
        with ThreadPoolExecutor(8) as pool:
            self.known.update(pool.map(one, dict.fromkeys(endpoints)))

    def price(self, endpoint):
        return self.known[endpoint][0]

    def page(self, endpoint):
        return self.known[endpoint][1]

    def account(self):
        """余额，和这个账户一秒能问几次。"""
        got = http("account", self.key, timeout=60)
        if got["code"] in ACCOUNT:
            raise Stop(message_of(got))
        if got["code"] != "ok":
            return None
        rate = got["data"]["rate"]
        self.gap, self.lanes = 60 / max(1, rate["per_minute"]) + 0.05, max(1, min(4, rate["concurrent"] - 1))
        return Decimal(got["data"]["balance"])

    # 问
    def want(self, endpoint, times=1):
        if times > 0:
            self.wanted[endpoint] = self.wanted.get(endpoint, 0) + times

    def most(self):
        return sum((self.price(endpoint) * times for endpoint, times in self.wanted.items()), Decimal(0))

    def ask(self, endpoint, params):
        """问一次，返回回答。问过的直接从本地读。"""
        request = json.dumps([endpoint, params], sort_keys=True, ensure_ascii=False)
        old = self.store.row(request)
        if old and old[3]:
            self.used[request] = old[1]
            return json.loads(old[3])
        if self.quoting:
            self.want(endpoint)
            raise Unasked(endpoint)
        price = self.price(endpoint)
        with self.turn:
            if self.halt:
                raise Stop(self.halt)
            if self.spent + self.held + price > self.cap:
                raise Stop(say(f"再取一项就超过上限 {usd(self.cap)}，加大 --max-spend 再跑", f"one more would pass the limit of {usd(self.cap)}; raise --max-spend and run again"))
            self.held += price
        cost, again = Decimal(0), False
        try:
            answer, cost, again = self.send(endpoint, params, request, price)
            return answer
        finally:
            waiting = self.store.row(request)
            with self.turn:  # 放回占着的额度和记下花费是一步；没等到回答、说不准扣没扣的，接着占着
                if not (waiting and not waiting[3]):
                    self.held -= price
                if again:
                    self.earlier += cost
                else:
                    self.spent += cost

    def send(self, endpoint, params, request, price):
        """返回 (回答, 花了多少, 是不是上一次运行时扣的)。"""
        tries = limited = 0
        while True:
            token = self.store.begin(request, price)
            with self.turn:
                at = max(time.monotonic(), self.next)
                self.next = at + self.gap
            time.sleep(max(0.0, at - time.monotonic()))
            got = http(f"{endpoint.replace('.', '/')}?{urlencode({**params, 'view': 'full'})}", self.key, {"Idempotency-Key": token, "X-Max-Price": str(price)})
            code = got["code"]
            if code == "ok" or code in FINAL:
                if code == "ok":
                    cost, answer = Decimal(str(got["meta"]["billing"]["amount"])), {"code": code, "data": got["data"], "page": got.get("page") or {}}
                else:
                    cost, answer = Decimal(str(got.get("amount") or 0)) if got.get("charged") else Decimal(0), {k: got.get(k) for k in ("code", "why", "message", "message_zh")}
                again = code == "ok" and got["meta"].get("replayed")
                if again:  # 头一次的回答丢了，那次扣了多少另查一下（不花钱）
                    past = http(f"calls?{urlencode({'idempotency_key': token})}", self.key, timeout=60)
                    cost = Decimal(str((past.get("data") or {}).get("charged") or price))
                self.silent = 0
                self.store.settle(request, cost, answer)
                self.used[request] = time.time()
                return answer, cost, bool(again and not tries)
            if got.get("charged") is False and got.get("retry") != "same_key":
                self.store.free(request)
            if code.startswith("cursor_"):
                raise Cut(code)
            if code == "max_price_exceeded":
                raise Stop(say("价格刚刚变了，再跑一次会按新价格报价", "the price has just changed; run it again for a new quote"))
            if code in ACCOUNT:
                raise Stop(message_of(got) + (f" {got['top_up_url']}" if got.get("top_up_url") else ""))
            limited, tries = (limited + 1, tries) if code == "rate_limited" else (limited, tries + 1)
            wait = got.get("retry_after_seconds") or 4
            if self.halt or limited >= 10 or tries >= (2 if got.get("retry") == "once" else 3) or wait > 90 or got.get("retry") in ("no", "after_fix"):
                with self.turn:
                    self.silent += 1
                    if self.silent >= 6:
                        raise Stop(say("连着 6 次没取到，先停下，过一会儿再跑", "six in a row did not come back; run it again in a while"))
                raise Later(say("没等到完整的回答", "no complete answer") if code == "no_answer" else message_of(got))
            time.sleep(wait)


def message_of(got):
    return got.get("message" if ENGLISH else "message_zh") or got.get("message") or got["code"]


def together(api, jobs):
    """几件事同时做，一件没成不连累别的；Key、余额、上限这类事才都停下。按 Ctrl+C 也停在这里，已取到的都在。"""
    left = list(jobs)

    def work():
        while not api.halt:
            try:
                job = left.pop(0)
            except IndexError:
                return
            try:
                job()
            except Stop as error:
                api.halt = api.halt or str(error)
            except Exception as error:  # 一个古怪的回答不毁掉别的
                print(f"  {type(error).__name__}: {error}", file=sys.stderr)

    lanes = [threading.Thread(target=work, daemon=True) for _ in range(min(api.lanes, len(left)))]
    try:
        for lane in lanes:
            lane.start()
        while any(lane.is_alive() for lane in lanes):
            time.sleep(0.05)
    except KeyboardInterrupt:  # 正在问的几项编号已经记下，下次用同一个编号取回，不会扣两次
        api.halt = say("中途被停了", "it was interrupted")


def find_key():
    """Key 依次找：环境变量、当前文件夹和本脚本旁边的 .env、以前用 DataXAPI 命令行登录时存下的。只发给 api.dataxapi.com，不打印。"""
    if os.environ.get("DATAXAPI_API_KEY", "").strip():
        return os.environ["DATAXAPI_API_KEY"].strip()
    for file in (Path(".env"), HERE / ".env"):
        if file.is_file():
            found = re.search(r"^\s*(?:export\s+)?DATAXAPI_API_KEY\s*=\s*[\"']?([^\s\"'#]+)", file.read_text("utf-8-sig"), re.M)
            if found:
                return found[1]
    try:
        login = Path(os.environ.get("DATAXAPI_CONFIG") or Path.home() / ".config" / "dataxapi" / "config.json")
        return str(json.loads(login.read_text("utf-8")).get("api_key") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def agreed(api, names, limit, yes):
    """先说这次最多花多少，同意了才开始。返回 None 就往下走，返回数字就带着它退出。"""
    for endpoint, times in api.wanted.items():
        print(say(f"  {names[endpoint][0]}：最多 {times} 次 × {usd(api.price(endpoint))}", f"  {names[endpoint][1]}: at most {times} × {usd(api.price(endpoint))}"))
    most = api.most()
    api.cap = most if limit is None else min(limit, most)
    if not most:
        print(say("都取过了，这次不花钱。要重新取加 --refresh。", "Everything is already here: nothing to pay. Add --refresh to fetch it anew."))
        return None
    print(say(f"这次最多 {usd(most)}，失败不收费。", f"This run costs at most {usd(most)}. Failed calls are not charged.")
          + (say(f"到 --max-spend 的 {usd(limit)} 就停。", f" It stops at your --max-spend of {usd(limit)}.") if limit is not None and limit < most else ""))
    if not api.key:
        page = say(f"https://dataxapi.com/zh/signin/?button={SOURCE}", f"https://dataxapi.com/signin/?button={SOURCE}")
        print(say(f"还没有 Key，所以只报价。领 Key，注册送 $0.10 试用，不用绑卡：{page}\n自己填进当前文件夹的 .env：DATAXAPI_API_KEY=dx_...，再跑同一条命令。",
                  f"No key yet, so this is only the quote. Get one, with $0.10 of free trial credit and no card: {page}\nPut DATAXAPI_API_KEY=dx_... in a .env file in this folder yourself, then run the same command."))
        return 1 if yes else 0
    balance = api.account()
    if balance is not None and balance < api.cap:
        print(say(f"余额 {usd(balance)}，可能不够取完；不够时会停下，已取到的都留着。", f"Your balance is {usd(balance)}, which may not cover all of it; it stops there and keeps what it has."))
    if not yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(say("以上是报价，还没花钱。加 --yes 再跑就开始。", "This is the quote: nothing was spent. Add --yes to start."))
            return 0
        try:
            answer = input(say("开始吗？[y/N] ", "Start? [y/N] "))
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() not in ("y", "yes", "是", "好"):
            print(say("没有开始，没花钱。", "Not started, nothing spent."))
            return 0
    return None


def closing(api):
    """花了多少。"""
    total, waiting = api.store.total()
    print(say(f"这次扣费 {usd(api.spent)}", f"Charged {usd(api.spent)} this time")
          + (say(f"，另取回上次断开前已扣 {usd(api.earlier)} 的结果", f", and got back what {usd(api.earlier)} had already paid for") if api.earlier else "")
          + say(f"；这个文件夹一共 {usd(total)}", f"; {usd(total)} in this folder in all")
          + (say(f"（含 {waiting} 个没等到回答的，按最高价算）", f" (with {waiting} unanswered, counted at their top price)") if waiting else "") + say("。", "."))
    if api.halt:
        print(say(f"停下了：{api.halt}。用同一条命令再跑，会接着来，取过的不再花钱。", f"Stopped: {api.halt}. Run the same command again to go on; what you have is not paid for again."))


# ---------- 存表 ----------

def text_of(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def figure(value):
    """平台给的数，9.0 写成 9。没有就是 None，不写成 0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if float(value).is_integer() else value


def line(value):
    return " ".join(str(value or "").split())


def cell(value):
    """= + - @ 开头的文字，表格软件会当公式算，前面加个单引号，按文字存。"""
    if value is None:
        return ""
    return "'" + value if isinstance(value, str) and re.match(r"\s*[=+\-@\t\r＝＋－＠]", value) else value


def write(path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".tmp")
    with draft.open("w", encoding=encoding, newline="") as file:
        file.write(text)
    draft.replace(path)


def write_csv(path, head, rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerows([head, *([cell(value) for value in row] for row in rows)])
    write(path, out.getvalue(), "utf-8-sig")  # 带 BOM，Excel 打开中文不乱码


def markdown(head, rows):
    """一张 Markdown 表，整列都空的不写。"""
    kept = [n for n in range(len(head)) if any(row[n] is not None for row in rows)]
    show = lambda value: "" if value is None else re.sub(r"\s*[\r\n]+\s*", " ", re.sub(r"<(?=[a-zA-Z/!])", "&lt;", str(value))).replace("|", "\\|")
    return "\n".join("| " + " | ".join(row) + " |" for row in ([head[n] for n in kept], ["---"] * len(kept), *([show(row[n]) for n in kept] for row in rows)))


def file_name(parts):
    """条件写进文件名：换个条件就是另一个文件，不盖掉上一次的。"""
    name = "-".join(re.sub(r"[\\/:*?\"<>|#%&{}$!'`@+=~^\s\x00-\x1f]+", " ", part).strip().replace(" ", "_") for part in parts if part)
    return name if len(name) <= 80 else f"{name[:70]}-{hashlib.sha256(name.encode()).hexdigest()[:6]}"


def fetched(api):
    """数据是什么时候取的：接着跑的，前后不是一个时间。"""
    show = lambda at: datetime.fromtimestamp(at).astimezone().isoformat(timespec="minutes")
    times = [show(at) for at in (min(api.used.values()), max(api.used.values()))] if api.used else []
    return say(" 到 ", " to ").join(dict.fromkeys(times))


def number(text):
    """5万、1.2w、50k、10,000 都认。"""
    found = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(万|w|千|k)?", text.strip().replace(",", "").lower())
    if not found:
        raise argparse.ArgumentTypeError(say(f"“{text}”不是数字，可以写 50000、5万、50k", f"'{text}' is not a number; write 50000 or 50k"))
    value = Decimal(found[1]) * {"万": 10000, "w": 10000, "千": 1000, "k": 1000, None: 1}[found[2]]
    return int(value) if value == int(value) else float(value)


def dollars(text):
    try:
        value = Decimal(text)
        if value.is_finite() and value > 0:
            return value
    except ArithmeticError:
        pass
    raise argparse.ArgumentTypeError(say("要一个大于 0 的美元数", "a dollar amount above 0"))


def add_common(parser):
    parser.add_argument("--yes", action="store_true", help=say("看过报价，直接开始", "start without asking"))
    parser.add_argument("--max-spend", type=dollars, metavar="USD", help=say("这次最多花多少美元，默认就是报价的那个数", "the most this run may cost; by default, what was quoted"))
    parser.add_argument("--out", type=Path, default=Path("out"), help=say("存到哪个文件夹，默认 out", "output folder, by default out"))
    parser.add_argument("--refresh", action="store_true", help=say("以前取过的不算，重新取（重新收费）", "fetch anew what is already here (paid again)"))
    parser.add_argument("--en", action="store_true", help="output in English")


def ready():
    """一行一行马上显示；打不出的字换成问号，不报错；被超时掐断也先存好。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(line_buffering=True, errors="replace")
    if threading.current_thread() is threading.main_thread():
        for stop in (signal.SIGINT, signal.SIGTERM):
            signal.signal(stop, signal.default_int_handler)


# ---------- 共用的到这里 ----------

# ---------- 两个平台各能按什么找、能补什么。加一个条件，只加一行 ----------

# 小红书博主广场自己的分类，只认这些词
WORDS = {
    "category": "美妆 整体妆容 唇妆 眼妆 美甲 底妆 美妆合集 香水 美妆其他 护肤 面部保养 面部清洁 护肤合集 护肤其他 个人护理 头发产品 身体护理 口腔护理 护理其他 母婴 母婴日常 早教 婴童用品 婴童洗护 婴童食品 婴童时尚 孕期穿搭 孕产经验 产后恢复 育儿经验 宝宝才艺 宝宝写真 母婴其他 时尚 穿搭 配饰 发型 箱包 鞋靴 时尚其他 美食 美食教程 美食探店 美食展示 美食测评 吃播 美食其他 家居家装 装修 家居用品 花艺园艺 家居装饰 家具 家电 室内设计 居家经验 家居家装其他 影视综资讯 动漫 娱乐资讯 影视 民生资讯 综艺 影视综其他 运动健身 减脂塑形 滑雪 滑板 水上活动 运动其他 足球 篮球 跑步 游泳 宠物 猫 狗 动物其他 文化艺术 社科 文化 艺术 文化艺术其他 兴趣爱好 绘画 手工 阅读 文具手账 舞蹈 兴趣爱好其他 玩具周边 生活记录 接地气生活 日常片段 中外生活 品质生活 校园生活 教育 大学教育 k12教育 家庭教育 学习日常 留学教育 教育其他 语言教育 职场 职场干货 职场行业 职业考试 职场其他 情感 情感知识 情感日常 情感其他 摄影 人文风光摄影 摄影技巧 胶片摄影 人像摄影 摄影其他 游戏 手机游戏 主机游戏 游戏其他 线下游戏 科技数码 移动数码 玩机攻略 数码科技其他 出行旅游 城市出行 户外 旅行 音乐 搞笑 健康养生 汽车 用车攻略 汽车评测 汽车其他 婚嫁 婚礼造型 婚礼记录 婚礼经验 婚礼用品 商业财经 素材 其他",
    "feature-tag": "形式 vlog 探店 测评 ootd 合集 plog 开箱 教程 成分解析 彩妆试色 仿妆 沉浸式 风格 韩系 日系 欧美风 氛围感 纯欲 甜酷 复古 高级感 校园风 中性风 生活方式 职场生活 自律生活 露营徒步 极简主义 低脂低卡 肤质肤色 油皮 干皮 混合肌 敏感肌 痘痘肌 瑕疵皮 白皮 黄皮 皮肤养护 保湿补水 美白 淡斑 祛黄 抗氧化 抗老 祛皱 抗炎 修复 祛痘祛闭口 隔离防晒 控油 眼部护理",
    "persona": "家庭身份 家庭角色 妈妈 萌娃 爸爸 奶奶 出镜人关系 情侣 夫妻 家庭 闺蜜 兄弟 母婴阶段 备孕中 孕期中 0-6个月 6-12个月 1-3岁 3-6岁 6-12岁 12岁以上 职业身份 传统行业 工程师 销售 HR 互联网 主播 运营 产品经理 程序员 教育科研 学生 金融法律 金融从业者 企业创业 创业者 品牌创始人 公益人 时尚美妆 模特 化妆师 造型师 服装设计师 珠宝设计师 发型设计师 食品饮料 甜点师 厨师 咖啡师 调酒师 文化传媒 编辑 记者 翻译 作家 娱评人 影评人 乐评人 医疗健康 营养师 医生 康复师 艺术设计 摄影师 插画师 室内设计师 画家 平面设计师 建筑设计师 非遗传承人 涂鸦艺术家 数字艺术家 影视娱乐 主持人 导演 制片人 编剧 经纪人 真人秀嘉宾 虚拟偶像 rapper 运动健身 教练 运动员 舞蹈老师 专业服务 空乘 花艺师 整理师 民宿主 育婴师 特色背景 生活背景 留学背景 海外华人 铲屎官 孕妈 独居人群 外国人 混血儿 备考经验 考公过来人 考研过来人 法考过来人 注会过来人 兴趣爱好 户外爱好者 数码爱好者 手账爱好者 二次元人群 汉服爱好者 手办爱好者 模型爱好者 街舞爱好者 骑行爱好者 飞盘爱好者 书法爱好者",
    "location": "北京 东城区 西城区 朝阳区 丰台区 石景山区 海淀区 门头沟区 房山区 通州区 顺义区 昌平区 大兴区 怀柔区 平谷区 密云区 延庆区 天津 和平区 河东区 河西区 南开区 河北区 红桥区 东丽区 西青区 津南区 北辰区 武清区 宝坻区 滨海新区 宁河区 静海区 蓟州区 河北 石家庄 唐山 秦皇岛 邯郸 邢台 保定 张家口 承德 沧州 廊坊 衡水 山西 太原 大同 阳泉 长治 晋城 朔州 晋中 运城 忻州 临汾 吕梁 内蒙古 呼和浩特 包头 乌海 赤峰 通辽 鄂尔多斯 呼伦贝尔 巴彦淖尔 乌兰察布 兴安盟 锡林郭勒盟 阿拉善盟 辽宁 沈阳 大连 鞍山 抚顺 本溪 丹东 锦州 营口 阜新 辽阳 盘锦 铁岭 朝阳 葫芦岛 吉林 长春 四平 辽源 通化 白山 松原 白城 延边朝鲜族自治州 黑龙江 哈尔滨 齐齐哈尔 鸡西 鹤岗 双鸭山 大庆 伊春 佳木斯 七台河 牡丹江 黑河 绥化 大兴安岭地区 上海 黄浦区 徐汇区 长宁区 静安区 普陀区 虹口区 杨浦区 闵行区 宝山区 嘉定区 浦东新区 金山区 松江区 青浦区 奉贤区 崇明区 江苏 南京 无锡 徐州 常州 苏州 南通 连云港 淮安 盐城 扬州 镇江 泰州 宿迁 浙江 杭州 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 舟山 台州 丽水 安徽 合肥 芜湖 蚌埠 淮南 马鞍山 淮北 铜陵 安庆 黄山 滁州 阜阳 宿州 六安 亳州 池州 宣城 福建 福州 厦门 莆田 三明 泉州 漳州 南平 龙岩 宁德 江西 南昌 景德镇 萍乡 九江 新余 鹰潭 赣州 吉安 宜春 抚州 上饶 山东 济南 青岛 淄博 枣庄 东营 烟台 潍坊 济宁 泰安 威海 日照 临沂 德州 聊城 滨州 菏泽 河南 郑州 开封 洛阳 平顶山 安阳 鹤壁 新乡 焦作 濮阳 许昌 漯河 三门峡 南阳 商丘 信阳 周口 驻马店 直辖县级行政区划 湖北 武汉 黄石 十堰 宜昌 襄阳 鄂州 荆门 孝感 荆州 黄冈 咸宁 随州 恩施土家族苗族自治州 湖南 长沙 株洲 湘潭 衡阳 邵阳 岳阳 常德 张家界 益阳 郴州 永州 怀化 娄底 湘西土家族苗族自治州 广东 广州 韶关 深圳 珠海 汕头 佛山 江门 湛江 茂名 肇庆 惠州 梅州 汕尾 河源 阳江 清远 东莞 中山 潮州 揭阳 云浮 广西 南宁 柳州 桂林 梧州 北海 防城港 钦州 贵港 玉林 百色 贺州 河池 来宾 崇左 海南 海口 三亚 三沙 儋州 重庆 市辖区 县 四川 成都 自贡 攀枝花 泸州 德阳 绵阳 广元 遂宁 内江 乐山 南充 眉山 宜宾 广安 达州 雅安 巴中 资阳 阿坝藏族羌族自治州 甘孜藏族自治州 凉山彝族自治州 贵州 贵阳 六盘水 遵义 安顺 毕节 铜仁 黔西南布依族苗族自治州 黔东南苗族侗族自治州 黔南布依族苗族自治州 云南 昆明 曲靖 玉溪 保山 昭通 丽江 普洱 临沧 楚雄彝族自治州 红河哈尼族彝族自治州 文山壮族苗族自治州 西双版纳傣族自治州 大理白族自治州 德宏傣族景颇族自治州 怒江傈僳族自治州 迪庆藏族自治州 西藏 拉萨 日喀则 昌都 林芝 山南 那曲 阿里地区 陕西 西安 铜川 宝鸡 咸阳 渭南 延安 汉中 榆林 安康 商洛 甘肃 兰州 嘉峪关 金昌 白银 天水 武威 张掖 平凉 酒泉 庆阳 定西 陇南 临夏回族自治州 甘南藏族自治州 青海 西宁 海东 海北藏族自治州 黄南藏族自治州 海南藏族自治州 果洛藏族自治州 玉树藏族自治州 海西蒙古族藏族自治州 宁夏 银川 石嘴山 吴忠 固原 中卫 新疆 乌鲁木齐 克拉玛依 吐鲁番 哈密 昌吉回族自治州 博尔塔拉蒙古自治州 巴音郭楞蒙古自治州 阿克苏地区 克孜勒苏柯尔克孜自治州 喀什地区 和田地区 伊犁哈萨克自治州 塔城地区 阿勒泰地区 自治区直辖县级行政区划 澳门 中国台湾 高雄 嘉义 基隆 南投县 台北 台南 台中 桃园 新北 新竹 中国香港",
}
SEXES = ("female", "male")
# 条件：(名字, 中文, 英文, 怎么填)。怎么填：number 数字；元组 只能选这些；list 见 WORDS
XHS_CONDITIONS = (
    ("category", "博主类目，如 护肤、美食探店", "category, such as 护肤 (skincare)", "list"),
    ("followers-min", "粉丝不少于", "followers, at least", "number"), ("followers-max", "粉丝不多于", "followers, at most", "number"),
    ("rate-min", "报价不低于，元（图文的；加 --type video 是视频的）", "rate at least, CNY (image notes; video notes with --type video)", "number"),
    ("rate-max", "报价不高于，元", "rate at most, CNY", "number"),
    ("type", "主做图文还是视频", "mostly image notes or video notes", ("image", "video")),
    ("sort", "平台按什么排", "the marketplace's order", ("most_followers", "lowest_rate", "highest_rate", "most_reads", "most_engagements", "most_sponsored_reads",
     "lowest_read_cost_image", "lowest_read_cost_video", "highest_reply_rate", "fastest_growth")),
    ("cpm-min", "预估 CPM 不低于，元", "estimated CPM at least, CNY", "number"), ("cpm-max", "预估 CPM 不高于，元", "estimated CPM at most, CNY", "number"),
    ("median-reads-min", "日常笔记阅读中位数不少于", "median reads of everyday notes, at least", "number"),
    ("median-engagements-min", "日常笔记互动中位数不少于", "median interactions of everyday notes, at least", "number"),
    ("sponsored-median-reads-min", "合作笔记阅读中位数不少于", "median reads of sponsored notes, at least", "number"),
    ("location", "所在地，省或市，如 杭州", "province or city, such as 杭州", "list"),
    ("feature-tag", "内容特征，如 探店、vlog", "style, such as vlog", "list"),
    ("persona", "博主人设，如 妈妈、学生", "persona, such as 妈妈 (mother)", "list"),
    ("gender", "博主性别", "the creator's gender", SEXES), ("audience-gender", "粉丝多数是", "followers mostly", SEXES),
    ("audience-age", "粉丝最多的年龄段", "largest age band of followers", ("under_18", "18_24", "25_34", "35_44", "over_44")),
    ("industry", "近期合作过的行业", "industry worked with lately", ("beauty", "food_drink", "mother_baby", "electronics", "household", "fashion", "internet",
     "local_services", "home_building", "auto")),
    ("exclude", "去掉低活跃的、掉粉的，或都去掉", "leave out the inactive, those losing followers, or both", ("low_active", "follower_drop", "both")),
)
DOUYIN_CONDITIONS = (
    ("followers-min", "粉丝不少于", "followers, at least", "number"), ("followers-max", "粉丝不多于", "followers, at most", "number"),
    ("cpm-min", "植入视频预期 CPM 不低于，元", "expected CPM at least, CNY", "number"), ("cpm-max", "植入视频预期 CPM 不高于，元", "expected CPM at most, CNY", "number"),
    ("gender", "达人性别", "the creator's gender", SEXES), ("sort", "按预期 CPM 从低到高", "lowest expected CPM first", ("lowest_cpm",)),
)
# 平台不按这几样找，取回来以后在本机筛
DOUYIN_AFTER = (
    ("category", "类目里有这个词，如 美食（取回后筛）", "category has this word, such as 美食 (food); sifted here", "text"),
    ("rate-min", "报价不低于，元（取回后筛）", "rate at least, CNY; sifted here", "number"), ("rate-max", "报价不高于，元（取回后筛）", "rate at most, CNY; sifted here", "number"),
)
RANGES = {"followers": ("粉丝", "followers"), "rate": ("报价", "rate"), "cpm": ("CPM", "CPM"), "median-reads": ("阅读", "reads"),
          "median-engagements": ("互动", "interactions"), "sponsored-median-reads": ("合作阅读", "sponsored reads")}
NAMES = {  # 接口：做什么
    "xiaohongshu.pgy.creators.search": ("小红书找达人，一次 20 位", "find RedNote creators, 20 at a time"),
    "xiaohongshu.pgy.creators.get": ("小红书按名单查一位", "look up one RedNote creator"),
    "xiaohongshu.users.get": ("小红书短链接认人", "open a RedNote short link"),
    "xiaohongshu.pgy.creators.audience.get": ("小红书粉丝画像，一位", "RedNote audience, one creator"),
    "xiaohongshu.pgy.creators.metrics": ("小红书近 30 天笔记数据，一位一项", "RedNote notes of the last 30 days, one creator"),
    "xiaohongshu.pgy.creators.costs.metrics": ("小红书合作成本，一位", "RedNote cost estimates, one creator"),
    "douyin.xingtu.creators.search": ("抖音找达人，一次 20 位", "find Douyin creators, 20 at a time"),
    "douyin.xingtu.creators.get": ("抖音按星图编号查，一次 50 位", "look up Douyin creators by Xingtu ID, 50 at a time"),
    "douyin.users.get": ("抖音主页认人", "read a Douyin profile"),
    "douyin.xingtu.creators.audience.get": ("抖音粉丝画像，一位", "Douyin audience, one creator"),
    "douyin.xingtu.creators.metrics": ("抖音近 30 天视频数据，一位", "Douyin videos of the last 30 days, one creator"),
}
PAGE, BATCH = 20, 50


# ---------- 一位达人的各列 ----------

def amount(value):
    """报价接口给的是文字（"18300"，元）。"""
    try:
        result = figure(value) if not isinstance(value, str) else figure(float(value)) if value.strip() else None
        return result if result is not None and Decimal(str(result)).is_finite() else None
    except (ValueError, OverflowError):
        return None


def rounded(value, places):
    return None if value is None else figure(float(Decimal(repr(value)).quantize(Decimal(places), ROUND_HALF_UP)))


def cents(value):
    return rounded(amount(value), "0.01")


def percent(value, places="0.01"):
    return None if figure(value) is None else rounded(value * 100, places)


def joined(values, most=99):
    return say("、", ", ").join(map(str, values[:most])) if isinstance(values, list) and values else None


def ext(row):
    return row.get("ext") or {}


def metric(name):
    return lambda row: figure((row.get("metrics") or {}).get(name))


def extra(name, show=figure):
    return lambda row: show(ext(row).get(name))


def added(of, name, show=figure):
    return lambda row: show(((row.get("adds") or {}).get(of) or {}).get(name))


def either(name, other):
    """按条件找时搜索里就有；按名单查的，要补了近 30 天数据才有。"""
    def value(row):
        found = ext(row).get(name)
        return found if found is not None else ((row.get("adds") or {}).get("recent") or {}).get(other)
    return value


def kinds(row):
    return joined(list(dict.fromkeys([*(row.get("categories") or []), *(row.get("subcategories") or [])])))


def gender(row):
    return {"female": say("女", "Female"), "male": say("男", "Male")}.get(ext(row).get("gender"))


def yes_no(value):
    return say("是", "Yes") if value is True else say("否", "No") if value is False else None


def parts(row, kind):
    all_ = ((row.get("adds") or {}).get("audience") or {}).get(kind) or []
    return [part for part in all_ if figure(part.get("share")) is not None]


def shares(some):
    return joined([f"{part['name']} {percent(part['share'], '0.1')}%" for part in some])


def biggest(row, kind):
    return sorted(parts(row, kind), key=lambda part: -part["share"])


def by_age(row):
    first = lambda part: int((re.search(r"\d+", part["name"]) or [999])[0]) - (1 if part["name"].startswith("<") else 0)
    return shares(sorted(parts(row, "age"), key=first))


AUDIENCE = (
    ("女粉占比（%）", "Female followers (%)", lambda row: next((percent(part["share"], "0.1") for part in parts(row, "gender") if part["name"] == "female"), None)),
    ("占比最高的年龄段", "Largest age band", lambda row: next((part["name"] for part in biggest(row, "age")), None)),
    ("粉丝年龄分布", "Followers by age", by_age),
    ("粉丝省份前五", "Top 5 provinces", lambda row: shares(biggest(row, "province")[:5])),
    ("粉丝城市前五", "Top 5 cities", lambda row: shares(biggest(row, "city")[:5])),
    ("粉丝兴趣前五", "Top 5 interests", lambda row: shares(biggest(row, "interest")[:5])),
    ("粉丝人群前三", "Top 3 audience groups", lambda row: shares(biggest(row, "crowd")[:3])),
    ("粉丝城市等级前三", "Top 3 city tiers", lambda row: shares(biggest(row, "city_tier")[:3])),
)


def notes(of, zh, en):
    return (
        (f"{zh}数", f"{en}: notes", added(of, "notes")), (f"{zh}曝光中位数", f"{en}: median impressions", added(of, "median_impressions")),
        (f"{zh}阅读中位数", f"{en}: median reads", added(of, "median_reads")), (f"{zh}互动中位数", f"{en}: median interactions", added(of, "median_engagements")),
        (f"{zh}互动率（%）", f"{en}: engagement rate (%)", added(of, "engagement_rate", percent)),
        (f"{zh}视频完播率（%）", f"{en}: completion rate (%)", added(of, "video_completion_rate", percent)),
        (f"{zh}千赞占比（%）", f"{en}: notes over 1,000 likes (%)", added(of, "thousand_like_share", percent)),
    )


NAME = ("昵称", "Name", lambda row: text_of(row.get("name")))
FOLLOWERS = ("粉丝数", "Followers", metric("followers"))
MARKETS = {
    "xiaohongshu": {
        "name": ("小红书", "RedNote"), "search": "xiaohongshu.pgy.creators.search",
        "columns": (
            NAME, ("小红书号", "RedNote ID", lambda row: text_of(row.get("username"))), FOLLOWERS,
            ("图文报价（元）", "Image note (CNY)", extra("rate_image_note", amount)), ("视频报价（元）", "Video note (CNY)", extra("rate_video_note", amount)),
            ("阅读中位数", "Median reads", extra("median_reads")), ("互动中位数", "Median interactions", extra("median_engagements")),
            ("商业笔记数", "Sponsored notes", extra("sponsored_notes")), ("近 30 天商业笔记", "Sponsored notes, 30 days", extra("sponsored_notes_30d")),
            ("类目", "Category", kinds), ("内容特征", "Style", extra("feature_tags", joined)), ("所在地", "Location", lambda row: text_of(row.get("location"))),
            ("性别", "Gender", gender), ("签约机构", "Agency", extra("agency", text_of)), ("合作过的行业", "Industries", extra("industries", joined)),
            ("获赞与收藏", "Likes and saves", extra("likes_and_favorites")),
            ("主页", "Profile", lambda row: f"https://www.xiaohongshu.com/user/profile/{row['id']}"),
            ("蒲公英页面", "Pugongying page", lambda row: f"https://pgy.xiaohongshu.com/solar/pre-trade/blogger-detail/{row['id']}"),
        ),
        "adds": {
            "audience": ("xiaohongshu.pgy.creators.audience.get", {}, AUDIENCE),
            "everyday": ("xiaohongshu.pgy.creators.metrics", {"window": "30d", "tab": "everyday"}, notes("everyday", "近 30 天日常笔记", "Everyday, 30 days")),
            "sponsored": ("xiaohongshu.pgy.creators.metrics", {"window": "30d", "tab": "sponsored"}, notes("sponsored", "近 30 天合作笔记", "Sponsored, 30 days")),
            "cost": ("xiaohongshu.pgy.creators.costs.metrics", {"tab": "sponsored"}, (
                ("图文预估 CPM（元）", "Image CPM (CNY)", added("cost", "image_cpm", cents)), ("视频预估 CPM（元）", "Video CPM (CNY)", added("cost", "video_cpm", cents)),
                ("图文互动单价（元）", "Image cost per interaction (CNY)", added("cost", "image_cpe", cents)), ("视频互动单价（元）", "Video cost per interaction (CNY)", added("cost", "video_cpe", cents)),
                ("图文阅读单价（元）", "Image cost per read (CNY)", added("cost", "image_read_cost", cents)), ("视频阅读单价（元）", "Video cost per read (CNY)", added("cost", "video_read_cost", cents)),
                ("48 小时回复率（%）", "Replies within 48 hours (%)", added("cost", "invite_reply_rate", percent)), ("近 30 天涨粉（%）", "Follower growth, 30 days (%)", added("cost", "follower_growth", percent)),
                ("近 7 天活跃", "Active in the last 7 days", added("cost", "is_active", yes_no)),
            )),
        },
        "rates": (extra("rate_image_note", amount), extra("rate_video_note", amount)), "seen": extra("median_reads"), "cpm": lambda row: None,
        "figures": ("数据来自达人在小红书蒲公英公开的合作资料。报价单位是人民币元。", "Figures are from creators' public partnership profiles on Xiaohongshu Pugongying. Rates are in Chinese yuan (CNY)."),
    },
    "douyin": {
        "name": ("抖音", "Douyin"), "search": "douyin.xingtu.creators.search",
        "columns": (
            NAME, ("抖音号", "Douyin ID", lambda row: text_of(row.get("username"))), FOLLOWERS,
            ("植入视频报价（元）", "Integrated video (CNY)", extra("rate_integrated", amount)), ("定制视频报价（元）", "Custom video (CNY)", extra("rate_custom", amount)),
            ("预估播放", "Expected views", extra("expected_views")),
            ("植入视频 CPM（元）", "Integrated CPM (CNY)", extra("cpm_integrated", cents)), ("定制视频 CPM（元）", "Custom CPM (CNY)", extra("cpm_custom", cents)),
            ("近 30 天播放中位数", "Median views, 30 days", lambda row: figure(either("views_median_30d", "median_views")(row))),
            ("近 30 天互动率（%）", "Engagement rate, 30 days (%)", lambda row: percent(either("interaction_rate_30d", "engagement_rate")(row))),
            ("近 30 天完播率（%）", "Completion rate, 30 days (%)", lambda row: percent(either("completion_rate_30d", "completion_rate")(row))),
            ("类目", "Category", kinds), ("内容标签", "Labels", extra("content_labels", lambda value: joined(value, 6))), ("所在地", "Location", lambda row: text_of(row.get("location"))),
            ("性别", "Gender", gender), ("带货等级", "E-commerce level", extra("ecommerce_level", text_of)), ("签约机构", "Agency", extra("agency", text_of)),
            ("星图达人编号", "Xingtu ID", lambda row: text_of(row.get("id"))),
            ("星图页面", "Xingtu page", lambda row: f"https://www.xingtu.cn/ad/creator/author-homepage/douyin-video/{row['id']}"),
        ),
        "adds": {
            "audience": ("douyin.xingtu.creators.audience.get", {}, AUDIENCE),
            "recent": ("douyin.xingtu.creators.metrics", {"window": "30d"}, (
                ("近 30 天视频数", "Videos, 30 days", added("recent", "videos")), ("平均点赞", "Average likes", added("recent", "average_likes")),
                ("平均评论", "Average comments", added("recent", "average_comments")), ("平均分享", "Average shares", added("recent", "average_shares")),
                ("植入视频互动单价（元）", "Integrated cost per interaction (CNY)", added("recent", "cpe_integrated", cents)),
                ("定制视频互动单价（元）", "Custom cost per interaction (CNY)", added("recent", "cpe_custom", cents)),
            )),
        },
        "rates": (extra("rate_integrated", amount), extra("rate_custom", amount)),
        "seen": lambda row: next((value for value in (figure(either("views_median_30d", "median_views")(row)), extra("expected_views")(row)) if value is not None), None),
        "cpm": extra("cpm_integrated", cents),
        "figures": ("数据来自达人在巨量星图公开的合作资料。报价单位是人民币元。", "Figures are from creators' public partnership profiles on Douyin Xingtu. Rates are in Chinese yuan (CNY)."),
    },
}
ALIASES = {"xiaohongshu": ("xhs", "rednote", "小红书"), "douyin": ("dy", "抖音"), "links": ("list", "名单"), "words": ("词表",)}


def rate_of(market, row):
    """他收多少：两种报价里先有的那个。"""
    return next((value for value in (rate(row) for rate in MARKETS[market]["rates"]) if value is not None), None)


# ---------- 名单：链接里只取出编号，发出去的只有编号或短链接 ----------

HOSTS = {"xiaohongshu": r"(^|\.)(xiaohongshu|xhslink)\.com$", "douyin": r"(^|\.)(douyin|xingtu)\.(com|cn)$"}
OWN = r"MS4wLjABAAAA[\w-]{20,}"


def name_of(text):
    """一个链接或编号 → (平台, 怎么认, 编号)。profile 是抖音主页，short 是 App 里复制的短链接。认不出返回 None。"""
    if re.fullmatch(r"[0-9a-f]{24}", text):
        return "xiaohongshu", "id", text
    if re.fullmatch(r"[67]\d{18}", text):  # 星图达人编号 19 位；给人看的抖音号短得多
        return "douyin", "id", text
    if re.fullmatch(OWN, text):
        return "douyin", "profile", text
    if not re.search(r"[./]", text):
        return None
    try:
        url = urlsplit(text if re.match(r"https?://", text, re.I) else "https://" + text)
        host = (url.hostname or "").lower()
    except ValueError:
        return None
    market = next((market for market, hosts in HOSTS.items() if re.search(hosts, host)), None)
    if not market:
        return None
    short = re.match(r"/(?:\w/)?[\w-]{5,20}(?=/|$)", url.path) if host in ("v.douyin.com", "xhslink.com") else None
    if short:
        return market, "short", f"https://{host}{short[0]}"
    if market == "xiaohongshu":
        found = re.search(r"/(?:user/profile|blogger-detail)/([0-9a-f]{24})(?:/|$)", url.path)
        return (market, "id", found[1]) if found else None
    own = re.search(rf"/user/({OWN})(?:/|$)", url.path)
    if own:
        return market, "profile", own[1]
    found = re.search(r"/([67]\d{18})(?:/|$)", url.path) if "xingtu" in host else None
    return (market, "id", found[1]) if found else None


def names_in(text):
    """贴进来的一批 → 每位一次，和看着像链接却认不出的。"""
    names, unread = {}, []
    for piece in re.split(r"[\s,，、;；|\"“”<>（）()]+", text):
        if not piece:
            continue
        found = name_of(piece)
        if found:
            names[(found[0], found[2])] = found
        elif re.search(r"[./]\w|\d{6}|^[\w.-]{8,}$", piece, re.A):
            unread.append(piece)
    return list(names.values()), unread


# ---------- 找人、查名单、补数据。只报价时走的是同一段，碰到没取过的就记下要花多少 ----------

class Job:
    def __init__(self, market, params=None, pages=0, names=()):
        self.market, self.params, self.pages, self.names = market, params, pages, list(names)
        self.rows, self.adds = [], {}
        self.left, self.cut, self.refused, self.more, self.why, self.twice = 0, False, "", False, "", 0
        self.waiting, self.unknown, self.unlisted = [], [], []  # 名单里没查到结果的、没有这个人的、不在星图上的
        self.missed, self.none = 0, 0  # 没补上的、平台没有的
        self.turn = threading.Lock()

    def take(self, items):
        with self.turn:
            had = {row["id"] for row in self.rows}
            for item in items:
                if isinstance(item.get("id"), str) and item["id"].strip() and item["id"] not in had:
                    had.add(item["id"])
                    self.rows.append(item)
                else:
                    self.twice += 1


def search(api, job):
    endpoint, cursor = MARKETS[job.market]["search"], None
    job.left = job.pages  # 没走到头，差的就是这几页
    for page in range(1, job.pages + 1):
        try:
            got = api.ask(endpoint, {**job.params, **({"cursor": cursor} if cursor else {})})
        except Unasked:
            return api.want(endpoint, job.left - 1)
        except Later as error:
            job.why = str(error)
            return
        except Cut:
            job.cut = True
            return
        if got["code"] != "ok":
            job.refused = message_of(got)
            return
        job.take(got["data"].get("items") or [])
        cursor = got["page"].get("next_cursor") if got["page"].get("has_more") else None
        job.more, job.left = bool(cursor), job.left - 1 if cursor else 0
        if not api.quoting:
            print(say(f"  第 {page} 页，已找到 {len(job.rows)} 位", f"  page {page}, {len(job.rows)} found"), flush=True)
        if not cursor:
            return


def look_up(api, job):
    """名单里每位各查各的；抖音给了星图编号的，50 位一次。"""
    market = job.market
    numbered = [name for name in job.names if market == "douyin" and name[1] == "id"]
    batches = [numbered[at:at + BATCH] for at in range(0, len(numbered), BATCH)]
    places = {name[2]: n for n, name in enumerate(job.names)}
    found = {}

    def tried(names, work, then=()):
        """then：第一步之后还要问的，只报价时一起算上。"""
        try:
            missing = work()
        except Unasked:
            for endpoint in then:
                api.want(endpoint)
            missing = {name[2]: job.waiting for name in names}
        except Later:
            missing = {name[2]: job.waiting for name in names}
        except Stop:
            with job.turn:
                job.waiting += [name[2] for name in names]
            raise
        with job.turn:
            for id_, where in missing.items():
                where.append(id_)

    def batch(names):
        got = api.ask("douyin.xingtu.creators.get", {"ids": ",".join(name[2] for name in names)})
        items = {item["id"]: item for item in (got.get("data") or {}).get("items") or []}
        found.update({places[name[2]]: items[name[2]] for name in names if name[2] in items})
        return {name[2]: job.unknown for name in names if name[2] not in items}

    def profile(name):
        endpoint = "douyin.users.get" if market == "douyin" else "xiaohongshu.users.get"
        got = api.ask(endpoint, {"url" if name[1] == "short" else "id": name[2]})
        item = (got.get("data") or {}).get("item") or {}
        return str((ext(item).get("uid") if market == "douyin" else item.get("id")) or ""), item.get("name") or ""

    def red(name):
        id_ = name[2] if name[1] == "id" else profile(name)[0]
        got = api.ask("xiaohongshu.pgy.creators.get", {"id": id_}) if id_ else {"code": "not_found"}
        if got["code"] != "ok":
            return {name[2]: job.unknown}
        found[places[name[2]]] = got["data"]["item"]
        return {}

    def by_profile(name):
        """抖音主页只说他是谁；拿名字去星图找，账号编号对得上的才是他。"""
        uid, called = profile(name)
        if not uid or not called:
            return {name[2]: job.unknown}
        try:
            got = api.ask("douyin.xingtu.creators.search", {"query": called})
        except Cut:
            raise Later("cursor") from None
        item = next((item for item in (got.get("data") or {}).get("items") or [] if str(ext(item).get("uid") or "") == uid), None)
        if not item:
            return {name[2]: job.unlisted}
        found[places[name[2]]] = item
        return {}

    jobs = [lambda names=names: tried(names, lambda: batch(names)) for names in batches]
    for name in job.names:
        if market == "xiaohongshu":
            jobs.append(lambda name=name: tried([name], lambda: red(name), [] if name[1] == "id" else ["xiaohongshu.pgy.creators.get"]))
        elif name[1] != "id":
            jobs.append(lambda name=name: tried([name], lambda: by_profile(name), ["douyin.xingtu.creators.search"]))
    if api.quoting:
        for one in jobs:
            one()
    else:
        together(api, jobs)
        with job.turn:  # 停下时还没轮到的
            settled = {*job.waiting, *job.unknown, *job.unlisted, *(job.names[n][2] for n in found)}
            job.waiting += [name[2] for name in job.names if name[2] not in settled]
    job.take([found[n] for n in sorted(found)])


def add(api, job, chosen, of, unknown=0):
    """给选出来的达人各补几样。unknown：只报价时，还不知道是谁的有几位。"""
    adds = MARKETS[job.market]["adds"]

    def one(kind, row):
        endpoint, params, _ = adds[kind]
        try:
            got = api.ask(endpoint, {"id": row["id"], **params})
        except Unasked:
            return
        except Later:
            return
        with job.turn:
            job.adds[(row["id"], kind)] = (got["data"].get("item") or {}) if got["code"] == "ok" else None

    jobs = [lambda kind=kind, row=row: one(kind, row) for row in chosen for kind in of]
    if api.quoting:
        for each in jobs:
            each()
        for kind in of:
            api.want(adds[kind][0], unknown)
        return
    if jobs:
        print(say(f"  给 {len(chosen)} 位补数据…", f"  adding data for {len(chosen)}…"), flush=True)
    together(api, jobs)
    job.missed = sum((row["id"], kind) not in job.adds for row in chosen for kind in of)
    job.none = sum(value is None for value in job.adds.values())


def choose(job, args):
    """取回来以后再筛、再排：只要有报价的，抖音的类目和报价范围，按什么排。"""
    market, rows = job.market, job.rows
    if job.params is not None and market == "douyin":
        if args.category:
            rows = [row for row in rows if any(args.category in kind for kind in [*(row.get("categories") or []), *(row.get("subcategories") or [])])]
        if args.rate_min is not None or args.rate_max is not None:
            fits = lambda rate: rate is not None and (args.rate_min is None or rate >= args.rate_min) and (args.rate_max is None or rate <= args.rate_max)
            rows = [row for row in rows if any(fits(rate(row)) for rate in MARKETS[market]["rates"])]
    if args.only_rated:
        rows = [row for row in rows if rate_of(market, row) is not None]
    by = {"rate": lambda row: rate_of(market, row), "cpm": MARKETS[market]["cpm"], "seen": MARKETS[market]["seen"], "followers": metric("followers")}.get(args.order)
    if by:
        down = args.order in ("seen", "followers")
        rows = sorted(rows, key=lambda row: (by(row) is None, (-by(row) if down else by(row)) if by(row) is not None else 0))
    return rows


def fetch(api, job, args):
    """从头走一遍。返回 (选出来的达人, 其中要补数据的)。"""
    if job.params is not None:
        if api.quoting:
            search(api, job)
        else:
            together(api, [lambda: search(api, job)])
    else:
        look_up(api, job)
    chosen = choose(job, args)
    top = chosen if args.add_top is None else chosen[:args.add_top]
    of = [kind for kind in args.add if kind in MARKETS[job.market]["adds"]]
    if of and api.quoting:
        room = (job.left * PAGE if job.params is not None else len(job.waiting))
        # 还没找完的，补给谁要找完才知道，先按最多的人数算
        add(api, job, top if not room else [], of, 0 if not room else min(len(chosen) + room, args.add_top or 10 ** 9))
    elif of and not api.halt:
        add(api, job, top, of)
    elif of:
        job.missed = len(top) * len(of)
    return chosen


# ---------- 说清楚、存下来 ----------

def shortfall(job):
    """少了什么、为什么。前半是还能补的，后半是平台就这么多。"""
    some = lambda ids: say("、", ", ").join(ids[:5]) + ("…" if len(ids) > 5 else "")
    owed, known = [], []
    if job.refused:
        owed.append(say(f"这组条件查不了：{job.refused}", f"These conditions cannot be searched: {job.refused}"))
    elif job.cut:
        owed.append(say(f"隔了一个多小时，翻页接不上了，还差 {job.left} 页（最多 {job.left * PAGE} 位）。已找到的都在；要后面的，加 --refresh 重新找。",
                        f"More than an hour has passed, so the search cannot go on: {job.left} page(s), up to {job.left * PAGE} creators, are not here. Add --refresh to search anew."))
    elif job.left:
        owed.append(say(f"还差 {job.left} 页（最多 {job.left * PAGE} 位）没查{'：' + job.why if job.why else ''}。", f"{job.left} page(s), up to {job.left * PAGE} creators, not searched yet{': ' + job.why if job.why else ''}."))
    if job.waiting:
        owed.append(say(f"名单里还有 {len(job.waiting)} 位没查：{some(job.waiting)}。", f"{len(job.waiting)} of the list not looked up yet: {some(job.waiting)}."))
    if job.missed:
        owed.append(say(f"还有 {job.missed} 项数据没补上。", f"{job.missed} piece(s) of data not added yet."))
    if job.unknown:
        known.append(say(f"有 {len(job.unknown)} 位没查到，可能没有入驻，或者链接不对：{some(job.unknown)}。", f"{len(job.unknown)} not found; not on the marketplace, or the link is wrong: {some(job.unknown)}."))
    if job.unlisted:
        known.append(say(f"有 {len(job.unlisted)} 个抖音账号在星图上没找到：{some(job.unlisted)}。", f"{len(job.unlisted)} Douyin account(s) not found on Xingtu: {some(job.unlisted)}."))
    if job.none:
        known.append(say(f"有 {job.none} 项平台没有给出数据，表里空着。", f"The platform gives no data for {job.none} of the pieces asked for; they are left blank."))
    return owed, known


def title_of(job, args):
    """条件写成几个词，用在标题和文件名里。"""
    if job.params is None:
        mark = hashlib.sha256(" ".join(sorted(name[2] for name in job.names)).encode()).hexdigest()[:6]
        return [say(f"名单 {len(job.names)} 位", f"list of {len(job.names)}"), mark]
    given = [args.query] if args.query else []
    conditions = XHS_CONDITIONS if job.market == "xiaohongshu" else (*DOUYIN_CONDITIONS, *DOUYIN_AFTER)
    values = {name: getattr(args, name.replace("-", "_")) for name, *_ in conditions}
    tens = lambda value: f"{figure(value / 10000)}万" if not ENGLISH and value >= 10000 and not value % 100 else f"{value}"
    for name, short in RANGES.items():
        low, high = values.pop(f"{name}-min", None), values.pop(f"{name}-max", None)
        if low is not None or high is not None:
            given.append(short[ENGLISH] + say("", " ") + (say(f"{tens(low)}到{tens(high)}", f"{low} to {high}") if None not in (low, high) else say(f"{tens(low)}以上", f"{low} up") if high is None else say(f"{tens(high)}以下", f"up to {high}")))
    given += [value if name in WORDS or name == "sort" else f"{name} {value}" for name, value in values.items() if value is not None]
    if args.only_rated:
        given.append(say("有报价的", "with a rate"))
    return given


def save(api, job, args, chosen):
    market = MARKETS[job.market]
    of = [kind for kind in args.add if kind in market["adds"]]
    columns = [*market["columns"],
               ("平台", "Platform", lambda row: job.market),
               ("原始编号", "Raw creator ID", lambda row: "id:" + row["id"]),
               ("报价单位", "Rate unit", lambda row: "CNY"),
               ("缺失报价", "Missing rates", lambda row: rate_note(job.market, row)),
               ("采集时间", "Fetched", lambda row: fetched(api)), *(column for kind in of for column in market["adds"][kind][2])]
    head = [column[ENGLISH] for column in columns]
    rows = [{**row, "adds": {kind: job.adds.get((row["id"], kind)) for kind in of}} for row in chosen]
    table = [[column[2](row) for column in columns] for row in rows]
    title = title_of(job, args)
    path = args.out / file_name([say("小红书达人", "rednote-creators") if job.market == "xiaohongshu" else say("抖音达人", "douyin-creators"), *title])
    csv_path, md_path = path.with_name(path.name + ".csv"), path.with_name(path.name + ".md")
    write_csv(csv_path, head, table)
    owed, known = shortfall(job)
    names = " · ".join([market["name"][ENGLISH], *(title if job.params is not None else title[:1])])
    write(md_path, "\n".join([f"# {names}", "", markdown(head, table), "", *([" ".join(owed + known), ""] if owed or known else []),
                              market["figures"][ENGLISH] + say("空白为缺失，分平台、分合作形式记录。粉丝画像只看粉丝统计，不用点赞者地域推断。取数时间 ", " Blanks indicate missing data. Keep platforms and formats separate. Use follower statistics for audiences, never liker locations. Fetched ") + fetched(api) + say("。取数工具：DataXAPI，https://dataxapi.com", ". Fetched with DataXAPI, https://dataxapi.com"), ""]))
    return csv_path, md_path


# ---------- 命令行 ----------

def add_conditions(parser, conditions):
    for name, zh, en, kind in conditions:
        more = {"type": number} if kind == "number" else {"choices": kind} if isinstance(kind, tuple) else {}
        parser.add_argument(f"--{name}", help=say(zh, en), **more, **({} if "choices" in more else {"metavar": say("数字", "N") if kind == "number" else say("词", "WORD")}))


def options(argv):
    parser = argparse.ArgumentParser(prog=COMMAND, description=__doc__.replace("python3 influencer_rates.py", COMMAND), formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="xiaohongshu | douyin | links | words")
    adds = {market: tuple(MARKETS[market]["adds"]) for market in MARKETS}
    for name, zh, en in (("xiaohongshu", "按条件找小红书达人", "find RedNote creators"), ("douyin", "按条件找抖音达人", "find Douyin creators"),
                         ("links", "查一批主页链接", "look up a list of links"), ("words", "小红书的类目、所在地等能填哪些词", "the words --category, --location and others take")):
        sub = commands.add_parser(name, aliases=ALIASES[name], help=say(zh, en))
        if name == "words":
            sub.add_argument("which", choices=tuple(WORDS))
            sub.add_argument("--en", action="store_true", help="output in English")
            continue
        if name == "links":
            sub.add_argument("links", nargs="+", help=say("主页链接、App 里复制的短链接，或存着它们的文件", "profile links, short links, or a file of them"))
        elif name == "xiaohongshu":
            sub.add_argument("query", nargs="?", default="", help=say("写什么内容的，如 咖啡。给了别的条件可以不填", "what they write about, in Chinese, such as 咖啡; optional with other conditions"))
            add_conditions(sub, XHS_CONDITIONS)
        else:
            sub.add_argument("query", help=say("昵称里的词，如 美食、母婴、探店", "a word in their name, in Chinese, such as 美食 (food)"))
            add_conditions(sub, (*DOUYIN_CONDITIONS, *DOUYIN_AFTER))
        if name != "links":
            sub.add_argument("--count", type=int, default=40, metavar="N", help=say("找多少位，20 位一页，默认 40", "how many to find, 20 a page; 40 by default"))
        kinds_ = ", ".join(adds[name]) if name in adds else say("小红书 ", "RedNote: ") + ", ".join(adds["xiaohongshu"]) + say("；抖音 ", "; Douyin: ") + ", ".join(adds["douyin"])
        sub.add_argument("--add", default="", metavar="…", help=say(f"每位再补什么，逗号隔开：{kinds_}", f"what to add for each, separated by commas: {kinds_}"))
        sub.add_argument("--add-top", type=int, metavar="N", help=say("只给排在前面的几位补", "add it for the first N only"))
        sub.add_argument("--order", choices=("found", "rate", "seen", "followers", "cpm"), default="found", help=say("表里按什么排：报价从低到高、阅读播放从高到低、粉丝从多到少、CPM 从低到高；默认是平台的顺序", "order of the table: lowest rate, most reads or views, most followers, lowest CPM; by default as found"))
        sub.add_argument("--only-rated", action="store_true", help=say("只要有公开报价的", "only those with a published rate"))
        add_common(sub)
    args = parser.parse_args(argv)
    args.command = next(name for name, others in ALIASES.items() if args.command in (name, *others))
    if args.command == "words":
        return args, parser
    if args.command != "links" and not 1 <= args.count <= 5000:
        parser.error(say("--count 要在 1 到 5000 之间", "--count takes 1 to 5000"))
    if args.add_top is not None and args.add_top < 1:
        parser.error(say("--add-top 至少 1", "--add-top takes 1 or more"))
    args.add = [kind for kind in dict.fromkeys(re.split(r"[,，\s]+", args.add)) if kind]
    takes = adds.get(args.command) or tuple(dict.fromkeys(adds["xiaohongshu"] + adds["douyin"]))
    for kind in args.add:
        if kind not in takes:
            parser.error(say(f"--add 没有 {kind}，可以写：{'、'.join(takes)}", f"--add takes no {kind}; choose from {', '.join(takes)}"))
    if args.command == "xiaohongshu":
        for name, words in WORDS.items():
            value, all_ = getattr(args, name.replace("-", "_")), words.split()
            if value and value not in all_:
                near = difflib.get_close_matches(value, all_, 5, 0.3) or [word for word in all_ if set(word) & set(value)][:5]
                parser.error(say(f"--{name} 没有“{value}”" + (f"，相近的有：{'、'.join(near)}" if near else "") + f"。全部能填的词：{COMMAND} words {name}",
                                 f"--{name} does not take {value}" + (f"; near it: {', '.join(near)}" if near else "") + f". All of them: {COMMAND} words {name}"))
        if not args.query and all(getattr(args, name.replace("-", "_")) is None for name, *_ in XHS_CONDITIONS if name != "sort"):
            parser.error(say("给一个关键词，或至少一个条件", "give a keyword, or at least one condition"))
    for name in ("followers", "rate", "cpm"):
        low, high = getattr(args, f"{name}_min", None), getattr(args, f"{name}_max", None)
        if low is not None and high is not None and low > high:
            parser.error(say(f"--{name}-min 比 --{name}-max 还大", f"--{name}-min is above --{name}-max"))
    return args, parser


def jobs_of(args, parser):
    if args.command != "links":
        conditions = XHS_CONDITIONS if args.command == "xiaohongshu" else DOUYIN_CONDITIONS
        given = {name.replace("-", "_"): getattr(args, name.replace("-", "_")) for name, *_ in conditions}
        params = {name: value for name, value in {"query": args.query, **given}.items() if value not in (None, "")}
        return [Job(args.command, params, -(-args.count // PAGE))]
    pasted = []
    for given in args.links:
        path = Path(given)
        try:
            pasted.append(path.read_text("utf-8-sig") if len(given) < 250 and path.is_file() else given)
        except UnicodeDecodeError:
            parser.error(say(f"{given} 要存成 UTF-8 的文本或 CSV", f"save {given} as UTF-8 text or CSV"))
    names, unread = names_in("\n".join(pasted))
    if unread:
        print(say(f"没认出 {len(unread)} 个，跳过：", f"{len(unread)} not recognised, passed over: ") + say("、", ", ").join(unread[:5]) + ("…" if len(unread) > 5 else ""))
    if not names:
        parser.error(say("没有认出达人链接。小红书主页、蒲公英达人页、抖音主页、星图达人页的链接，和 App 里复制的短链接都行", "no creator's link here; profiles on RedNote and Douyin, creators' pages on Pugongying and Xingtu, and short links are read"))
    return [Job(market, names=[name for name in names if name[0] == market]) for market in MARKETS if any(name[0] == market for name in names)]


# Unit and format are part of a quote's identity, even for the same ID.
FORMATS = {"xiaohongshu": ("rate_image_note", "rate_video_note"), "douyin": ("rate_integrated", "rate_custom")}


def demo_rows(day):
    base = {"sample": "人工离线样例", "id": "00012345678901234567890",
            "observed": f"2026-12-{28+day}T12:00:00+08:00"}
    return [{**base, "platform": "xiaohongshu", "ext": {"rate_image_note": "800" if day == 1 else "850"}},
            {**base, "platform": "douyin", "ext": {"rate_integrated": "1200", "rate_custom": "1600"}}]


def rate_snapshot(records):
    result = {}
    for row in records:
        card = "rates" in row or ("creator_id" in row and "id" not in row)
        market = row["platform"]
        creator = row["creator_id"] if card else row["id"]
        if not isinstance(creator, str) or not creator.strip():
            raise ValueError("请把达人编号存为非空文本")
        at = datetime.fromisoformat(row["observed"].replace("Z", "+00:00"))
        if at.tzinfo is None:
            raise ValueError("采集时间需要时区")
        currency = row["currency"] if card else row.get("currency", "CNY")
        if card:
            if market != "douyin" or not isinstance(currency, str) or not currency.strip() or not isinstance(row["rates"], list):
                raise ValueError("请核对星图报价结构与币种")
            quotes = {}
            for rate in row["rates"]:
                name = rate["name"]
                if not name or name in quotes:
                    raise ValueError("请核对报价卡中的合作形式")
                quotes[name] = rate.get("amount") if rate.get("settlement") == "固定价格" else None
        else:
            if currency != "CNY":
                raise ValueError("达人档案报价仅支持 CNY")
            quotes = {name: ext(row).get(name) for name in FORMATS[market]}
        unit = row.get("unit", "元" if currency == "CNY" else currency)
        item = {**row, "currency": currency, "unit": unit, "missing": []}
        item.pop("change", None)
        fixed = {}
        for name, value in quotes.items():
            if amount(value) is None:
                item["missing"].append(name)
            else:
                fixed[name] = Decimal(str(value))
        key = (market, creator)
        if key in result and result[key][0] != item:
            raise ValueError("同平台同编号存在不同记录，请先核对")
        result[key] = item, at, fixed
    return result


def replay(rows, prior=None):
    previous = rate_snapshot(prior or [])
    result = []
    for key, (item, at, fixed) in rate_snapshot(rows).items():
        if key in previous:
            old, before, prices = previous[key]
            if before < at and item["currency"] == old["currency"] and item["unit"] and item["unit"] == old["unit"]:
                for name, price in fixed.items():
                    if name in prices:
                        item.setdefault("change", {})[name] = str(price - prices[name])
        result.append(item)
    return result


def rate_note(market, row):
    labels = (("图文", "image note"), ("视频", "video note")) if market == "xiaohongshu" else (("植入", "integrated"), ("定制", "custom"))
    missing = [label[ENGLISH] for label, rate in zip(labels, MARKETS[market]["rates"]) if rate(row) is None]
    return say("未提供", "Missing ") + " / ".join(missing) if missing else None


def offline(argv):
    parser = argparse.ArgumentParser(description="人工离线样例或本地 JSON 行数组，不发请求")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--demo-day", type=int, choices=(1, 2))
    choice.add_argument("--snapshot", type=Path)
    parser.add_argument("--previous", type=Path, help="上一次输出的 JSON")
    args = parser.parse_args(argv)
    try:
        rows = json.loads(args.snapshot.read_text("utf-8-sig")) if args.snapshot else demo_rows(args.demo_day or 1)
        prior = json.loads(args.previous.read_text("utf-8-sig")) if args.previous else None
        report = replay(rows, prior)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    global ENGLISH
    argv = sys.argv[1:] if argv is None else argv
    ENGLISH = "--en" in argv
    if not argv or any(a.split("=")[0] in ("--demo-day", "--snapshot", "--previous") for a in argv):
        return offline(argv)
    ready()
    args, parser = options(argv)
    if args.command == "words":
        print(say("、", ", ").join(WORDS[args.which].split()))
        return 0
    jobs = jobs_of(args, parser)
    api = Api(find_key(), Store(args.out, args.refresh))
    try:
        api.read(NAMES)
        for job in jobs:  # 先只读本地有的，把最多花多少算出来
            fetch(api, Job(job.market, job.params, job.pages, job.names), args)
        print(say("要做的：", "To do:"))
        code = agreed(api, NAMES, args.max_spend, args.yes)
        if code is not None:
            return code
        api.quoting = False
        result = 0
        for job in jobs:
            chosen = fetch(api, job, args)
            owed, known = shortfall(job)
            rated = sum(rate_of(job.market, row) is not None for row in chosen)
            print(say(f"\n{MARKETS[job.market]['name'][0]}：找到 {len(job.rows)} 位" + (f"（翻页里重复的 {job.twice} 位只算一次）" if job.twice else "") + (f"，符合条件的 {len(chosen)} 位" if len(chosen) != len(job.rows) else "") + f"，其中 {rated} 位有报价。",
                      f"\n{MARKETS[job.market]['name'][1]}: {len(job.rows)} found" + (f" ({job.twice} came up twice)" if job.twice else "") + (f", {len(chosen)} of them fit" if len(chosen) != len(job.rows) else "") + f", {rated} with a published rate."))
            for note in owed + known:
                print("  " + note)
            if job.more and not job.left:
                print(say("  后面还有更多，加大 --count 再跑，前面的不重复收费。", "  There are more: raise --count and run again; what is here is not paid for twice."))
            if chosen:
                print("  " + say("存到 ", "Saved to ") + say(" 和 ", " and ").join(map(str, save(api, job, args, chosen))))
            elif not owed:
                print(say("  没有可存的。放宽条件，或者换一个词再试。", "  Nothing to save. Widen the conditions or try another word."))
            result = result or (1 if owed or (not chosen and job.names) else 0)
        closing(api)
        return 1 if api.halt else result
    except (Stop, KeyboardInterrupt) as error:
        print(str(error) or say("中途被停了", "interrupted"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
