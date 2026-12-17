#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sim_ai_reader 验证套件。

关于「这个程序对不对」，必须先说清楚它由三层组成，可验证性完全不同：

  层 1  取文本   HTML 源码 -> 可见文字。规则完全确定，可被证明。
  层 2  切窗口   从 H1 前 7 字符起剪 202 字符。规则来自外部观测，可验证是否忠实执行。
  层 3  下判断   五问词表命中 + 严重度打分。词表不可能穷尽，只能验证自洽与人工一致率。

本套件验证的是「程序忠实执行了它声称的规则」，并主动暴露已知的不确定性与缺陷。

  A 组  金标准用例   手写极小 HTML，预期值可用纸笔算出
  B 组  不变式       程序报的每个命中词，必须真的出现在窗口原文里
  C 组  稳健性       编码 / 注释 / 多 H1 / 无 body / 超大文件等边界

运行：
  python tests/test_sim_ai_reader.py          # 对照表
  python -m unittest discover -s tests -v     # 标准 CI 形式
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import sim_ai_reader as S  # noqa: E402

# 中性填充文本：不含任何五问词表的词，用来把窗口撑长而不干扰判定
FILLER = "We work with partners across many markets and ship on schedule. " * 6

LONG_BODY = FILLER


def probe(html: str, size: int = S.WINDOW, extra: str = "") -> dict:
    """对 HTML 字符串跑完整分析，不走网络。等价于 analyse() 去掉抓取。"""
    s_seg = S.segments(html, strict=True)
    r_seg = S.segments(html, strict=False)
    row: dict = dict(url="<inline>",
                     any_tag=bool(s_seg["has_tag"] or r_seg["has_tag"]),
                     any_h1=bool(s_seg["has_h1"] or r_seg["has_h1"]),
                     h1=(s_seg["h1"] or r_seg["h1"])[:120],
                     strict=S.window(s_seg, size),
                     raw=S.window(r_seg, size))
    row["thin"] = len(r_seg["suffix"]) < 200
    row["answers"] = S.answerability(row["strict"]["snippet"], extra)
    fl, sc = S.verdict(row)
    row["fixes"], row["score"] = fl, sc
    return row


def ans(row: dict) -> dict:
    return {a["q"]: a["ok"] for a in row["answers"]}


def fixes_text(row: dict) -> str:
    return " | ".join(row["fixes"])


class A_GoldStandard(unittest.TestCase):
    """金标准：预期值可手工推算，程序必须对得上。"""

    def test_a1_no_template_h1_first(self):
        """H1 在最前、无模板 -> 模板消耗必须是 0，窗口以标题开头。"""
        html = ("<html><body><h1>Acme Cookware Factory</h1><p>"
                + LONG_BODY + "</p></body></html>")
        r = probe(html)
        self.assertEqual(r["strict"]["pre_n"], 0,
                         f"模板消耗应 0，实测 {r['strict']['pre_n']}")
        self.assertEqual(r["h1"], "Acme Cookware Factory")
        self.assertTrue(r["strict"]["snippet"].strip().startswith("Acme Cookware"),
                        f"窗口应以标题开头，实测：{r['strict']['snippet'][:60]!r}")
        self.assertEqual(len(r["strict"]["snippet"]), S.WINDOW)
        self.assertEqual(r["strict"]["snippet"], r["raw"]["snippet"],
                         "无模板页两档窗口应完全相同")

    def test_a2_lead_rule_exactly_seven(self):
        """H1 前有 14 字符 -> 回退 7 字符，模板消耗应正好 7。"""
        html = ("<body><p>Welcome to ABC</p><h1>Acme Cookware</h1><p>"
                + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["strict"]["pre_n"], 7,
                         f"应正好回退 7 字符，实测 {r['strict']['pre_n']}")

    def test_a3_prefix_shorter_than_lead(self):
        """H1 前只有 2 字符 -> 全部保留，不能变成负数或越界。"""
        html = ("<body><p>Hi</p><h1>Acme Cookware</h1><p>"
                + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["strict"]["pre_n"], 2,
                         f"应保留全部 2 字符，实测 {r['strict']['pre_n']}")

    def test_a4_h1_inside_header(self):
        """H1 在 header 容器里 -> 剥离模板后锚点消失，这是三种失败形态之一。"""
        html = ("<body><header><nav>Home About</nav><h1>Acme Cookware</h1>"
                "</header><main><p>" + LONG_BODY + "</p></main></body>")
        r = probe(html)
        self.assertFalse(r["strict"]["has_tag"],
                         "剥离 header 后不应还能找到锚点")
        self.assertTrue(r["raw"]["has_tag"], "不剥离时锚点应存在")
        self.assertTrue(r["any_tag"], "整页确实有 H1 标签")
        self.assertIn("页眉", fixes_text(r),
                      f"应提示 H1 在页眉容器内，实测改法：{fixes_text(r)}")

    def test_a5_h1_is_image(self):
        """H1 里放 logo 图 -> 锚点是空壳，必须报出来而不是当成正常页。"""
        html = ('<body><h1><img src="logo.png" alt="Acme"></h1><p>'
                + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertTrue(r["any_tag"], "H1 标签确实存在")
        self.assertEqual(r["h1"], "", f"H1 无文字，实测 {r['h1']!r}")
        self.assertFalse(r["any_h1"], "不应算作有可用标题")
        self.assertIn("logo", fixes_text(r),
                      f"应提示 H1 是图片，实测改法：{fixes_text(r)}")

    def test_a6_nested_tags_in_h1(self):
        """H1 里嵌 span -> 文本要取全，不能只取第一段。"""
        html = ('<body><h1>Acme <span class="hl">Cookware</span> Factory</h1>'
                '<p>' + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["h1"], "Acme Cookware Factory",
                         f"实测 {r['h1']!r}")

    def test_a7_entities_decoded(self):
        """HTML 实体要解码，否则窗口里会带着 &amp; 这种噪音。"""
        html = ("<body><h1>Acme &amp; Co</h1><p>Prices &lt; $5 per unit. "
                + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["h1"], "Acme & Co", f"实测 {r['h1']!r}")
        self.assertIn("< $5", r["strict"]["snippet"],
                      "实体应解码为 <，实测窗口里没有")
        self.assertNotIn("&lt;", r["strict"]["snippet"], "不应残留实体原文")

    def test_a8_window_length_respected(self):
        """窗口必须刚好是给定大小，不多不少。"""
        for size in (202, 80, 320):
            r = probe("<body><h1>Acme Cookware</h1><p>" + LONG_BODY
                      + "</p></body>", size=size)
            self.assertEqual(len(r["strict"]["snippet"]), size,
                             f"窗口 {size} 实测 {len(r['strict']['snippet'])}")

    def test_a9_uppercase_and_attributes(self):
        """<H1 CLASS=x> 也要认，真站上大小写与属性都常见。"""
        html = ('<body><H1 CLASS="t">Acme Cookware</H1><p>'
                + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["h1"], "Acme Cookware", f"实测 {r['h1']!r}")

    def test_a10_no_body_tag(self):
        """没有 <body> 标签时不能整页失败。"""
        html = "<h1>Acme Cookware</h1><p>" + LONG_BODY + "</p>"
        r = probe(html)
        self.assertEqual(r["h1"], "Acme Cookware", f"实测 {r['h1']!r}")
        self.assertEqual(r["strict"]["pre_n"], 0)

    def test_a11_comment_must_be_stripped(self):
        """注释里的假 H1 不能被当作锚点。

        真实提取器会先剥注释；若本程序把注释里的 <h1> 当锚点，
        整个窗口就会从注释位置开始，读到一堆无意义的符号碎片。
        """
        html = ("<body><!-- <h1>Fake SEO Title</h1> --><h1>Real Title</h1>"
                "<p>" + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["h1"], "Real Title",
                         f"锚点被注释劫持，实测 {r['h1']!r}")
        self.assertNotIn("--", r["strict"]["snippet"],
                         "窗口里不应出现注释残留符号")
        self.assertTrue(r["strict"]["snippet"].strip().startswith("Real Title"),
                        f"窗口应从真实标题起，实测："
                        f"{r['strict']['snippet'][:60]!r}")

    def test_a12_multiple_h1_takes_first(self):
        """多个 H1 时取源码里第一个——这是程序的既定行为，不是正确性断言。

        真实提取器面对多个 H1 时取哪个，外部观测里没有结论，属已知不确定性。
        """
        html = ("<body><h1>First Title</h1><h1>Second Title</h1><p>"
                + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["h1"], "First Title", f"实测 {r['h1']!r}")
        self.assertIn("Second Title", r["strict"]["snippet"],
                      "第二个 H1 的文本会留在正文里，应被计入")

    def test_a13_script_content_excluded(self):
        """脚本里的假 H1 不能污染结果。"""
        html = ("<body><script>var x = '<h1>fake</h1>';</script>"
                "<h1>Real Title</h1><p>" + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["h1"], "Real Title", f"实测 {r['h1']!r}")
        self.assertNotIn("var x", r["strict"]["snippet"], "脚本内容不应进窗口")

    def test_a14_nav_stripped_in_strict_only(self):
        """导航在 strict 档被剥掉、在 raw 档保留，两档差值即模板拖累。"""
        html = ("<body><nav>Home Products About Contact Services Blog</nav>"
                "<h1>Acme Cookware</h1><p>" + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertEqual(r["strict"]["pre_n"], 0,
                         f"strict 档导航应被剥净，实测 {r['strict']['pre_n']}")
        self.assertGreater(r["raw"]["pre_n"], 0,
                           "raw 档导航应留在窗口里")

    def test_a15_answers_match_window_content(self):
        """五问判定与窗口实际内容一致：写全了就全中，什么都没写就全不中。"""
        good = probe("<body><h1>Acme Cookware Factory in Ningbo China</h1>"
                     "<p>We manufacture cookware, ISO 9001 certified, "
                     "MOQ 500, contact us for a quote. " + LONG_BODY
                     + "</p></body>")
        a = ans(good)
        for q in ("它做什么产品", "它是工厂还是中间商", "它在哪", "它有什么资质和体量"):
            self.assertTrue(a[q], f"「{q}」应命中，窗口："
                                  f"{good['strict']['snippet'][:90]!r}")

        blank = probe("<body><h1>Welcome</h1><p>" + LONG_BODY + "</p></body>")
        b = ans(blank)
        for q in ("它做什么产品", "它是工厂还是中间商", "它在哪", "怎么联系它"):
            self.assertFalse(b[q], f"「{q}」不该命中，窗口："
                                   f"{blank['strict']['snippet'][:90]!r}")

    def test_a16_thin_page_flagged(self):
        """静态抓取读不到正文的页面要被标出来，而不是给个正常分数。"""
        html = "<body><div id='app'></div><script>render()</script></body>"
        r = probe(html)
        self.assertTrue(r["thin"], "几乎无正文的页面应被标记")
        self.assertIn("脚本", fixes_text(r),
                      f"应提示靠脚本渲染，实测改法：{fixes_text(r)}")

    def test_a17_led_must_be_case_sensitive(self):
        """小写 led 是动词（lead 的过去式），不能当成 LED 灯具。

        这是词表里最像陷阱的一个词：大写 LED 是产品，小写 led 是动作。
        """
        verb = probe("<body><h1>We led the market for a decade</h1><p>"
                     + LONG_BODY + "</p></body>")
        self.assertFalse(ans(verb)["它做什么产品"],
                         f"led（动词）不该命中产品，窗口："
                         f"{verb['strict']['snippet'][:80]!r}")
        lamp = probe("<body><h1>LED Lighting Manufacturer</h1><p>"
                     + LONG_BODY + "</p></body>")
        self.assertTrue(ans(lamp)["它做什么产品"],
                        f"大写 LED 应命中产品，窗口："
                        f"{lamp['strict']['snippet'][:80]!r}")

    def test_a18_parts_of_the_world_is_not_a_product(self):
        """"parts of the world" 是地点，不是配件。"""
        html = ("<body><h1>We serve customers in many parts of the world</h1>"
                "<p>" + LONG_BODY + "</p></body>")
        r = probe(html)
        self.assertFalse(ans(r)["它做什么产品"],
                         f"parts of 不该命中产品，命中词："
                         f"{[h for a in r['answers'] if a['ok'] for h in a['hits']]}")
        spare = probe("<body><h1>Auto Spare Parts Supplier</h1><p>"
                      + LONG_BODY + "</p></body>")
        self.assertTrue(ans(spare)["它做什么产品"], "真正的配件应命中产品")

    def test_a19_extra_words_have_boundary(self):
        """自定义行业词也要带词边界：补 ink 不能让 thinking 命中。"""
        miss = probe("<body><h1>We are thinking about growth</h1><p>"
                     + LONG_BODY + "</p></body>", extra="ink")
        self.assertFalse(ans(miss)["它做什么产品"],
                         "thinking 不该因补词 ink 而命中")
        hit = probe("<body><h1>Industrial Ink Manufacturer</h1><p>"
                    + LONG_BODY + "</p></body>", extra="ink")
        self.assertTrue(ans(hit)["它做什么产品"], "真正的 ink 应命中")


class B_Invariant(unittest.TestCase):
    """不变式：报了命中的词，必须真的能在窗口原文里找到。

    这是防「假阳性」的通用断言——不需要知道词表对不对，只需要它自洽。
    """

    CASES = {
        "全信息页": "<body><h1>Acme Cookware Factory in Ningbo China</h1>"
                    "<p>ISO 9001, MOQ 500, contact us. " + FILLER + "</p></body>",
        "空话页": "<body><h1>Your Partner</h1><p>We plan ahead and guarantee "
                  "performance. " + FILLER + "</p></body>",
        "无锚点页": "<body><nav>Home About Products Contact</nav><p>"
                    + FILLER + "</p></body>",
        "图片锚点页": '<body><h1><img src="l.png"></h1><p>'
                      + FILLER + "</p></body>",
    }

    def test_b1_every_hit_exists_in_snippet(self):
        for name, html in self.CASES.items():
            with self.subTest(case=name):
                r = probe(html)
                snip = r["strict"]["snippet"].lower()
                for a in r["answers"]:
                    for h in a["hits"]:
                        self.assertIn(h, snip,
                                      f"[{name}] 「{a['q']}」报了命中词 {h!r}，"
                                      f"但它不在窗口原文里")


class C_Robustness(unittest.TestCase):
    """边界与已知限制。这里失败的项有些是设计取舍，用文档固定下来而不是硬修。"""

    def test_c1_score_bounded(self):
        """严重度必须落在 0-100，不能因叠加而溢出。"""
        worst = ("<body><nav>Home Products About Contact Services Blog News "
                 "Categories Shop Cart Login Account Search</nav><p>"
                 + "Welcome to our website. " * 20 + "</p></body>")
        r = probe(worst)
        self.assertGreaterEqual(r["score"], 0)
        self.assertLessEqual(r["score"], 100, f"评分溢出：{r['score']}")

    def test_c2_oversize_page_flagged(self):
        """>4MB 的页面真实抓取器会直接拒读，程序必须把这件事说出来。

        外部观测（Resoneo，2026-07）：单页超过 4MB 不予读取。
        """
        big = ("<body><h1>Acme</h1><p>" + FILLER * 40000 + "</p></body>")
        with tempfile.NamedTemporaryFile("w", suffix=".html",
                                         delete=False, encoding="utf-8") as f:
            f.write(big)
            path = f.name
        try:
            r = S.analyse(path)
            self.assertTrue(r.get("ok"), f"分析失败：{r.get('err')}")
            self.assertTrue(r.get("oversize"),
                            f"页面 {r.get('size_kb')}KB 应被标记为超限")
        finally:
            pathlib.Path(path).unlink(missing_ok=True)

    def test_c3_local_file_supported(self):
        """本地 HTML 必须能跑——先改后测全靠它。"""
        with tempfile.NamedTemporaryFile("w", suffix=".html",
                                         delete=False, encoding="utf-8") as f:
            f.write("<body><h1>Acme Cookware Factory in Ningbo China</h1><p>"
                    + FILLER + "</p></body>")
            path = f.name
        try:
            r = S.analyse(path)
            self.assertTrue(r.get("ok"), f"本地文件分析失败：{r.get('err')}")
            self.assertEqual(r["h1"], "Acme Cookware Factory in Ningbo China")
        finally:
            pathlib.Path(path).unlink(missing_ok=True)

    def test_c4_remote_dot_html_url_is_fetched(self):
        """以 .html/.htm 结尾的远程 URL 必须走网络抓取，不能当本地文件。

        analyse() 曾按扩展名判本地，导致 https://example.com/about.html
        被 open() 当成文件路径、直接报 [Errno 22] —— 而 README 的核心用法
        就是直接喂 URL。这里打桩 fetch，断言远程 URL 确实触发抓取，
        本地文件行为另由 c3 覆盖。
        """
        page = ("<body><h1>Acme Cookware Factory in Ningbo China</h1><p>"
                "We manufacture and export. ISO 9001. " + FILLER + "</p></body>")
        calls: list[str] = []

        def fake_fetch(u, *a, **k):
            calls.append(u)
            return page

        original = S.fetch
        S.fetch = fake_fetch
        try:
            for u in ("https://example.com/about.html",
                      "https://example.com/about.htm",
                      "http://x.com/index.HTML"):
                with self.subTest(url=u):
                    calls.clear()
                    r = S.analyse(u)
                    self.assertTrue(r.get("ok"),
                                    f"远程 .html URL 应成功分析，实测 {r.get('err')}")
                    self.assertFalse(r.get("local"), f"{u} 不该判为本地文件")
                    self.assertEqual(calls, [u], f"{u} 应触发且仅触发一次 fetch")
                    self.assertEqual(r["h1"], "Acme Cookware Factory in Ningbo China")
        finally:
            S.fetch = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
