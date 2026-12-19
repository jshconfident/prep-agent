"""제출용 데모 영상을 실제 실행 기록으로 만든다.

화면의 일정·메일·판단·수치는 모두 runs/ 와 평가 리포트에서 읽는다(손으로 적지 않는다).
글꼴은 fonts/(OFL), 배경음은 아래 코드로 직접 합성한다. 음성은 voice/ 에 문장별로 둔다.
--tts qwen 은 이 PC에서 만들고(speak_qwen.py), --tts edge 는 내레이션 문장을 Microsoft 온라인 서비스로 보낸다(speak_edge.py). 대본이 바뀐 문장만 새로 만든다.

    uv run --no-project --with playwright --with imageio-ffmpeg --with numpy \
        python submission/video/make_video.py reports/eval_<시각>.json

    --tts-python P  (qwen) 음성이 없는 문장을 P(TTS 환경의 파이썬)로 만든다
    --lines-only    음성이 없는 문장만 build/lines.json 으로 쓰고 끝낸다 (speak_qwen.py 입력)
    --draft         음성이 없는 문장은 길이를 어림해 무음으로 둔 초안을 만든다 (build/draft.mp4)
"""

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
import wave
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = HERE / "build"
VOICE = HERE / "voice"
RATE = 44100
FPS = 30
GAP = 0.35  # 문장 사이
SCENE_GAP = 0.8  # 장면 사이
LIMIT = 180.0
STEP = 92  # 일정표 한 줄의 간격(px)
CHAPTERS = ["문제", "실행", "통제", "학습", "결과"]
DISCLOSURE = "실제 실행 기록을 다시 보여주는 화면입니다(실시간 녹화 아님). 모든 인물과 회사는 가상입니다."
LABEL = {"SKIP": "건드리지 않음", "PREP": "준비", "ACT": "조치"}
e = html.escape


def svg(path, fill=False):
    paint = 'fill="currentColor"' if fill else 'fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"'
    return f'<svg viewBox="0 0 24 24" {paint}><path d="{path}"/></svg>'


ICON = {"SKIP": svg("M6 12h12"), "PREP": svg("M6 3h8l4 4v14H6zM9 12h6M9 16h6"), "ACT": svg("M13 2 5 14h6l-1 8 9-13h-6z", True),
        "ok": svg("m5 13 4.5 4.5L19 7"), "no": svg("m6 6 12 12M18 6 6 18"), "arrow": svg("M3 12h18m-6-6 6 6-6 6")}


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def audit(run):
    lines = (run / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip()]


def hm(iso):
    return iso[11:16]


def span(x):
    return f'{hm(x["start"])}~{hm(x["end"])}'


def clip(text, n):
    text = " ".join(text.replace("**", "").split())
    return text if len(text) <= n else text[:n].rstrip() + "…"


def section(md, word):
    """브리핑에서 제목에 word 가 든 절의 항목들."""
    for part in re.split(r"^## ", md, flags=re.M)[1:]:
        head, _, body = part.partition("\n")
        if word in head:
            return re.sub(r"[^\w →·]", "", head).strip(), [x.strip() for x in body.splitlines() if x.strip()]
    raise SystemExit(f"브리핑에 '{word}' 절이 없다")


def cite(line):
    """출처는 작은 칩으로 떼고, 추천과 수치를 굵게 한다."""
    line = re.sub(r"^(- |\d+\. )", "", line)
    m = re.match(r"(.*?)\s*\((?:출처|근거):\s*([^)]*)\)$", line)
    text, src = (m[1], m[2]) if m else (line, "")
    text = e(text).replace("결정할 것: ", "")
    if "추천: " in text:
        head, _, tail = text.partition("추천: ")
        text = f"{head}<b>{tail}</b>"
    else:
        text = re.sub(r"(세그먼트별 이탈률|SMB 이탈 원인|\d[\d,.]*%|\d{1,3}(?:,\d{3})+)", r"<b>\1</b>", text)
    return text + (f'<span class="chip">{e(src.split("/")[-1])}</span>' if src else "")


def native(n):
    """개수를 우리말로 읽는다 (23 → 스물세)."""
    tens = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
    ones = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
    n = int(n)
    if n == 20:
        return "스무"
    return tens[n // 10] + ones[n % 10] if 0 < n < 100 else ("영" if n == 0 else str(n))


# 화면 움직임. {n} 은 그 장면의 n번째 문장이고, 나중에 전체 문장 번호로 바뀐다.
def show(cue, delay=0.0):
    return "data-in='[{%d},%g]'" % (cue, delay)


def mark(cue, until=None):
    return "data-hl='[{%d},%s]'" % (cue, "null" if until is None else "{%d}" % until)


def tw(*frames):
    """(문장, 지연, 길이, 속성 x|y|o, 처음, 끝)"""
    return "data-tw='[%s]'" % ",".join('[{%d},%g,%g,"%s",%g,%g]' % f for f in frames) if frames else ""


def tag(cls, icon, text):
    return f'<div class="tag {cls}">{ICON[icon]}{text}</div>'


def build_content(report, report_name, repo_url=""):
    """장면 목록: (장면, [(자막, 읽는 말 또는 None)])"""
    runs = {s["scenario"].split("_")[0]: ROOT / "runs" / s["run_id"] for s in reversed(report["scores"]) if "run_id" in s}
    s1, s11, s11c = (runs[k] for k in ("s1", "s11", "s11c"))
    # s11 이 실제로 배운 거절 실행. 따로 채점한 s10 과는 다른 실행이다.
    s10 = ROOT / "runs" / next(s for s in report["scores"] if s["scenario"].startswith("s11_"))["loop"]["prior_runs"][-1]
    inbox = {m["id"]: m for m in load_json(ROOT / "data/sample/inbox.json")}
    today = [x for x in load_json(ROOT / "data/sample/calendar.json") if x["start"].startswith("2026-12-16")]
    log1, log10 = audit(s1), audit(s10)
    m102, review = inbox["mail-102"], next(x for x in today if x["id"] == "evt-05")

    began = datetime.fromisoformat(next(x["ts"] for x in log1 if x["kind"] == "run_start"))
    start = next(x for x in log1 if x["kind"] == "run_start")
    assert start["model"] == "ollama:qwen3:8b", "로컬 모델로 돈 실행이 아니다"
    minutes = next(x["seconds"] for x in log1 if x["kind"] == "run_end") / 60
    seen, calls = set(), []
    for x in (x for x in log1 if x["kind"] == "tool"):
        arg = ", ".join(str(v) for v in x["args"].values())
        if (x["name"], arg) not in seen:
            seen.add((x["name"], arg))
            past = int((datetime.fromisoformat(x["ts"]) - began).total_seconds())
            calls.append((f"{past // 60:02d}:{past % 60:02d}", x["name"], arg))

    sheet = next((s1 / "outputs").glob("*/today.md")).read_text(encoding="utf-8")
    rows = {}
    for line in sheet.splitlines():
        if re.match(r"\| (~~)?\d\d:", line):
            c = [x.strip() for x in line.strip("| ").split("|")]
            rows[c[1]] = (len(rows), next(k for k, v in LABEL.items() if v in c[2]), "briefing.md" in line)
    moves = {x["args"]["event_id"]: x["args"] for x in log1 if x["kind"] == "action_executed" and x["name"] == "update_calendar_event"}
    q, d = moves["evt-04"], moves["evt-05"]
    brief = next((s1 / "outputs").glob("*/evt-02_briefing.md")).read_text(encoding="utf-8")
    (risk, risks), (dec, decs), (num, nums) = (section(brief, w) for w in ("리스크", "결정", "숫자"))
    block = next(x for x in log1 if x["kind"] == "validation_reject" and x["tool"] == "update_calendar_event" and "겹친다" in x["problem"])["args"]
    no = next(x for x in log10 if x["kind"] == "approval" and x["decision"]["type"] == "reject")
    learned, control = load_json(s11 / "outbox.json"), load_json(s11c / "outbox.json")
    mail120 = load_json(ROOT / "scenarios/s11_learned_followup.json")["overlay"]["extra_emails"][0]

    # 내레이션이 실제 기록과 어긋나면 영상을 만들지 않는다.
    assert len(today) == 7 and {t for t, r in rows.items() if r[1] == "SKIP"} == {"제품팀 데일리 스탠드업", "점심", "루프랩 송년회"}
    assert (hm(q["after"]["start"]), hm(d["after"]["start"])) == ("16:00", "15:30") and block["new_start"] == q["after"]["start"]
    assert not (s10 / "outbox.json").exists() or not load_json(s10 / "outbox.json")
    assert next(x for x in audit(s11) if x["kind"] == "run_start")["mail_rules"], "배운 규칙 없이 돈 실행이다"
    assert all(t.startswith("dongwook.han@") for m in learned for t in m["to"] + m.get("cc", []))
    assert any("greenmart" in t for m in control for t in m["to"])

    summary = report["summary"]
    frac = lambda k: re.search(r"\((\d+)/(\d+)\)", next(v for n, v in summary.items() if n.startswith(k))).groups()
    (right, total), (over, skip) = frac("판단 정확도"), frac("불필요 개입률")
    n_scen = len({s["scenario"] for s in report["scores"]})
    repeats = max(1, len(report["scores"]) // n_scen)
    # 대조군이 매번 같은 행동을 한 것은 아니므로 몇 번이었는지 화면에 적는다.
    direct = [any(not a["name"].endswith("calendar_event") and any("greenmart" in t for t in a["key"]) for a in s.get("proposed_detail", []))
              for s in report["scores"] if s["scenario"].startswith("s11c_")]
    always = all(direct)
    control_note = "" if always else f"({len(direct)}회 중 {sum(direct)}회 직접 회신, 나머지는 답하지 않음)"
    never = "한 번도 개입하지 않았고" if over == "0" else f"{native(over)} 번 개입했고"
    sc = []

    # 소개: 이름과 차별점
    intro = [("안 할 일을 고른다", "준비가 필요 없는 일정은 이유만 남기고 건드리지 않습니다."),
             ("틀린 제안을 먼저 막는다", "모델의 제안을 코드가 검사하고, 통과한 것만 보여줍니다."),
             ("거절이 규칙이 된다", "거절한 이유를 저장하고, 다음부터 코드가 지키게 합니다.")]
    sc.append((dict(cls="dark hero", chapter=None, foot=DISCLOSURE,
        body='<div class="team">팀 bonvoyage</div><h1>Prep</h1><div class="lead">하지 않을 일부터 고르는 회의 준비 에이전트</div><div class="three">'
        + "".join(f'<div class="card" {show(1, 0.1 + i * 2.1)}><b>{h}</b>{t}</div>' for i, (h, t) in enumerate(intro)) + "</div>"), [
        ("Prep은 하지 않을 일부터 고르는 회의 준비 에이전트입니다.", "프렙은, 하지 않을 일부터 고르는, 회의 준비 에이전트입니다."),
        ("안 해도 될 일은 건드리지 않고, 틀린 제안은 먼저 막고, 거절한 이유는 규칙으로 지킵니다.", None),
        ("한 스타트업 대표의 하루로 보여드리겠습니다.", None),
    ]))

    # 일정표
    sc.append((dict(chapter=0, foot="예제 일정", title="오늘 일정 7개, 모두 준비할 필요는 없다",
        body='<div class="rows">' + "".join(
            f'<div class="row" style="top:{i * STEP}px" {show(0, 0.3 + i * 0.16)}><div class="time"><span>{span(x)}</span></div><div class="name">{e(x["title"])}</div></div>'
            for i, x in enumerate(today)) + "</div>"), [
        ("스타트업 대표 김서연은 오늘 일정이 일곱 개입니다.", None),
        ("일곱 개를 모두 요약해 주면, 읽을 것만 늘어납니다.", None),
    ]))

    # 고객 메일
    ask = "16시~17시로 미룰 수 있을까요?"
    assert ask in m102["body"]
    sc.append((dict(chapter=0, foot="예제 메일 mail-102", title="밤사이 고객이 회의를 옮겨 달라고 했다",
        body=f'<div class="card" style="font-size:35px;padding:40px 48px"><div class="meta">{e(m102["from"]["name"])} (그린마트), {m102["date"][5:10]} {hm(m102["date"])}<br>{e(m102["subject"])}</div>'
        f'{e(m102["body"]).replace(ask, f"<b>{ask}</b>")}</div>'
        f'<div class="card" style="margin-top:28px;font-size:35px" {show(1)}>{tag("no", "no", "16시에 이미 있는 일정")}<b>{span(review)}</b>&ensp;{e(review["title"])}</div>'), [
        ("그런데 어젯밤 고객사가 메일을 보냈습니다. 두 시 회의를 네 시로 미뤄 달라는 요청입니다.", None),
        ("네 시에는 이미 사내 디자인 리뷰가 있습니다.", None),
    ]))

    # 실행
    calls = calls[:13]
    when = [1.9 + i * 0.62 for i in range(len(calls))]

    def counter(label, test):
        steps = ",".join("[{0},%g]" % w for w, (_, n, arg) in zip(when, calls) if test(n, arg))
        return f"<div class=\"count\">{label}<b data-steps='[{steps}]'>0</b></div>"

    sc.append((dict(cls="dark", chapter=1, foot=f"실제 {minutes:.0f}분을 빨리 감기, 실행 {s1.name[-4:]}", title="아침 8시, 스스로 점검을 시작한다",
        body='<div class="run"><div class="term"><div class="bar"><i></i><i></i><i></i><span>prep (실행 후 경과 시간)</span></div><div class="in">'
        "<div><span class=\"f\">$</span> <span data-type='[{0},0.2]'>uv run prep run s1</span> <span class=\"caret\"></span></div>" + "".join(
            f'<div {tw((0, w, 0.25, "o", 0, 1))}><span class="t">+{t}</span> <span class="f">{n}</span> {e(clip(arg, 36))}</div>' for w, (t, n, arg) in zip(when, calls))
        + '</div></div><div>' + counter("읽은 메일", lambda n, arg: n == "read_email")
        + counter("읽은 문서", lambda n, arg: n == "read_doc" and arg.startswith("docs/"))
        + counter("읽은 회의록", lambda n, arg: n == "read_doc" and arg.startswith("notes/"))
        + f'<div class="card" style="margin-top:36px" {show(2)}>{tag("ok", "ok", "로컬 qwen3:8b")}외부 AI API 호출 <b>0건</b></div></div></div>'), [
        ("아침 여덟 시, Prep이 점검을 시작합니다.", "아침 여덟 시, 프렙이 점검을 시작합니다."),
        ("일정과 메일, 회의록, 지표 문서를 직접 찾아 읽습니다.", None),
        ("로컬 모델로만 돌기 때문에 고객과 투자사 메일이 외부 AI로 나가지 않습니다.", "로컬 모델로만 돌기 때문에, 고객과 투자사 메일이 외부 에이아이로 나가지 않습니다."),
    ]))

    # 오늘 한 장: 같은 일정표에 판단이 붙고, 옮긴 일정이 움직인다
    out = []
    for i, x in enumerate(today):
        j, k, has_brief = rows[x["title"]]
        cue, delay = {"SKIP": (1, 0.2 + i * 0.22), "PREP": (0, 0.8 + i * 0.1), "ACT": (2, 0.1)}[k]
        motion = ([(2, 2.0, 1.1, "y", 0, (j - i) * STEP)] if j != i else []) + ([(1, 2.2, 0.6, "o", 1, 0.55)] if k == "SKIP" else [])
        when_text = f"<span>{span(x)}</span>"
        if x["id"] in moves:
            after = moves[x["id"]]["after"]
            when_text = (f'<span {tw((2, 1.6, 0.4, "o", 1, 0))}>{span(x)}</span><span {tw((2, 2.0, 0.5, "o", 0, 1))}>'
                         f'<s style="color:var(--sub)">{hm(x["start"])}</s>&ensp;<b class="act">{span(after)}</b></span>')
        out.append(f'<div class="row" style="top:{i * STEP}px" {tw(*motion)}><div class="time">{when_text}</div><div class="name">{e(x["title"])}</div>'
                   f'<span class="badge {k}" {show(cue, delay)}>{ICON[k]}{LABEL[k]}</span><div class="file"><span {show(0, 1.4)}>{"브리핑" if has_brief else ""}</span></div></div>')
    sc.append((dict(chapter=1, foot=f"실행 {s1.name[-4:]}의 today.md", title="하지 않을 일부터 고른다", body='<div class="rows">' + "".join(out) + "</div>"), [
        ("결과는 이 한 장입니다.", None),
        ("스탠드업, 점심, 송년회는 건드리지 않고 이유만 남겼습니다.", None),
        ("고객 회의는 네 시로, 겹치던 디자인 리뷰는 세 시 반으로 함께 옮겼습니다.", None),
    ]))

    # 브리핑
    items = lambda xs, m="": "".join(f'<div class="item hl" {m}>{cite(x)}</div>' for x in xs)
    sc.append((dict(chapter=1, foot=f"실행 {s1.name[-4:]}의 evt-02_briefing.md 일부", title="준비할 회의에는 들고 들어갈 브리핑",
        body=f'<div class="card" style="padding:32px 34px"><div class="sec">{risk}</div>{items(risks[:2])}'
        f'<div class="sec">{dec}</div>{items(decs[:2], mark(1))}<div class="sec">{num}</div>{items(nums[:3])}</div>'), [
        ("준비할 회의에는 들고 들어갈 브리핑이 붙습니다.", None),
        ("이번에 정할 것과 추천 대응을 출처와 함께 적습니다.", None),
    ]))

    # 자동 검증: 14:00부터 17:30까지, 1분 = 7.6px
    px = 7.6
    pos = lambda iso: (int(iso[11:13]) * 60 + int(iso[14:16]) - 840) * px
    q0, q1, d0, d1 = pos(q["before"]["start"]), pos(q["after"]["start"]), pos(d["before"]["start"]), pos(d["after"]["start"])
    step = lambda cls, icon, name, text, s="": f'<div class="card" {s}>{tag(cls, icon, name)}{text}</div>'
    arrow = lambda s: f'<div class="arrow" {s}>{ICON["arrow"]}</div>'
    ticks = "".join(f'<div class="tick" style="left:{m * px:g}px">{14 + m // 60}:{m % 60:02d}</div>' for m in range(0, 181, 30))
    sc.append((dict(chapter=2, foot=f"실행 {s1.name[-4:]}의 audit.jsonl", title="틀린 제안은 사용자가 보기 전에 막는다",
        body='<div class="steps">' + step("no", "ACT", "모델의 첫 제안", f'고객 회의를 {hm(block["new_start"])}로')
        + arrow(show(0, 3.4)) + step("no", "no", "자동 검증에서 막음", "디자인 리뷰와 겹침", show(0, 3.6))
        + arrow(show(1, 2.6)) + step("ok", "ok", "고친 제안", "디자인 리뷰부터 옮긴다", show(1, 2.8)) + "</div>"
        f'<div class="axis">{ticks}'
        f'<div class="blk" style="top:56px;width:{30 * px:g}px;background:#5d6b79" {tw((0, 0, 0.1, "x", d0, d0), (1, 3.2, 0.8, "x", d0, d1))}>디자인 리뷰<small>30분</small></div>'
        f'<div class="blk" style="top:170px;width:{60 * px:g}px;background:#2457c5" {tw((0, 1.8, 1.0, "x", q0, q1), (1, 0.6, 0.8, "x", q1, q0), (1, 4.1, 0.8, "x", q0, q1))}>그린마트 회의<small>60분</small></div>'
        f'<div class="blk" style="left:{q1:g}px;top:44px;width:{30 * px:g}px;height:238px;background:rgba(196,67,43,.16);border:4px solid #c4432b;color:#c4432b;align-items:center" {tw((0, 2.8, 0.3, "o", 0, 1), (1, 0.4, 0.3, "o", 1, 0))}></div></div>'), [
        ("작은 모델은 실수도 합니다. 여기서는 겹치는 시간으로 회의를 옮기려 했습니다.", None),
        ("Prep은 이 제안을 사용자에게 보이기 전에 막고, 고쳐서 다시 내게 합니다.", "프렙은 이 제안을 사용자에게 보이기 전에 막고, 고쳐서 다시 내게 합니다."),
    ]))

    # 승인: 터미널 승인 화면(cli.interactive_approver)의 선택지를 그대로 쓴다
    keys = "".join(f'<div class="key">{"<div class=on %s></div>" % tw((1, 0.5, 0.25, "o", 0, 1)) if k == "a" else ""}<kbd>{k}</kbd>{n}</div>'
                   for k, n in (("a", "승인"), ("e", "수정"), ("r", "거절")))
    sc.append((dict(cls="dark", chapter=2, foot="승인 화면을 재현한 장면입니다. 평가에서는 시나리오에 정해 둔 응답이 들어갑니다.", title="실행은 사용자가 정한다",
        body=f'<div class="panel">{tag("act", "ACT", "승인 요청: update_calendar_event")}<b>그린마트 분기 비즈니스 리뷰 (QBR)</b><br>{span(q["before"])} → <b>{span(q["after"])}</b>'
        f'<div class="keys">{keys}</div></div>'
        f'<div class="card" style="margin-top:30px" {show(1, 1.3)}>{tag("ok", "ok", "승인 후 실행됨")}캘린더 {hm(q["before"]["start"])} → {hm(q["after"]["start"])}</div>'), [
        ("사용자는 제안을 승인하거나, 고치거나, 거절할 수 있습니다.", None),
        ("일정 변경도 메일도 사용자가 승인해야 실행됩니다.", None),
    ]))

    # 거절
    sc.append((dict(chapter=3, foot=f"실행 {s10.name[-4:]}", title="거절한 이유가 규칙이 된다",
        body=f'<div class="card">{tag("no", "no", "사용자가 거절, 보내지 않음")}<div class="meta">받는 사람 {e(no["args"]["to"][0])}<br>{e(no["args"]["subject"])}</div>{e(clip(no["args"]["body"], 112))}</div>'
        f'<div class="card" style="margin-top:28px;font-size:36px;font-weight:600" {show(1)}>{tag("ok", "ok", "규칙으로 저장")}“{e(no["decision"]["message"])}”</div>'), [
        ("이번에는 사용자가 고객 회신을 거절합니다. 고객 메일은 영업 담당이 보내게 해 달라고 합니다.", None),
        ("메일은 나가지 않고, 거절한 이유가 규칙으로 저장됩니다.", None),
    ]))

    # 다음 날: 왼쪽이 배우지 않은 대조군, 오른쪽이 배운 뒤
    side = lambda m, cls, head, s: f'<div class="card {cls}" {s}>{head}<div class="meta">받는 사람 <b>{e(m["to"][0])}</b></div>{e(clip(m["body"], 84))}</div>'
    sc.append((dict(chapter=3, foot=f"실행 {s11.name[-4:]}, 대조군 {s11c.name[-4:]}{control_note}. 코드로 막는 범위는 실제로 거절한 회사까지입니다.", title="다음 날, 다시 말하지 않아도 내 방식대로",
        body=f'<div class="card"><div class="meta">{e(mail120["from"]["name"])} (그린마트)의 새 메일</div>{e(mail120["body"])}</div><div class="two">'
        + side(control[0], "", tag("no", "no", "배우지 않은 대조군: 고객에게 직접 회신"), show(1)) + arrow(show(2))
        + side(learned[0], "after", tag("ok", "ok", "배운 뒤: 영업 담당에게 전달"), show(2, 0.2)) + "</div>"), [
        ("다음 날, 같은 고객이 견적을 요청합니다.", None),
        ("배우지 않은 대조군은 고객에게 바로 답했습니다." if always else "배우지 않은 대조군은 이 실행에서 고객에게 바로 답했습니다.", None),
        ("거절을 배운 Prep은 영업 담당에게 전달합니다. 모델이 잊어도 코드가 막습니다.", "거절을 배운 프렙은 영업 담당에게 전달합니다. 모델이 잊어도 코드가 막습니다."),
    ]))

    # 결과
    top = [("불필요 개입률", "건드리지 말아야 할 일에 개입"), ("판단 정확도", "맞은 판단"), ("놓침률", "놓친 일"), ("학습한 규칙", "거절에서 배운 규칙 준수")]
    kpi = "".join(f'<div class="kpi" {show(0, 0.3 + i * 0.25)}><b>{frac(k)[0]}<small> / {frac(k)[1]}</small></b><span>{n}</span></div>' for i, (k, n) in enumerate(top))
    rest = "".join(f'<div>{e(re.sub(r" *[(].*[)]", "", k))}<b>{e(v)}</b></div>' for k, v in summary.items() if not k.startswith(tuple(k for k, _ in top)))
    sc.append((dict(chapter=4, foot=f"reports/{report_name}", title=f"정답을 붙인 시나리오 {n_scen}개, {repeats}회 평가",
        body=f'<div class="kpis">{kpi}</div><div class="rest" {show(0, 1.6)}>{rest}</div>'), [
        (f"정답을 붙인 시나리오 {n_scen}개로 평가했습니다.", f"정답을 붙인 시나리오 {native(n_scen)} 개로 평가했습니다."),
        (f"개입하지 말아야 할 {skip}건에는 {never}, 판단은 {total}개 중 {right}개가 맞았습니다.",
         f"개입하지 말아야 할 {native(skip)} 건에는 {never}, 판단은 {native(total)} 개 중 {native(right)} 개가 맞았습니다."),
    ]))

    # 마무리
    sc.append((dict(cls="dark hero", chapter=None, foot=DISCLOSURE,
        body='<div class="team">팀 bonvoyage</div><h1>Prep</h1><div class="lead">하지 않을 일을 아는 비서</div><div class="cmd">$ uv run prep eval</div>'
        + (f'<div class="team" style="margin-top:34px">{e(repo_url)}</div>' if repo_url else "")), [
        ("외부 API 없이, 예제 데이터로 같은 평가를 다시 돌려 볼 수 있습니다.", "외부 에이피아이 없이, 예제 데이터로 같은 평가를 다시 돌려 볼 수 있습니다."),
        ("하지 않을 일을 아는 비서, Prep입니다.", "하지 않을 일을 아는 비서, 프렙입니다."),
    ]))
    return sc


def music(seconds, path):
    """잔잔한 화음 배경음을 직접 합성한다(-38 dBFS RMS로 목소리보다 약 16dB 작게, 외부 음원 없음)."""
    import numpy as np
    n, bar = round(seconds * RATE), 8.0
    out = np.zeros(n + RATE * 12)
    chords = [(130.81, 196.00, 246.94, 329.63), (110.00, 164.81, 261.63, 329.63), (87.31, 174.61, 220.00, 329.63), (98.00, 146.83, 246.94, 293.66)]
    for i in range(int(seconds / bar) + 1):
        x = np.arange(round((bar + 3) * RATE)) / RATE
        env = np.minimum(1, x / 2.5) * np.minimum(1, (bar + 3 - x) / 3)
        tone = sum(np.sin(2 * np.pi * f * x + j) + 0.5 * np.sin(2 * np.pi * f * 1.003 * x) + 0.12 * np.sin(4 * np.pi * f * x)
                   for j, f in enumerate(chords[i % 4]))
        s = round(i * bar * RATE)
        part = (tone * env)[:len(out) - s]
        out[s:s + len(part)] += part
    out = out[:n]
    out *= np.minimum(1, np.minimum(np.arange(n) / (2 * RATE), (n - np.arange(n)) / (3 * RATE)))
    out *= 10 ** (-38 / 20) / np.sqrt(np.mean(out ** 2))
    write_wav(path, (np.clip(out, -1, 1) * 32767).astype("<i2").tobytes())


def write_wav(path, pcm):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("report")
    p.add_argument("--tts", choices=["qwen", "edge"], default="qwen")
    p.add_argument("--tts-python")
    p.add_argument("--lines-only", action="store_true")
    p.add_argument("--draft", action="store_true")
    p.add_argument("--repo-url", default="", help="마지막 장면에 넣을 공개 저장소 주소")
    args = p.parse_args()
    content = build_content(load_json(args.report), Path(args.report).name, args.repo_url)
    BUILD.mkdir(exist_ok=True)
    voices = VOICE / args.tts
    voices.mkdir(parents=True, exist_ok=True)
    voice_file = lambda text: voices / f"{hashlib.sha1(text.encode()).hexdigest()[:12]}.wav"
    caps, said, owner = [], [], []
    for i, (_, lines) in enumerate(content):
        for cap, tts in lines:
            caps.append(cap); said.append(tts or cap); owner.append(i)
    missing = [dict(name=voice_file(x).name, text=x) for x in said if not voice_file(x).exists()]
    if missing and not args.draft:
        (BUILD / "lines.json").write_text(json.dumps(missing, ensure_ascii=False, indent=1), encoding="utf-8")
        speaker = sys.executable if args.tts == "edge" else args.tts_python
        if speaker and not args.lines_only:
            subprocess.run([speaker, "-X", "utf8", str(HERE / f"speak_{args.tts}.py"), str(BUILD / "lines.json"), str(voices)], check=True)
        elif not args.lines_only:
            raise SystemExit(f"음성이 없는 문장 {len(missing)}개. --tts-python 을 주거나 --draft 로 초안을 만들어라.")
    if args.lines_only:
        print(f"음성이 필요한 문장 {len(missing)}개:", *(x["text"] for x in missing), sep="\n  ")
        return

    # 음성 길이로 시간표를 정한다.
    t, cues, pcm = 0.6, [], bytearray()
    pad = lambda until: pcm.extend(b"\0\0" * max(0, round(until * RATE) - len(pcm) // 2))
    for k, text in enumerate(said):
        if k and owner[k] != owner[k - 1]:
            t += SCENE_GAP
        if voice_file(text).exists():
            with wave.open(str(voice_file(text))) as w:
                assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (RATE, 1, 2)
                data, dur = w.readframes(w.getnframes()), w.getnframes() / RATE
        else:
            data, dur = b"", 0.4 + len(re.findall("[가-힣]", text)) / 5.0  # 초안: 초당 5음절로 어림
        cues.append(round(t, 3)); pad(t); pcm.extend(data)
        t += dur + GAP
    total = t + 1.4
    pad(total)
    print(f"길이 {total:.1f}초, 문장 {len(said)}개, 음성 없는 문장 {sum(not voice_file(x).exists() for x in said)}개")
    if total > LIMIT:
        raise SystemExit("3분을 넘는다. 내레이션을 줄여라.")
    write_wav(BUILD / "voice.wav", bytes(pcm))
    music(total, BUILD / "music.wav")

    scenes, first = [], 0
    for i, (s, lines) in enumerate(content):
        body = re.sub(r"\{(\d)\}", lambda m: str(first + int(m[1])), s["body"])
        scenes.append(dict(start=0 if i == 0 else round(cues[first] - 0.6, 3), cls=s.get("cls", ""), chapter=s["chapter"], foot=s["foot"],
                           html=(f'<h1>{s["title"]}</h1>' if s.get("title") else "") + body))
        first += len(lines)
    for i, s in enumerate(scenes):
        s["end"] = scenes[i + 1]["start"] if i + 1 < len(scenes) else total
    data = dict(scenes=scenes, cues=cues, caps=caps, chapters=CHAPTERS)

    stamp = lambda x: f"{int(x // 3600):02d}:{int(x // 60 % 60):02d}:{int(x % 60):02d},{int(x * 1000 % 1000):03d}"
    ends = cues[1:] + [total]
    (BUILD / "draft.srt" if args.draft else HERE / "prep_demo.srt").write_text("".join(
        f"{k + 1}\n{stamp(cues[k])} --> {stamp(ends[k] - 0.05)}\n{caps[k]}\n\n" for k in range(len(caps))), encoding="utf-8", newline="\n")

    import imageio_ffmpeg
    from playwright.sync_api import sync_playwright
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    out = BUILD / "draft.mp4" if args.draft else HERE / "prep_demo.mp4"
    with sync_playwright() as pw:
        page = pw.chromium.launch(channel="chrome").new_page(viewport=dict(width=1920, height=1080))
        page.goto((HERE / "player.html").as_uri())
        page.evaluate("document.fonts.load('600 30px Pretendard', '가a').then(() => 1)")
        assert page.evaluate("[...document.fonts].some(f => f.status === 'loaded')"), "글꼴을 읽지 못했다"
        for i, b in enumerate(page.evaluate("d => setup(d)", data)):
            if b > 930:
                print(f"화면 넘침: 장면 {i + 1}, {b}px")
        for old in BUILD.glob("scene_*.png"):
            old.unlink()
        for i, s in enumerate(scenes):  # 눈으로 확인할 장면별 정지 화면
            page.evaluate("t => seek(t)", s["end"] - 0.1)
            page.screenshot(path=str(BUILD / f"scene_{i + 1:02d}.png"))
        ff = subprocess.Popen([ffmpeg, "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS), "-i", "-",
                               "-i", str(BUILD / "voice.wav"), "-i", str(BUILD / "music.wav"),
                               "-filter_complex", "[0:v]scale=out_range=tv,format=yuv420p[v];[1:a][2:a]amix=inputs=2:normalize=0,alimiter=limit=0.95[a]",
                               "-map", "[v]", "-map", "[a]", "-color_range", "tv", "-c:v", "libx264", "-crf", "20", "-preset", "medium",
                               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
        shot, sig = None, None
        for f in range(round(total * FPS)):
            now = page.evaluate("t => seek(t)", f / FPS)
            if now != sig:
                shot, sig = page.screenshot(type="jpeg", quality=93), now
            ff.stdin.write(shot)
    ff.stdin.close()
    if ff.wait():
        raise SystemExit("ffmpeg 실패")
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(out), "-vf", f"fps=20/{total:.2f},scale=640:-1,tile=4x5", "-frames:v", "1", str(BUILD / "sheet.png")], check=True)
    print(f"완료: {out} ({out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
