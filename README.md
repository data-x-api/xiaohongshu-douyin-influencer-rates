# 小红书、抖音达人报价怎么批量查？按类目、粉丝数和报价找达人，一条命令导出 CSV

按关键词、类目、粉丝数、报价找小红书（蒲公英）和抖音（星图）达人，或贴一份主页链接名单，存成 Excel 能直接打开的 CSV：每位一行，报价、阅读或播放中位数、CPM、所在地都在里面，还能补粉丝画像。**不用登录蒲公英或星图，不用 Cookie**。找 40 位抖音达人 $0.008，40 位小红书达人 $0.08，失败不收费。

**Find RedNote (Xiaohongshu) and Douyin influencers with their published rates, and export them to CSV.** No login to the platforms' creator marketplaces; 40 Douyin creators cost $0.008, 40 RedNote creators $0.08. [English guide](#english)

[注册领 Key，送 $0.10 试用，不用绑卡](https://dataxapi.com/zh/signin/?button=gh-xiaohongshu-douyin-influencer-rates) · [能按什么找](#能按什么找) · [多少钱](#多少钱) · [English](#english)

## 跑出来是这样

2026-12-25 真跑：昵称里有“美食”、粉丝 10 万以上的抖音达人，要 100 位。

```text
$ python3 influencer_rates.py douyin 美食 --followers-min 10万 --count 100 --yes
要做的：
  抖音找达人，一次 20 位：最多 5 次 × $0.004
这次最多 $0.02，失败不收费。
…
抖音：找到 100 位，其中 69 位有报价。
这次扣费 $0.02；这个文件夹一共 $0.02。
```

用了约 16 秒。粉丝最多的 5 位有报价的，昵称隐去，只列几列：

| 粉丝数 | 植入视频报价（元） | 定制视频报价（元） | 预估播放 | 植入 CPM（元） | 近 30 天播放中位数 | 类目 |
|---:|---:|---:|---:|---:|---:|---|
| 25,958,441 | 195,000 | 195,000 | 9,281,178 | 21.01 | 10,103,501 | 美食、美食教程 |
| 23,086,515 | 15,600 | 16,500 | 4,876,436 | 3.2 | 3,327,673 | 美食、美食教程 |
| 19,128,479 | 60,000 | 100,000 | 180,213 | 332.94 | 126,951 | 美食、美食教程 |
| 6,659,650 | 22,000 |  | 6,164 | 3569.11 | 3,914 | 生活家居、生活技巧 |
| 6,350,368 | 103,700 | 103,700 | 161,560 | 641.87 |  | 美食、美食教程 |

同一天找小红书：写咖啡、粉丝 1 万以上、图文报价 8,000 元以内，取 2 页，前 3 位补粉丝画像，一共 33 位，$0.20。前 3 位：

| 粉丝数 | 图文报价（元） | 视频报价（元） | 阅读中位数 | 互动中位数 | 女粉占比 | 占比最高的年龄段 | 所在地 |
|---:|---:|---:|---:|---:|---:|---|---|
| 30,615 | 2,000 | 3,000 | 1,639 | 229 | 86.8% | 25-34 | 北京 |
| 47,327 | 2,500 | 3,000 | 4,754 | 330 | 86.8% | 18 岁以下 | 杭州 |
| 13,972 | 1,900 | 2,998 | 1,847 | 282 | 78.2% | 25-34 | 宁波 |

## 三步跑起来

**让 AI 替你跑**（Claude Code、Codex、WorkBuddy 都行），把这句话发给它，方括号里换成你的：

> 把 https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates 下载到我的用户目录，读它的 README。帮我找［小红书／抖音］写［咖啡］的达人，粉丝［1 万以上］，报价［8,000 元以内］，要［40］位。先不加 `--yes` 跑一次，告诉我最多花多少，我同意了再加上。跑完按报价从低到高给我看表。

**自己跑**，Python 3.9 以上，不用装别的包（Windows 把 `python3` 换成 `py`，`cp` 换成 `copy`）：

```bash
git clone https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates && cd xiaohongshu-douyin-influencer-rates
cp .env.example .env                     # 填 Key：https://dataxapi.com/zh/signin/?button=gh-xiaohongshu-douyin-influencer-rates
python3 influencer_rates.py xiaohongshu 咖啡 --followers-min 1万 --rate-max 8000
```

不想下载代码，装了 [uv](https://docs.astral.sh/uv/) 的直接 `uvx --from https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates/archive/refs/heads/main.tar.gz xiaohongshu-douyin-influencer-rates douyin 美食 --followers-min 10万`，也可以 `pipx install https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates/archive/refs/heads/main.tar.gz`，参数都一样，`.env` 和结果都在当前文件夹。

每次都先写明最多花多少，输入 `y` 才开始；交给 AI 或定时任务跑的，看过报价再加 `--yes`。

## 能按什么找

```bash
# 小红书：类目、所在地、粉丝画像，按报价从低到高看
python3 influencer_rates.py xiaohongshu --category 护肤 --location 杭州 --audience-age 25_34 --order rate

# 小红书：只要合作笔记阅读中位数 5,000 以上的，给前 10 位补粉丝画像和 CPM
python3 influencer_rates.py xiaohongshu 露营 --sponsored-median-reads-min 5000 --add audience,cost --add-top 10

# 抖音：粉丝 10 万到 50 万，CPM 100 元以内
python3 influencer_rates.py douyin 健身 --followers-min 10万 --followers-max 50万 --cpm-max 100

# 手里有名单：小红书和抖音的主页链接混着写在一个文件里，一行一个
python3 influencer_rates.py links 名单.txt --add audience

# 类目、内容特征、人设、所在地有哪些词可以填（不花钱）
python3 influencer_rates.py words category
```

| | 小红书 | 抖音 |
|---|---|---|
| 关键词 | 写什么内容的 | 昵称里有的字，或抖音号 |
| 粉丝数、CPM | 有 | 有 |
| 报价、类目 | 有 | 取回后在你电脑上筛，所以找到的会比 `--count` 少 |
| 阅读、互动中位数，所在地，内容特征，人设 | 有 | |
| 粉丝性别、粉丝年龄、合作过的行业、去掉低活跃和掉粉的 | 有 | |
| 达人性别 | 有 | 有 |

数字可以写 `10万`、`1.2w`、`50k`。表里先按平台的顺序排，`--order` 可以改成报价从低到高（`rate`）、阅读播放从高到低（`seen`）、粉丝从多到少（`followers`）、CPM 从低到高（`cpm`）。只要有公开报价的，加 `--only-rated`。

名单认得的链接：小红书主页、蒲公英达人页、抖音主页、星图达人页，还有 App 里复制的短链接。

## 多少钱

2026-12-25 的价格，每次运行时从[线上目录](https://dataxapi.com/zh/pricing/?ref=gh-xiaohongshu-douyin-influencer-rates)读现价。

| 做什么 | 小红书 | 抖音 |
|---|---:|---:|
| 按条件找，一页 20 位 | $0.04 | $0.004 |
| 按名单查，一位 | $0.04 | 主页链接最多 $0.006；星图编号 50 位 $0.004 |
| 补粉丝画像（`audience`），一位 | $0.04 | $0.004 |
| 补近 30 天数据，一位 | 日常笔记（`everyday`）$0.04，合作笔记（`sponsored`）$0.04 | $0.004（`recent`） |
| 补合作成本，CPM 和互动单价（`cost`），一位 | $0.04 | 找到时就有 CPM |

- 开跑前写着最多多少钱，扣到这个数就停；`--max-spend` 可以压得更低。
- 断了用同一条命令再跑：取过的不再花钱，没等到回答的请求用原来的编号去取回，不会扣两次。
- 没取全的，写明停在哪、差几页，退出码是 1，定时任务能看出来。
- Key 只发给 `api.dataxapi.com`。

## 出来的文件

都在 `out/`（用 `--out` 换），一次查询一张 `.csv`，另有一份同样内容的 `.md` 方便直接交给 AI。文件名写着条件，比如 `小红书达人-咖啡-粉丝1万以上-报价8000以下.csv`。

- **小红书**：昵称、小红书号、粉丝数、图文报价、视频报价、阅读和互动中位数、商业笔记数、类目、所在地、签约机构、主页和蒲公英页面。
- **抖音**：昵称、粉丝数、植入和定制视频报价、预估播放、CPM、近 30 天播放中位数、互动率、完播率、类目、所在地、带货等级、星图页面。
- **补的粉丝画像**：女粉占比、占比最高的年龄段、年龄分布、省份和城市前五、兴趣前五。
- 平台没给的留空，不写 0。报价单位是元。

## 常见问题

**怎么查小红书博主报价？** 有链接就 `links 主页链接`，一位 $0.04，图文和视频报价都在表里。没有名单就按类目和粉丝数找。

**没有报价的是怎么回事？** 他没有在蒲公英或星图公开报价。只想看有报价的，加 `--only-rated`。

**报价是真实成交价吗？** 是达人在蒲公英、星图上公开的合作报价，成交价要和达人谈。

**不想用命令行？** 同样的条件有[浏览器插件](https://github.com/data-x-api/influencer-rates-extension)，填表就行，也有[介绍页](https://dataxapi.com/zh/tools/china-influencer-rates/?ref=gh-xiaohongshu-douyin-influencer-rates)。

**想写进自己的代码？** 小红书的每个蒲公英接口怎么调，看 [pugongying-api](https://github.com/data-x-api/pugongying-api)；抖音看[星图接口](https://dataxapi.com/zh/apis/douyin/xingtu/?ref=gh-xiaohongshu-douyin-influencer-rates)。

**要达人发过的作品和评论？** 用 [social-media-export](https://github.com/data-x-api/social-media-export)。

## English

Search RedNote (Xiaohongshu) and Douyin creators by keyword, category, followers and rate, or look up a list of profile links. You get one CSV, a creator a row: what they charge, their median reads or views, CPM and location, with a link to the profile. Add audience data for the few you like.

One Python file, 3.9+, standard library only. You don't sign in to Pugongying or Xingtu, the platforms' creator marketplaces. Data comes from [DataXAPI](https://dataxapi.com/?ref=gh-xiaohongshu-douyin-influencer-rates), paid per call; failed calls are not charged.

```bash
git clone https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates && cd xiaohongshu-douyin-influencer-rates
cp .env.example .env     # your key: https://dataxapi.com/signin/?button=gh-xiaohongshu-douyin-influencer-rates
python3 influencer_rates.py douyin 美食 --followers-min 100k --en
python3 influencer_rates.py xiaohongshu 咖啡 --followers-min 10k --rate-max 8000 --en
python3 influencer_rates.py links list.txt --add audience --en
```

No code to download with [uv](https://docs.astral.sh/uv/): `uvx --from https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates/archive/refs/heads/main.tar.gz xiaohongshu-douyin-influencer-rates douyin 美食 --en`, or `pipx install https://github.com/data-x-api/xiaohongshu-douyin-influencer-rates/archive/refs/heads/main.tar.gz`.

- **It quotes first.** Every run prints the most it can cost and starts once you type `y`; in a script or an agent, add `--yes`. It never goes over that amount.
- **Prices on December 25, 2026:** a page of 20 creators is $0.04 on RedNote and $0.004 on Douyin; a RedNote creator from your list $0.04, a Douyin one at most $0.006; audience data $0.04 or $0.004 a creator.
- **A real run:** Douyin creators with 美食 (food) in the name and 100,000 followers or more, 100 asked for: 100 found, 69 with a published rate, $0.02, about 16 seconds.
- **If it is cut off,** run the same command again. What it already has is not charged again. A run that didn't get everything says what is missing and exits with 1.
- **Keywords, categories and places are in Chinese.** `words category --en` lists what you can write, free. Rates are in Chinese yuan (CNY), as creators publish them; the price of a deal is between you and the creator.
- **Your key** is sent to `api.dataxapi.com` only. [Get one: $0.10 of free trial credit, no card](https://dataxapi.com/signin/?button=gh-xiaohongshu-douyin-influencer-rates).

Prefer a form? The [browser extension](https://github.com/data-x-api/influencer-rates-extension) has the same search.

## 说明

改完跑 `python3 test_influencer_rates.py`，全在本机，不连外网、不花钱。数据是达人在蒲公英、星图上公开的合作资料，请只用于自己的合作评估，并遵守当地法律和平台规则。独立项目，和小红书、抖音没有关系。This is an independent project, not affiliated with Xiaohongshu or Douyin.

MIT
