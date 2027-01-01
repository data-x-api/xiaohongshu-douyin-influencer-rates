#!/usr/bin/env python3
"""本机测试，不连外网、不花钱：python3 test_influencer_rates.py"""
import contextlib
import csv
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import influencer_rates as app  # noqa: E402

REAL_SLEEP = time.sleep


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Service(BaseHTTPRequestHandler):
    """本机的替身接口：按编号记账，同一个编号只扣一次。"""
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, body, status=200, headers=()):
        data = json.dumps(body).encode()
        self.send_response(status)
        for name, value in (("Content-Length", str(len(data))), *headers):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        desk, url = self.server, urlsplit(self.path)
        path, query = url.path.replace("/v1/", "", 1), dict(parse_qsl(url.query))
        if path.startswith("catalog/capabilities/"):
            if self.headers.get("Authorization"):
                desk.leaks.append(path)
            endpoint = path.rsplit("/", 1)[1]
            return self.reply({"code": "ok", "data": {"capability": {"pricing": {"price": desk.price(endpoint)}, "page": {"typical": desk.pages.get(endpoint)}}}})
        if path == "account":
            return self.reply({"code": "ok", "data": {"balance": "5", "rate": {"per_minute": 60000, "concurrent": 5}}})
        if path == "calls":
            return self.reply({"code": "ok", "data": {"charged": desk.ledger.get(query["idempotency_key"], (None, "0"))[1]}})
        endpoint, token = path.replace("/", "."), self.headers["Idempotency-Key"]
        query.pop("view")
        with desk.turn:
            desk.asked.append((endpoint, query))
            how = desk.next(endpoint, query)
        if how == "redirect":
            return self.reply({}, 302, [("Location", desk.elsewhere)])
        if how == "busy":
            return self.reply({"code": "upstream_busy", "message": "Busy.", "message_zh": "忙。", "charged": False, "retry": "yes", "retry_after_seconds": 1}, 503)
        if how == "expired":
            return self.reply({"code": "cursor_expired", "charged": False, "retry": "no"}, 400)
        with desk.turn:
            again = token in desk.ledger
            if not again:
                desk.ledger[token] = (desk.answer(endpoint, query), desk.price(endpoint))
        answer, cost = desk.ledger[token]
        if how == "drop":  # 扣了钱，回答没送到
            self.close_connection = True
            return self.connection.close()
        if answer is None:
            return self.reply({"code": "not_found", "message": "Not there.", "message_zh": "没有。", "charged": False, "retry": "no"}, 404)
        self.reply({"code": "ok", **answer, "meta": {"billing": {"amount": "0" if again else cost}, "replayed": again}})


class Desk(ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 128  # 默认只排 5 个，电脑忙时连接会被拒

    def handle_error(self, *_):
        pass

    def __init__(self, answer, pages, price):
        super().__init__(("127.0.0.1", 0), Service)
        self.answer, self.pages, self.price = answer, pages, price
        self.turn, self.ledger, self.asked, self.leaks, self.how, self.elsewhere = threading.Lock(), {}, [], [], [], ""
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()

    def next(self, endpoint, query):
        """how：[(接口里有的字, 第几次起, 几次, 怎么坏)]"""
        for n, (part, skip, times, how) in enumerate(self.how):
            if part in endpoint:
                self.how[n] = (part, max(0, skip - 1), times if skip else times - 1, how)
                if not skip and times > 0:
                    return how
        return ""

    def bill(self):
        return round(sum(float(cost) for answer, cost in self.ledger.values() if answer is not None), 6)


class Base(unittest.TestCase):
    def setUp(self):
        self.desk = Desk(self.answer, self.PAGES, self.price)
        self.addCleanup(self.desk.server_close)
        self.addCleanup(self.desk.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        before = os.getcwd()
        os.chdir(self.home)
        self.addCleanup(os.chdir, before)
        for patch in (mock.patch.object(app, "BASE", f"http://127.0.0.1:{self.desk.server_port}/v1/"), mock.patch.object(app.time, "sleep", lambda s: REAL_SLEEP(min(s, 0.002))),
                      mock.patch.dict(os.environ, {"DATAXAPI_API_KEY": "test-key", "DATAXAPI_CONFIG": str(self.home / "none.json")})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_tool(self, *args, code=0, out=None):
        out = out or io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                got = app.main(list(args))
            except SystemExit as stop:
                got = stop.code
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def table(self, pattern="*.csv"):
        found = sorted((self.home / "out").glob(pattern))
        self.assertTrue(found, pattern)
        with found[-1].open(encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))

RED, DY = "5c0017ef6b58b740c92463%02x", "67475890978726871%02d"
OWN = "MS4wLjABAAAAuqbyTr5pBWZun_Ag8I5wEs8F1c6stGvEvUOpu_SxFQY"


class Tool(Base):
    PAGES = {"xiaohongshu.pgy.creators.search": 20, "douyin.xingtu.creators.search": 20}

    def price(self, endpoint):
        return "0.04" if ".pgy." in endpoint else "0.02" if endpoint.startswith("xiaohongshu") else "0.002" if endpoint == "douyin.users.get" else "0.004"

    def answer(self, endpoint, query):
        if endpoint.endswith("creators.search"):
            red = endpoint.startswith("xiaohongshu")
            at = int(query.get("cursor", 0))
            items = [{"id": (RED if red else DY) % n, "name": "=1+1" if n == 1 else f"达人{n}", "categories": ["美食" if n % 2 else "母婴"], "metrics": {"followers": 1000 * n},
                      "ext": {"rate_image_note": str(100 * n), "median_reads": 10 * n} if red else {"uid": str(n), "rate_integrated": None if n % 5 == 0 else str(100 * n), "cpm_integrated": 1.005}} for n in range(at, at + 20)]
            return {"data": {"items": items}, "page": {"has_more": at < 60, "next_cursor": str(at + 19)}}  # 每页头一位是上一页的末一位
        if endpoint == "douyin.users.get":
            return {"data": {"item": {"name": "达人7", "ext": {"uid": "7" if query["id"] == OWN else "404"}}}}
        if endpoint == "douyin.xingtu.creators.get":
            return {"data": {"items": [{"id": id_, "name": "某人", "ext": {}} for id_ in query["ids"].split(",") if id_ != DY % 99]}}
        if endpoint == "xiaohongshu.users.get":
            return {"data": {"item": {"id": RED % 9}}}
        if endpoint == "xiaohongshu.pgy.creators.get":
            return {"data": {"item": {"id": query["id"], "name": "某人", "ext": {}}}}
        if endpoint.endswith("audience.get"):
            return None if query["id"] == RED % 2 else {"data": {"item": {"gender": [{"name": "female", "share": 0.8125}], "age": [{"name": "18-24", "share": 0.5}, {"name": "<18", "share": 0.1}]}}}
        return {"data": {"item": {"notes": 9, "engagement_rate": 0.12345}}}

    def test_quote_spends_nothing(self):
        said = self.run_tool("xiaohongshu", "咖啡", "--add", "audience", "--add-top", "3")
        self.assertIn("这次最多 $0.20", said)
        self.assertIn("加 --yes", said)
        self.assertEqual((self.desk.asked, self.desk.leaks, os.listdir(self.home)), ([], [], []))
        with mock.patch.dict(os.environ, {"DATAXAPI_API_KEY": ""}):
            self.assertIn("还没有 Key", self.run_tool("xiaohongshu", "咖啡"))
            self.run_tool("xiaohongshu", "咖啡", "--yes", code=1)

    def test_asks_in_a_terminal(self):
        with mock.patch.object(app.sys, "stdin", mock.Mock(isatty=lambda: True)):
            with mock.patch("builtins.input", lambda _: ""):
                self.assertIn("没有开始", self.run_tool("douyin", "美食", out=Terminal()))
            self.assertEqual(self.desk.asked, [])
            with mock.patch("builtins.input", lambda _: "y"):
                self.run_tool("douyin", "美食", out=Terminal())
        self.assertEqual(self.desk.bill(), 0.008)

    def test_find_add_and_save(self):
        said = self.run_tool("xiaohongshu", "咖啡", "--followers-min", "1.5万", "--rate-max", "8,000", "--category", "护肤", "--add", "audience,everyday", "--add-top", "3", "--yes")
        self.assertEqual(self.desk.asked[0][1], {"query": "咖啡", "followers_min": "15000", "rate_max": "8000", "category": "护肤"})
        self.assertIn("找到 39 位（翻页里重复的 1 位只算一次）", said)
        self.assertIn("有 1 项平台没有给出数据", said)
        rows = self.table("小红书达人-咖啡-粉丝1.5万以上-报价8000以下-护肤.csv")
        self.assertEqual((len(rows), rows[1]["昵称"], rows[3]["图文报价（元）"]), (39, "'=1+1", "300"))
        self.assertEqual((rows[0]["女粉占比（%）"], rows[0]["粉丝年龄分布"], rows[0]["近 30 天日常笔记互动率（%）"], rows[2]["女粉占比（%）"], rows[3]["近 30 天日常笔记数"]), ("81.3", "<18 10%、18-24 50%", "12.35", "", ""))
        self.assertEqual(round(self.desk.bill() + 0, 6), 0.28)
        self.assertIn("| 达人0 |", next((self.home / "out").glob("*.md")).read_text("utf-8"))
        self.assertIn("这次不花钱", self.run_tool("xiaohongshu", "咖啡", "--followers-min", "15000", "--rate-max", "8000", "--category", "护肤", "--add", "audience,everyday", "--add-top", "3"))
        self.assertNotIn(b"test-key", (self.home / "out" / ".progress.sqlite3").read_bytes())

    def test_douyin_is_sifted_here(self):
        self.run_tool("douyin", "美食", "--category", "美食", "--rate-min", "500", "--rate-max", "1500", "--order", "followers", "--yes")
        self.assertEqual(self.desk.asked[0][1], {"query": "美食"})
        rows = self.table()
        self.assertEqual([row["植入视频报价（元）"] for row in rows], ["1300", "1100", "900", "700"])
        self.assertEqual(rows[0]["植入视频 CPM（元）"], "1.01")

    def test_going_on_pays_only_for_what_is_missing(self):
        said = self.run_tool("douyin", "美食", "--count", "60", "--max-spend", "0.008", "--yes", code=1)
        self.assertIn("还差 1 页", said)
        self.assertEqual((len(self.table()), self.desk.bill()), (39, 0.008))
        self.assertIn("这次最多 $0.004", self.run_tool("douyin", "美食", "--count", "60"))
        self.run_tool("douyin", "美食", "--count", "60", "--yes")
        self.assertEqual((len(self.table()), self.desk.bill()), (58, 0.012))

    def test_a_lost_answer_is_not_paid_for_twice(self):
        self.desk.how = [("search", 1, 1, "drop")]
        said = self.run_tool("douyin", "美食", "--yes")
        self.assertEqual((len(self.desk.asked), self.desk.bill()), (3, 0.008))
        self.assertIn("这次扣费 $0.008", said)

    def test_a_lost_answer_is_fetched_by_the_next_run(self):
        self.desk.how = [("search", 1, 3, "drop")]
        said = self.run_tool("douyin", "美食", "--yes", code=1)
        self.assertIn("含 1 个没等到回答的", said)
        said = self.run_tool("douyin", "美食", "--yes")
        self.assertIn("这次扣费 $0.00，另取回上次断开前已扣 $0.004 的结果；这个文件夹一共 $0.008", said)
        self.assertEqual(self.desk.bill(), 0.008)

    def test_stopped_by_hand(self):
        def stop(job, items, real=app.Job.take):
            real(job, items)
            raise app.Stop("test")
        with mock.patch.object(app.Job, "take", stop):
            self.assertIn("还差 2 页", self.run_tool("douyin", "美食", "--yes", code=1))
        self.run_tool("douyin", "美食", "--yes")
        self.assertEqual(self.desk.bill(), 0.008)

    def test_busy_then_there(self):
        self.desk.how = [("audience", 0, 6, "busy")]
        said = self.run_tool("links", f"{RED % 1},{RED % 3}", "--add", "audience", "--yes", code=1)
        self.assertIn("还有", said)
        self.run_tool("links", f"{RED % 1},{RED % 3}", "--add", "audience", "--yes")
        self.assertEqual(self.desk.bill(), 0.16)

    def test_cursor_gone(self):
        self.desk.how = [("search", 1, 9, "expired")]
        self.assertIn("翻页接不上了，还差 1 页", self.run_tool("douyin", "美食", "--yes", code=1))
        self.desk.how = []
        self.assertIn("找到 39 位", self.run_tool("douyin", "美食", "--refresh", "--yes"))
        self.assertEqual(self.desk.bill(), 0.012)

    def test_key_does_not_follow_a_redirect(self):
        with Desk(self.answer, self.PAGES, self.price) as other:
            self.desk.elsewhere = f"http://127.0.0.1:{other.server_port}/v1/x"
            self.desk.how = [("search", 0, 99, "redirect")]
            self.run_tool("douyin", "美食", "--yes", code=1)
            self.assertEqual((other.asked, other.leaks), ([], []))

    def test_a_list_of_links(self):
        (self.home / "名单.txt").write_text("\n".join([
            f"1、小王 https://www.xiaohongshu.com/user/profile/{RED % 1}?xsec_token=x", RED % 1, "http://xhslink.com/m/5Ab9cDe", f"{DY % 7},{DY % 99}",
            f"https://www.douyin.com/user/{OWN}?from=x", f"https://www.douyin.com/user/{OWN[:-1]}Z", "https://www.douyin.com/video/7694940173372575014"]), "utf-8")
        self.assertIn("这次最多 $0.116", self.run_tool("links", "名单.txt"))
        said = self.run_tool("links", "名单.txt", "--yes")
        for words in ("没认出 1 个", "有 1 位没查到", "有 1 个抖音账号在星图上没找到"):
            self.assertIn(words, said)
        self.assertEqual([len(self.table("小红书*.csv")), len(self.table("抖音*.csv"))], [2, 1])
        self.assertEqual(self.desk.bill(), 0.112)  # 两个主页同名，同一次搜索只问一遍

    def test_links_are_read(self):
        for text, name in ((f"https://pgy.xiaohongshu.com/solar/pre-trade/blogger-detail/{RED % 1}?a=1", ("xiaohongshu", "id", RED % 1)), (f"https://evil.example/user/profile/{RED % 1}", None),
                           (f"https://xiaohongshu.com.evil.example/user/profile/{RED % 1}", None), ("https://v.douyin.com/iRNBho5Y/", ("douyin", "short", "https://v.douyin.com/iRNBho5Y")),
                           (f"https://www.xingtu.cn/ad/creator/author-homepage/douyin-video/{DY % 7}?x=1", ("douyin", "id", DY % 7)), ("898879350", None)):
            self.assertEqual(app.name_of(text), name, text)

    def test_wrong_words(self):
        self.assertIn("护肤", self.run_tool("xiaohongshu", "--category", "护", code=2))
        self.assertIn("护肤", self.run_tool("words", "category"))
        for args in (("xiaohongshu",), ("douyin", "美食", "--count", "0"), ("douyin", "美食", "--rate-min", "9", "--rate-max", "1"), ("douyin", "美食", "--add", "cost"), ("links", "hello"), ("douyin", "美食", "--followers-min", "很多")):
            self.run_tool(*args, code=2)

    def test_english(self):
        said = self.run_tool("xiaohongshu", "咖啡", "--en", "--yes")
        self.assertNotRegex(re.sub("咖啡|达人", "", said), r"[\u3400-\u9fff]")
        self.assertEqual(self.table("rednote-creators-咖啡.csv")[3]["Image note (CNY)"], "300")


class ArchivedRates(unittest.TestCase):
    def test_default_offline_and_previous_file(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(app, "http", side_effect=AssertionError("offline")):
            def run(args):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(app.main(args), 0)
                return json.loads(output.getvalue())

            first = run([])
            self.assertNotIn("change", first[0])
            path = Path(folder) / "first.json"
            path.write_text(json.dumps(first))
            second = run(["--demo-day", "2", "--previous", str(path)])
            self.assertIn("change", second[0])
            self.assertEqual(run(["--snapshot", str(path)]), first)

    def test_real_xingtu_card_round_trip_and_settlement(self):
        # The standalone example repository has no monorepo sample library.
        samples = Path(__file__).resolve().parent / "../../../samples"
        sample = samples / "douyin.xingtu.creators.rates.get/_example/normal.json"
        card = json.loads(sample.read_text())["saved"]["items"][0] if samples.is_dir() else {
            "creator_id": "00012345678901234567890", "currency": "CNY", "rates": [
                {"name": "植入视频", "amount": "400000", "settlement": "固定价格", "open": True},
                {"name": "定制视频", "amount": "500000", "settlement": "固定价格", "open": True},
                {"name": "按自然播放量结算", "amount": None, "settlement": "按自然播放量结算", "open": False}]}
        row = {**card, "platform": "douyin", "observed": "2026-12-29T12:00:00+08:00"}
        first = app.replay([row])
        self.assertEqual(first[0]["creator_id"], card["creator_id"])
        self.assertEqual(first[0]["rates"], card["rates"])
        self.assertEqual((first[0]["currency"], first[0]["unit"]), ("CNY", "元"))
        self.assertEqual(first[0]["missing"], ["按自然播放量结算"])
        rates = [{**rate} for rate in reversed(card["rates"])]
        rates[-1]["amount"] = "400050"
        rates[-3]["amount"] = "200"
        later = {**row, "observed": "2026-12-29T04:00:01Z", "rates": rates}
        item = app.replay([later], first)[0]
        self.assertEqual(item["rates"], rates)
        self.assertEqual(item["change"]["植入视频"], "50")
        self.assertEqual(item["change"]["定制视频"], "0")
        self.assertNotIn("按自然播放量结算", item["change"])
        for change in ({"currency": "USD"}, {"unit": "分"}, {"creator_id": "001"}):
            self.assertNotIn("change", app.replay([{**later, **change}], first)[0])
        for edit in ({"settlement": "按自然播放量结算"}, {"amount": None}, {"name": "新形式"}):
            replacement = {**later, "rates": [{**rates[-1], **edit}]}
            self.assertNotIn("change", app.replay([replacement], first)[0])

    def test_compare_by_market_id_and_format(self):
        xhs, dy = app.demo_rows(1)
        first = app.replay([xhs, xhs, dy])
        self.assertEqual(len(first), 2)
        self.assertEqual(first[0]["missing"], ["rate_video_note"])
        self.assertEqual(first[0]["id"], "00012345678901234567890")
        second = app.replay(app.demo_rows(2), first)
        self.assertEqual(second[0]["change"], {"rate_image_note": "50"})
        self.assertEqual(second[1]["change"], {"rate_integrated": "0", "rate_custom": "0"})
        self.assertEqual(second[1]["currency"], "CNY")
        self.assertNotIn("change", app.replay([{**xhs, "observed": "2026-12-29T04:00:00Z"}], first)[0])
        self.assertNotIn("change", app.replay([app.demo_rows(2)[0]], [first[1]])[0])
        self.assertIsNone(app.amount("10w+"))
        self.assertIsNone(app.amount("NaN"))
        with self.assertRaises(ValueError):
            app.replay([{**xhs, "currency": "USD"}])
        with self.assertRaises(ValueError):
            app.replay([xhs, {**xhs, "ext": {}}])


if __name__ == "__main__":
    unittest.main()
