"""설명서(explainer_ko.md)를 A4 10쪽 PDF로 만든다. 마크다운의 '## N쪽' 하나가 PDF 한 쪽이 된다.

    uv run --no-project --with playwright --with markdown-it-py python submission/make_pdf.py
"""
import re
from pathlib import Path

from markdown_it import MarkdownIt
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
CSS = """
@page{size:A4;margin:0} *{box-sizing:border-box} body{margin:0;font-family:Pretendard,'Malgun Gothic','Segoe UI Emoji',sans-serif;color:#18222c}
section{width:210mm;height:297mm;padding:13mm 14mm 14mm;position:relative;overflow:hidden;break-after:page} section:last-child{break-after:auto}
.in{font-size:var(--s,13px);line-height:1.5} h1{font-size:1.75em;margin:0 0 .3em} h2{font-size:1.45em;margin:0 0 .6em;padding-bottom:.3em;border-bottom:2px solid #0e7c66}
h3{font-size:1.15em;margin:.8em 0 .3em} p{margin:.5em 0} ul,ol{margin:.35em 0;padding-left:1.5em} li{margin:.15em 0}
table{border-collapse:collapse;width:100%;margin:.5em 0;font-size:.93em} th,td{border:1px solid #cfd7de;padding:.28em .5em;text-align:left;vertical-align:top} th{background:#eef3f2}
code{font-family:Consolas,'Malgun Gothic',monospace;font-size:.92em;background:#f0f3f5;padding:0 .2em;border-radius:3px;overflow-wrap:anywhere}
pre{background:#f5f7f9;border:1px solid #dde3e8;border-radius:5px;padding:.6em .8em;margin:.5em 0;white-space:pre-wrap;line-height:1.4;font-size:.9em} pre code{background:none;padding:0}
td,p,li{overflow-wrap:break-word} a{color:#0e6b8c;text-decoration:none} .no{position:absolute;bottom:6mm;right:14mm;font-size:10px;color:#6b7780}
"""


def main():
    text = (HERE / "explainer_ko.md").read_text(encoding="utf-8")
    parts = re.split(r"(?m)^(?=## \d+쪽)", re.sub(r"(?m)^---$", "", text))
    parts = [parts[0] + parts[1], *parts[2:]]  # 제목은 1쪽에 함께 둔다
    assert len(parts) == 10, len(parts)
    md = MarkdownIt("commonmark").enable(["table", "strikethrough"]).render
    font = (HERE / "video/fonts").glob("*")
    face = "".join(f"@font-face{{font-family:Pretendard;src:url('{f.as_uri()}');font-weight:{w}}}" for f in font
                   for k, w in (("Variable", "45 920"), ("Regular", 400), ("Bold", 700), ("SemiBold", 600)) if f.stem.endswith(k) and f.suffix in (".woff2", ".ttf", ".otf"))
    page_html = "".join(f'<section><div class="in">{md(p)}</div><div class="no">Prep · bonvoyage · {i} / 10</div></section>' for i, p in enumerate(parts, 1))
    tmp = HERE / "explainer_tmp.html"
    tmp.write_text(f"<!doctype html><html lang=ko><meta charset=utf-8><title>Prep 설명서 (팀 bonvoyage)</title><style>{face}{CSS}</style>{page_html}", encoding="utf-8")
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(channel="chrome")
            pg = b.new_page()
            pg.goto(tmp.as_uri())
            pg.evaluate("document.fonts.ready")
            sizes = pg.evaluate("""() => [...document.querySelectorAll('section')].map(s => {
                const d = s.firstChild, cs = getComputedStyle(s), room = s.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
                let f = 14; for (; f > 6; f -= .1) { d.style.setProperty('--s', f + 'px'); if (d.scrollHeight <= room) break; }
                return [Math.round(f * 7.5) / 10, d.scrollHeight <= room && d.scrollWidth <= d.clientWidth]; })""")
            pg.pdf(path=str(HERE / "explainer_ko.pdf"), prefer_css_page_size=True, print_background=True)
            pg.set_viewport_size({"width": 794, "height": 1123})
            for i, s in enumerate(pg.query_selector_all("section"), 1):
                (HERE / "video/build").mkdir(exist_ok=True)
                s.screenshot(path=str(HERE / f"video/build/pdf_{i:02d}.png"))
            b.close()
    finally:
        tmp.unlink()
    print("쪽별 글자 크기(pt), 넘침 없음:", sizes)


if __name__ == "__main__":
    main()
