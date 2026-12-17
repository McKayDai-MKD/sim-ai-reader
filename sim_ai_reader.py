#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sim_ai_reader.py — 模拟 AI 摘要读取器：它到底从你页面上看到了什么

跟 site_ai_readiness.py 的分工：
  site_ai_readiness.py = 体检（量 H1 有无、前缀多长、余额多少，一批站横着比）
  sim_ai_reader.py     = 显影（把「AI 实际看到的那 202 字符」原样印出来，看它能答上什么）

原理（Resoneo 2026 拆解，见 references/ai-retrieval-mechanics.md）：
  机器生成页面介绍时，以页面大标题（H1）为锚点，从锚点前约 7 字符起
  向后剪约 202 字符，拼成它唯一能看到的一段文字。

本工具把这个窗口还原出来，并跑两档模拟：
  strict —— 假设提取器完美剥离了导航/页眉/页脚（乐观）
  raw    —— 假设模板剥离失败，只剥掉了脚本与样式（悲观）
真实结果落在两者之间，差距本身就是「模板有多拖累你」的度量。

再对窗口跑五问检测（B 端买家最常问的五件事），输出它答得上/答不上的，
以及一份自动改法清单。

用法：
  python sim_ai_reader.py https://a.com https://b.com
  python sim_ai_reader.py --file urls.txt --json out.json
  python sim_ai_reader.py https://a.com --window 320      # 换窗口大小做敏感性测试
  python sim_ai_reader.py https://a.com --quiet           # 只出汇总表

纯标准库，无第三方依赖。
口径边界（写稿必须带上）：
  这是【按源码顺序还原文本】的白盒模拟，不是接入任何厂商的线上提取器。
  真实提取规则未公开且会变；本工具量的是「结构上你有多少干净入口」，
  不等于「某次真实回答里 AI 一定读到了这些字符」。
"""
from __future__ import annotations

import argparse
import gzip
import html as htmllib
import json
import re
import ssl
import statistics as st
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = ("Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot) "
      "SiteAIReader/1.0")
WINDOW = 202          # Resoneo 口径：H1 前 7 + 总长约 202
LEAD = 7              # 锚点前回退字符数
BUDGET = WINDOW - LEAD
MARKC = "\u0001"

# 关闭证书校验是个明确的取舍：外贸小站常有过期或自签证书，严格校验会让
# 一批站直接抓不到。本工具只做只读的公开页面抓取、不携带任何凭证，
# 风险限于「拿到的内容可能被中间人替换」——用于结构诊断可以接受。
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

# ---------------------------------------------------------------- 词表
# 两条硬规则（2026-09-20 实测踩出来的）：
#   1) 英文词一律带 \b 词边界 —— 否则 Partner 里的 part、performance 里的 ce
#      都会命中，给出「答得上」的假安心
#   2) 两字母缩写（CE / UL）大小写敏感 —— 小写 ce 基本都是单词碎片

NAV = re.compile(
    r"\b(?:Home|Products?|About|Contact|Services?|Blog|News|Categor\w*|Shop|Cart|"
    r"Login|Account|Skip to content|Navigation|Menu|Search|Toggle|English|Chinese|"
    r"Español|Language|Share|Follow|Facebook|LinkedIn|YouTube|Instagram|Twitter|"
    r"Cookie|Privacy|Terms|Newsletter|Subscribe|RSS|Sitemap|Back to top|"
    r"All rights reserved)\b", re.I)

CATEGORY = re.compile(
    r"\b(?:cookware|kitchenware|lightings?|luminaires?|lamps?|aluminum|aluminium|"
    r"profiles?|silicone|hardware|fasteners?|screws?|bolts?|machining|cnc|castings?|"
    r"stamping|injection|moulds?|molds?|toolings?|parts?(?!\s+of\b)|components?|"
    r"furniture|sofas?|"
    r"textiles?|fabrics?|apparel|garments?|packaging|boxes?|bottles?|tools?|valves?|"
    r"pumps?|motors?|batteries|solar|panels?|pipes?|tubes?|sheets?|coils?|wires?|"
    r"cables?|glass|ceramics?|tiles?|paper|bags?|gloves?|brushes?|inks?|coatings?)\b"
    r"|(?:厨具|灯具|照明|铝型材|硅胶|五金|紧固件|螺丝|模具|机加工|铸件|冲压|注塑|"
    r"配件|零部件|家具|纺织|服装|包装|阀门|水泵|电机|电池|光伏|管材|板材|陶瓷|"
    r"玻璃|纸品|箱包|手套|刷子|油墨|涂料)", re.I)

# led 单独大小写敏感：大写的 LED 是灯具，小写的 led 是 lead 的过去式
# （"We led the market" 会被误判成「答得上它做什么产品」）
LED_SENS = re.compile(r"\bLEDs?\b")

# parts? 加了负向断言排除 "parts of ..."：那是「世界许多地方」，
# 不是产品配件——B2B 开头文案里这句话很常见

IDENTITY = re.compile(
    r"\b(?:manufactur\w*|factories|factory|plants?|mills?|workshops?|foundr\w*|"
    r"producers?|makers?|suppliers?|exporters?|trading|traders?|vendors?)\b"
    r"|(?:生产|制造|加工|工厂|厂家|实业|供应|出口|贸易|定制)", re.I)
IDENTITY_ABBR = re.compile(r"\b(?:OEM|ODM)\b")

# 地名要求首字母大写或全大写：小写 china 可能是瓷器（fine china）
_GEO = ["China", "Chinese", "Shenzhen", "Dongguan", "Foshan", "Zhongshan",
        "Guangzhou", "Ningbo", "Yiwu", "Wenzhou", "Taizhou", "Jinhua", "Hangzhou",
        "Suzhou", "Wuxi", "Changzhou", "Qingdao", "Xiamen", "Quanzhou", "Shantou",
        "Chaozhou", "Guangdong", "Zhejiang", "Jiangsu", "Fujian", "Shandong",
        "Hebei", "Henan", "Vietnam", "India", "Thailand", "Malaysia", "Indonesia",
        "Turkey", "Korea", "Japan"]
GEO = re.compile(r"\b(?:" + "|".join(_GEO + [w.upper() for w in _GEO]) + r")\b"
                 r"|(?:中国|深圳|东莞|佛山|中山|广州|宁波|义乌|温州|台州|杭州|苏州|"
                 r"无锡|常州|青岛|厦门|泉州|汕头|潮州|广东|浙江|江苏|福建|山东)")

CERT = re.compile(r"\b(?:ISO\s?\d{3,5}|ISO|CE|UL|ETL|FCC|FDA)\b")
CERT_MIX = re.compile(r"\b(?:RoHS|REACH|LFGB|BSCI|SEDEX|SGS|TUV)\b", re.I)
TRUST = re.compile(
    r"\b(?:patents?|certified|certificat\w*|employees?|workers?|staff|sqm|"
    r"square\s?met(?:er|re)s?|square feet|capacit\w*|MOQ|lead\s?time|"
    r"founded|established)\b|\bsince\s+\d{4}\b|\byears?\s+of\b"
    r"|(?:认证|资质|专利|成立于|员工|厂房|产能|平方米|起订|交期|经验)")

CONTACT = re.compile(
    r"\b(?:contacts?|e-?mails?|inquir(?:y|ies)|enquir(?:y|ies)|quotes?|quotations?|"
    r"whatsapp|wechat|tel|phone|fax|address|RFQ)\b"
    r"|\b(?:get|request|ask for)\s+a\s+(?:quote|quotation|sample)\b"
    r"|(?:联系|询价|报价|下单|电话|地址)", re.I)

# 五问：B 端买家问得最多、且一段页面介绍理应能答上的
# 一个问题上挂多条正则（大小写策略不同，不能合并）
QUESTION_PATTERNS = [
    ("它做什么产品", [CATEGORY, LED_SENS]),
    ("它是工厂还是中间商", [IDENTITY, IDENTITY_ABBR]),
    ("它在哪", [GEO]),
    ("它有什么资质和体量", [CERT, CERT_MIX, TRUST]),
    ("怎么联系它", [CONTACT]),
]


def build_questions(extra: str = "") -> list:
    """extra 是逗号分隔的自定义行业词，补进「做什么产品」的判定。

    自定义词也带 \b 边界——否则补一个 ink 会命中 thinking。
    """
    if extra:
        words = [w.strip() for w in extra.split(",") if w.strip()]
        pat = "|".join(re.escape(w) for w in words)
        extra_pat = re.compile(r"\b(?:" + pat + r")\b", re.I)
    else:
        extra_pat = None
    out = []
    for label, pats in QUESTION_PATTERNS:
        ps = list(pats)
        if label == "它做什么产品" and extra_pat is not None:
            ps.append(extra_pat)
        out.append((label, ps))
    return out


# ---------------------------------------------------------------- 抓取
def fetch(url: str, timeout: int = 30, retries: int = 3) -> str:
    last = ""
    for _ in range(retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                raw = r.read(8_000_000)
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            return raw.decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            last = str(e)[:90]
            time.sleep(1.2)
    raise RuntimeError(last)


def _drop(html: str, tags: list[str]) -> str:
    """删掉成对的标签块，循环以处理嵌套。"""
    for t in tags:
        pat = re.compile(rf"<{t}\b[^>]*>.*?</{t}\s*>", re.S | re.I)
        prev = None
        while prev != html:
            prev = html
            html = pat.sub(" ", html)
        # 兜底：没有闭合标签的孤立开标签，删到下一个块级标签或 H1 之前
        html = re.sub(rf"<{t}\b[^>]*>", " ", html, flags=re.I)
    return html


def to_text(frag: str) -> str:
    frag = re.sub(r"<[^>]+>", " ", frag)
    frag = htmllib.unescape(frag)
    frag = frag.replace("\u00a0", " ")
    frag = re.sub(r"\s+", " ", frag)
    return frag.strip()


def segments(html: str, strict: bool) -> dict:
    """把页面切成 (H1 前文本, H1 文本, H1 后文本)"""
    m = re.search(r"<body[^>]*>(.*?)</body>", html, re.S | re.I)
    body = m.group(1) if m else html
    # 先剥注释。注释里的 <h1> 会把锚点劫持走，而 to_text 又会把整段注释
    # 当成一个标签删掉（连带吃掉定位标记）——结果是「有 H1 的页面被误报成
    # 没有 H1」。真实提取器一律先剥注释，这里必须跟上。
    body = re.sub(r"<!--.*?-->", " ", body, flags=re.S)
    body = _drop(body, ["script", "style", "noscript", "svg", "iframe", "template"])
    if strict:
        body = _drop(body, ["header", "nav", "footer", "aside"])

    hm = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S | re.I)
    h1, has_tag = "", False
    if hm:
        has_tag = True
        h1 = to_text(hm.group(1))
        body = body[:hm.start()] + f" {MARKC} {MARKC} " + body[hm.end():]
    text = to_text(body)
    i = text.find(f"{MARKC} {MARKC}")
    if i >= 0:
        return dict(has_tag=True, has_h1=bool(h1), h1=h1,
                    prefix=text[:i].strip(),
                    suffix=text[i:].lstrip(f"{MARKC} ").strip())
    return dict(has_tag=False, has_h1=False, h1="", prefix="", suffix=text)


def window(seg: dict, size: int = WINDOW, lead: int = LEAD,
           align: bool = True) -> dict:
    """还原 AI 摘录窗口：锚点前 lead 字符起，共 size 字符。

    align=True 时，若起点落在单词中间，回退到最近的词首——纯为可读性，
    真实提取器的切断点更随机（实测里常见窗口以半截单词开头）。
    """
    if seg["has_tag"]:
        start = max(0, len(seg["prefix"]) - lead)
        if align and start > 0 and not seg["prefix"][start].isspace():
            sp = seg["prefix"].rfind(" ", max(0, start - 16), start)
            if sp > 0:
                start = sp + 1
        raw = seg["prefix"][start:] + " " + seg["h1"] + " " + seg["suffix"]
        # 窗口内各段占比（用于预算拆解）
        tail_pre = seg["prefix"][start:]
        pre_n = len(tail_pre)
        h1_n = len(seg["h1"])
        room = max(0, size - pre_n - h1_n)
        body_txt = seg["suffix"][:room]
    else:
        pre_n = h1_n = 0
        room = size
        body_txt = seg["suffix"][:size]
        raw = body_txt

    snip = raw[:size]
    # 腰斩：窗口末尾不是句末标点，说明正在句子中间被切断
    cut_mid = bool(snip) and snip.rstrip()[-1] not in ".!?:;。！？：；」\"')】"
    # 窗口外的下一句（差一截就被看到的正文）
    nxt = seg["suffix"][room:room + 220].strip()
    nxt_sent = re.split(r"(?<=[.!?。！？])\s", nxt)[0] if nxt else ""
    return dict(
        has_tag=seg["has_tag"], has_h1=seg["has_h1"], snippet=snip,
        pre_n=pre_n, h1_n=h1_n, body_n=len(body_txt), room=room,
        cut_mid=cut_mid, next_text=nxt_sent[:200],
        noise_nav=len(NAV.findall(snip)),
    )


def answerability(snip: str, extra: str = "") -> list[dict]:
    out = []
    for label, pats in build_questions(extra):
        raw: list = []
        for p in pats:
            raw += p.findall(snip)
        hits = sorted({h.lower() for h in raw if h})
        out.append(dict(q=label, ok=bool(hits), hits=hits[:5]))
    return out


def verdict(row: dict) -> tuple[list[str], int]:
    """返回 (改法清单, 严重度 0-100)"""
    fixes, score = [], 0
    st_, rw = row["strict"], row["raw"]
    if not row["any_tag"]:
        fixes.append("整页没有 H1 标签：页面上那句「你是谁」只是排版上的大字，"
                     "机器找不到锚点，摘要退化成抓页面开头（通常就是导航菜单）→ "
                     "用真正的 H1 标签把身份句包起来")
        score += 45
    elif not row["h1"]:
        fixes.append("H1 标签里没有可读文字（多半是 logo 图片）：锚点是个空壳，"
                     "机器从空壳往后读，读到的还是导航菜单 → "
                     "把身份句写成 H1 的文字内容，而不是塞图")
        score += 35
    elif not st_["has_tag"]:
        fixes.append("H1 在页眉/导航容器内：模板一被剥离，锚点跟着消失，"
                     "两档结论相反 → 把 H1 移到主内容区（header/nav 之外）")
        score += 30
    if row.get("thin"):
        fixes.append("静态抓取几乎读不到正文（不足 200 字符）：页面多半靠脚本渲染，"
                     "而抓取器多数不执行脚本 → 关键介绍文字要出现在 HTML 源码里")
        score += 20
    if not row["raw"]["snippet"]:
        return fixes, min(score, 100)

    if row["any_tag"]:
        for tag, w in (("strict", st_), ("raw", rw)):
            if w["has_tag"] and w["room"] <= 20:
                fixes.append(f"[{tag}] 正文额度只剩 {w['room']} 字符："
                             f"{w['pre_n']} 字符的页头模板把它吃光了 → "
                             "收货国切换、导航、公司名电话这类内容不要排在正文之前")
                score += 20
                break
        if rw["pre_n"] - st_["pre_n"] > 60:
            fixes.append(f"两档差距 {rw['pre_n'] - st_['pre_n']} 字符："
                         "模板一剥离失败，你的开头就被页头改写 → 关键身份句既要"
                         "写在主内容区，也要保证剥离后仍在前 200 字符内")
            score += 15
    if rw["noise_nav"] >= 5:
        fixes.append(f"窗口里数出 {rw['noise_nav']} 个导航类词："
                     "这段文字对买家零信息量，却占满了摘录额度 → "
                     "把导航压到最简，或让身份句在源码里排到导航之前")
        score += 15

    ans = {a["q"]: a["ok"] for a in row["answers"]}
    if not ans.get("它做什么产品", True):
        fixes.append("窗口里读不到产品类别 → 把「做什么产品」写进 H1 或 H1 后的第一句")
        score += 25
    if not ans.get("它是工厂还是中间商", True):
        fixes.append("窗口里读不到身份（工厂/贸易商）→ 同一句里补 manufactur/factory 这类词")
        score += 20
    if not ans.get("它在哪", True):
        fixes.append("窗口里读不到所在地 → 出口买家看地点，补城市/省份")
        score += 10
    if row["raw"]["cut_mid"] and row["raw"]["body_n"] < 120:
        fixes.append("正文句在窗口内被腰斩（读到半句就断）→ 把身份句写短、前置，"
                     "别用长铺垫开头")
        score += 10
    if ans.get("怎么联系它"):
        fixes.append("联系信息出现在摘要窗口里：B 端摘要通常不需要，"
                     "它挤占了产品与身份的额度 → 联系方式挪到页面下方或联系页")
    return fixes, min(score, 100)


def analyse(url: str, size: int = WINDOW, align: bool = True,
            extra: str = "") -> dict:
    row: dict = dict(url=url)
    low = url.lower()
    # 只看扩展名会把 https://x.com/about.html 当成磁盘路径，open() 直接报
    # [Errno 22]（README 的核心用法就是直接喂 URL）。远程地址先按 scheme 排除，
    # 扩展名只用于识别本地文件；file:// 一律本地。
    is_remote = low.startswith(("http://", "https://"))
    local = (not is_remote and low.endswith((".html", ".htm"))) or low.startswith("file://")
    try:
        if local:
            path = url[7:] if url.startswith("file://") else url
            with open(path, encoding="utf-8", errors="replace") as f:
                html = f.read()
        else:
            html = fetch(url)
    except Exception as e:  # noqa: BLE001
        return dict(url=url, ok=False, err=str(e)[:110])
    if len(html) > 4_000_000:
        row["oversize"] = True
    s_seg = segments(html, strict=True)
    r_seg = segments(html, strict=False)
    row.update(
        ok=True,
        local=local,
        size_kb=round(len(html) / 1024),
        any_tag=bool(s_seg["has_tag"] or r_seg["has_tag"]),
        any_h1=bool(s_seg["has_h1"] or r_seg["has_h1"]),
        h1=(s_seg["h1"] or r_seg["h1"])[:120],
        strict=window(s_seg, size, align=align),
        raw=window(r_seg, size, align=align),
    )
    row["thin"] = len(r_seg["suffix"]) < 200  # 静态抓取几乎没拿到文字
    row["answers"] = answerability(row["strict"]["snippet"], extra)
    fl, sc = verdict(row)
    row["fixes"], row["score"] = fl, sc
    return row


# ---------------------------------------------------------------- 输出
def bar(w: dict, size: int) -> str:
    scale = 60 / max(size, 1)

    def seg(n, ch):
        return ch * max(0, round(n * scale))

    s = (seg(w["pre_n"], "=") + seg(w["h1_n"], "#") + seg(w["body_n"], "."))
    used = w["pre_n"] + w["h1_n"] + w["body_n"]
    if used < size:
        s += "-" * max(0, round((size - used) * scale))
    return "[" + s[:60] + "]"


def print_row(r: dict, size: int, verbose: bool = True) -> None:
    print("=" * 78)
    if not r.get("ok"):
        print(f"✗ {r['url']}\n  {r.get('err')}")
        return
    print(f"{r['url']}  ({r.get('size_kb')} KB)")
    if r.get("oversize"):
        print("  ⚠ 页面超过 4MB：真实抓取器会直接拒读，整页内容都进不了索引")
    if r.get("thin"):
        print("  ⚠ 静态抓取几乎读不到正文：页面可能靠脚本渲染，"
              "而抓取器多数不执行脚本")
    if not verbose:
        w = r["strict"] if r["strict"]["has_tag"] else r["raw"]
        print(f"  H1={r['h1'][:38] or '（无）'} | 模板 {w['pre_n']} / H1 {w['h1_n']} "
              f"/ 正文 {w['body_n']} | 导航词 {w['noise_nav']} | 严重度 {r['score']}")
        return

    if not r["any_tag"]:
        h1line = "整页没有 H1 标签"
    elif not r["h1"]:
        h1line = "H1 标签里没有文字（多半是 logo 图片）"
    else:
        h1line = r["h1"]
    print(f"  H1：{h1line}")

    for tag in ("strict", "raw"):
        w = r[tag]
        label = {"strict": "模板剥离成功", "raw": "模板剥离失败"}[tag]
        print(f"\n  【{label}】AI 看到的窗口（{size} 字符）")
        if not w["has_tag"]:
            print("  ↳ 找不到锚点，摘要退化为抓页面开头：")
        print("  " + "-" * 72)
        for line in re.findall(r".{1,68}", w["snippet"]) or ["（空）"]:
            print("  | " + line)
        print("  " + "-" * 72)
        if w["has_tag"]:
            print(f"  {bar(w, size)}   (=模板  #{'H1'}  .正文)")
            print(f"  预算：模板 {w['pre_n']} + H1 {w['h1_n']} = "
                  f"{w['pre_n'] + w['h1_n']}，留给正文 {w['body_n']} 字符")
        else:
            print(f"  无锚点：整个窗口给了页面开头，其中导航类词 {w['noise_nav']} 个")
        if w["cut_mid"]:
            print("  ⚠ 末尾正在句子中间被切断")

    print("\n  它能答上什么：")
    for a in r["answers"]:
        mark = "✓" if a["ok"] else "✗"
        hits = ("  ← " + "、".join(a["hits"])) if a["hits"] else ""
        print(f"    {mark} {a['q']}{hits}")
    if r["strict"]["next_text"]:
        print(f"\n  窗口外第一句（差一截就被看到）：{r['strict']['next_text'][:120]}")
    if r["fixes"]:
        print(f"\n  改法（严重度 {r['score']}/100）：")
        for i, f in enumerate(r["fixes"], 1):
            print(f"    {i}. {f}")


def summarize(rows: list[dict]) -> None:
    ok = [r for r in rows if r.get("ok")]
    n = len(ok)
    print("=" * 78)
    print(f"汇总：成功 {n}/{len(rows)}")
    if not n:
        return
    no_tag = [r for r in ok if not r["any_tag"]]
    empty = [r for r in ok if r["any_tag"] and not r["h1"]]
    lost = [r for r in ok if r["any_tag"] and not r["strict"]["has_tag"]]
    print(f"  整页没有 H1 标签      : {len(no_tag)} 家（{len(no_tag)/n*100:.0f}%）")
    print(f"  H1 是空壳（无文字）   : {len(empty)} 家")
    print(f"  H1 在模板里被剥掉     : {len(lost)} 家   （三项可重叠）")
    ps = [r["strict"]["pre_n"] for r in ok if r["strict"]["has_tag"]]
    pr = [r["raw"]["pre_n"] for r in ok if r["raw"]["has_tag"]]
    if ps:
        print(f"  模板消耗中位（剥离后）: {int(st.median(ps))} 字符（{len(ps)} 家有锚点）")
    if pr:
        print(f"  模板消耗中位（失败时）: {int(st.median(pr))} 字符")
    for label, _ in QUESTION_PATTERNS:
        hit = sum(1 for r in ok if any(a["q"] == label and a["ok"] for a in r["answers"]))
        print(f"  答得上「{label}」: {hit}/{n}")
    print(f"  严重度中位            : {int(st.median([r['score'] for r in ok]))}"
          f"（≥60 的 {sum(1 for r in ok if r['score'] >= 60)} 家）")


def main() -> int:
    ap = argparse.ArgumentParser(description="模拟 AI 摘要读取器看到的窗口")
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--file")
    ap.add_argument("--window", type=int, default=WINDOW)
    ap.add_argument("--no-align", action="store_true",
                    help="窗口起点不回退到词首（保留机械切断的样子）")
    ap.add_argument("--extra-words",
                    help="逗号分隔的行业词，补进「做什么产品」的判定（词表不可能穷尽）")
    ap.add_argument("--json")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    urls = list(a.urls)
    if a.file:
        with open(a.file, encoding="utf-8") as f:
            urls += [l.strip() for l in f if l.strip() and not l.startswith("#")]
    if not urls:
        ap.error("至少给一个 URL，或用 --file")

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        rows = list(ex.map(
            lambda u: analyse(u, a.window, not a.no_align, a.extra_words or ""),
            urls))

    for r in rows:
        print_row(r, a.window, verbose=not a.quiet)
    summarize(rows)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
        print(f"\n原始数据已写入 {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
