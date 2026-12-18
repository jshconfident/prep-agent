"""제출용 데모 영상을 실제 실행 기록으로 만든다.

화면의 일정·메일·판단·수치는 모두 runs/ 와 평가 리포트에서 읽는다(손으로 적지 않는다).
음성은 이 PC의 Windows 음성으로 합성하므로 내용이 외부로 나가지 않는다.

    uv run --no-project --with playwright --with imageio-ffmpeg \
        python submission/video/make_video.py reports/eval_<시각>.json
"""

import html
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = HERE / "build"
FPS = 20
GAP = 0.35  # 문장 사이
SCENE_GAP = 0.8  # 장면 사이
LIMIT = 180.0
e = html.escape


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def audit(run):
    lines = (run / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip()]


def hm(iso):
    return iso[11:16]


def section(md, word):
    """브리핑에서 제목에 word 가 든 절의 항목들."""
    for part in re.split(r"^## ", md, flags=re.M)[1:]:
        head, _, body = part.partition("\n")
        if word in head:
            return head.strip(), [x.strip() for x in body.splitlines() if x.strip()]
    raise SystemExit(f"브리핑에 '{word}' 절이 없다")


def cite(line):
    """줄 끝의 출처를 흐리게 표시한다."""
    line = re.sub(r"^(- |\d+\. )", "", line)
    m = re.match(r"(.*?)\s*(\((?:출처|근거)[^)]*\))$", line)
    return f'{e(m[1])} <span class="src">{e(m[2])}</span>' if m else e(line)


def build_content(report):
    runs = {s["scenario"].split("_")[0]: ROOT / "runs" / s["run_id"] for s in report["scores"]}
    s1, s11, s11c = (runs[k] for k in ("s1", "s11", "s11c"))
    # s11 이 실제로 배운 거절 실행. 따로 채점한 s10 과는 다른 실행이다.
    prior = next(s for s in report["scores"] if s["scenario"].startswith("s11_"))["loop"]["prior_runs"][-1]
    s10 = ROOT / "runs" / prior
    inbox = {m["id"]: m for m in load_json(ROOT / "data/sample/inbox.json")}
    events = load_json(ROOT / "data/sample/calendar.json")
    today = [x for x in events if x["start"].startswith("2026-12-16")]
    log1, log10 = audit(s1), audit(s10)

    # 2. 고객 메일
    m102 = inbox["mail-102"]
    review = next(x for x in today if x["id"] == "evt-05")

    # 3. 도구 호출
    tools = [x for x in log1 if x["kind"] == "tool"]
    seconds = next(x["seconds"] for x in log1 if x["kind"] == "run_end")
    seen, term = set(), []
    for x in tools:
        arg = ", ".join(str(v) for v in x["args"].values())
        if (x["name"], arg) not in seen:
            seen.add((x["name"], arg))
            term.append((x["ts"][11:19], x["name"], arg))

    # 4. 오늘 한 장
    sheet = next((s1 / "outputs").glob("*/today.md")).read_text(encoding="utf-8")
    rows = []
    for line in sheet.splitlines():
        if re.match(r"\| (~~)?\d\d:", line):
            c = [x.strip() for x in line.strip("| ").split("|")]
            when = re.sub(r"~~(.*?)~~", r"<s>\1</s>", e(c[0]))
            when = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", when)
            rows.append((when, c[1], c[2], "브리핑" if "briefing.md" in line else ""))
    n_skip = sum("건드리지" in r[2] for r in rows)
    moves = {x["args"]["event_id"]: x["args"] for x in log1
             if x["kind"] == "action_executed" and x["name"] == "update_calendar_event"}
    # 내레이션이 실제와 어긋나면 영상을 만들지 않는다.
    assert len(rows) == 7 and n_skip == 3, (len(rows), n_skip)
    assert hm(moves["evt-04"]["after"]["start"]) == "16:00"
    assert hm(moves["evt-05"]["after"]["start"]) == "15:30"

    # 5. 투자사 브리핑
    brief = next((s1 / "outputs").glob("*/evt-02_briefing.md")).read_text(encoding="utf-8")
    risk, risks = section(brief, "리스크")
    dec, decs = section(brief, "결정")
    num, nums = section(brief, "숫자")
    assert "세그먼트별 이탈률" in " ".join(risks)

    # 6. 사용자에게 보이기 전에 막은 제안
    block = next(x for x in log1 if x["kind"] == "validation_reject"
                 and x["tool"] == "update_calendar_event" and "겹친다" in x["problem"])

    # 7. 거절 → 학습 → 다음 실행
    no = next(x for x in log10 if x["kind"] == "approval" and x["decision"]["type"] == "reject")
    assert not (s10 / "outbox.json").exists() or not load_json(s10 / "outbox.json")
    learned = load_json(s11 / "outbox.json")
    control = load_json(s11c / "outbox.json")
    assert all(t.startswith("dongwook.han@") for m in learned for t in m["to"] + m.get("cc", []))
    assert any("greenmart" in t for m in control for t in m["to"])
    mail120 = load_json(ROOT / "scenarios/s11_learned_followup.json")["overlay"]["extra_emails"][0]

    # 8. 결과
    summary = report["summary"]
    frac = lambda k: re.search(r"\((\d+)/(\d+)\)", next(v for n, v in summary.items() if n.startswith(k))).groups()
    ok, total = frac("판단 정확도")
    over, skip = frac("불필요 개입률")
    n_scen = len({s["scenario"] for s in report["scores"]})
    repeats = max(1, len(report["scores"]) // n_scen)

    def mail(m, cls="", tag="", data=""):
        return (f'<div class="card {cls}" {data}>' + (f'<span class="tag">{tag}</span>' if tag else "")
                + f'<div class="meta">{m["head"]}</div>{e(m["body"])}</div>')

    def clip(text, n):
        text = " ".join(text.replace("**", "").split())
        return text if len(text) <= n else text[:n].rstrip() + "…"

    sc = []  # (장면, [(자막, 읽는 말)])

    sc.append((dict(kick="사용자와 문제", title="오늘 일정 7개, 모두 준비할 필요는 없다", src="예제 일정 data/sample/calendar.json",
        body="<table>" + "".join(
            f'<tr data-in="{{0}}+{0.4 + i * 0.22:.2f}"><td style="width:260px">{hm(x["start"])}~{hm(x["end"])}</td><td>{e(x["title"])}</td></tr>'
            for i, x in enumerate(today)) + "</table>"), [
        ("스타트업 대표 김서연은 오늘 일정이 일곱 개입니다.", None),
        ("흔한 AI 비서는 일곱 개를 모두 요약합니다. 읽을 것만 늘어납니다.", "흔한 에이아이 비서는 일곱 개를 모두 요약합니다. 읽을 것만 늘어납니다."),
    ]))
    sc.append((dict(kick="어젯밤 도착한 메일", title="일정은 밤사이에도 바뀐다", src="예제 메일 mail-102",
        body=mail(dict(head=f'{e(m102["from"]["name"])} (그린마트) · {m102["date"][5:10]} {hm(m102["date"])} · {e(m102["subject"])}', body=m102["body"]))
        + f'<div class="card bad" data-in="{{1}}"><span class="tag">16시에 이미 있는 일정</span><br>{hm(review["start"])}~{hm(review["end"])} {e(review["title"])}</div>'), [
        ("그런데 어젯밤 고객사가 메일을 보냈습니다. 두 시 회의를 네 시로 미뤄 달라는 요청입니다.", None),
        ("네 시에는 이미 사내 디자인 리뷰가 있습니다.", None),
    ]))
    step = 0.42
    sc.append((dict(kick="정상 작동", title="아침 8시, 스스로 점검을 시작한다", src=f"{s1.name} · 실제 {seconds / 60:.0f}분을 빨리 감기",
        body='<div class="term"><div><span class="ok">$</span> uv run prep run s1</div>' + "".join(
            f'<div data-in="{{0}}+{1.2 + i * step:.2f}"><span style="color:#8b98a5">{t}</span> <span class="ok">{n}</span> {e(clip(a, 70))}</div>'
            for i, (t, n, a) in enumerate(term[:14])) + "</div>"), [
        ("아침 여덟 시, Prep이 점검을 시작합니다.", "아침 여덟 시, 프렙이 점검을 시작합니다."),
        ("일정과 메일, 회의록, 지표 문서를 직접 찾아 읽습니다.", None),
        ("로컬 모델로만 돌기 때문에 고객과 투자사 메일이 외부 AI로 나가지 않습니다.", "로컬 모델로만 돌기 때문에, 고객과 투자사 메일이 외부 에이아이로 나가지 않습니다."),
    ]))
    def row(r):
        hl = "{1}-{2}" if "건드리지" in r[2] else ("{2}" if "조치" in r[2] else "")
        return (f'<tr class="hl" {f"""data-hl="{hl}" """ if hl else ""}><td style="width:360px">{r[0]}</td><td>{e(r[1])}</td>'
                f'<td style="width:250px">{e(r[2])}</td><td style="width:130px">{r[3]}</td></tr>')
    sc.append((dict(kick="결과물", title="오늘 한 장", src=f"{s1.name}/outputs/…/today.md",
        body="<table><tr><th>시간</th><th>일정</th><th>판단</th><th>준비물</th></tr>" + "".join(map(row, rows)) + "</table>"
        '<div class="note">이 표는 모델이 쓴 글이 아니라 판단 기록과 실행 결과로 만듭니다. 승인과 거절은 평가 시나리오에 정해 둔 사용자 응답입니다.</div>'), [
        ("결과는 이 한 장입니다.", None),
        ("스탠드업, 점심, 송년회는 건드리지 않고 이유만 남겼습니다.", None),
        ("고객 회의는 네 시로, 겹치던 디자인 리뷰는 세 시 반으로 함께 옮겼습니다.", None),
        ("일정 변경도 메일도 사용자가 승인해야 실행됩니다.", None),
    ]))
    lis = lambda xs, k: "".join(f'<div class="hl" data-hl="{k}">· {cite(x)}</div>' for x in xs)
    sc.append((dict(kick="결과물", title="투자사 미팅 브리핑", src=f"{s1.name}/outputs/…/evt-02_briefing.md (일부)",
        body=f'<div class="card" style="font-size:27px"><h3>{e(risk)}</h3>{lis(risks[:2], "{1}-{2}")}<h3>{e(dec)}</h3>{lis(decs[:2], "{2}")}<h3>{e(num)}</h3>{"".join(f"<div>· {cite(x)}</div>" for x in nums[:3])}</div>'), [
        ("준비할 회의에는 들고 들어갈 브리핑이 붙습니다.", None),
        ("지난 미팅에서 약속한 이탈률 자료가 아직 제대로 공유되지 않았다는 점을 먼저 짚고,", None),
        ("이번에 정할 것과 추천 대응을 출처와 함께 적습니다.", None),
    ]))
    a = block["args"]
    sc.append((dict(kick="정정", title="틀린 제안은 사용자에게 보이기 전에 막는다", src=f"{s1.name}/audit.jsonl",
        body=f'<div class="card bad"><span class="tag">모델의 첫 제안</span><br>그린마트 QBR을 {hm(a["new_start"])}~{hm(a["new_end"])}로 변경</div>'
        f'<div class="card bad" data-in="{{0}}+3"><span class="tag">자동 검증에서 막음</span><br>{e(block["problem"].split(". ")[0])}</div>'
        f'<div class="card good" data-in="{{1}}+1.5"><span class="tag">고친 제안 → 승인 후 실행</span><br>'
        + "<br>".join(f'{n} {hm(moves[k]["before"]["start"])} → {hm(moves[k]["after"]["start"])}' for k, n in (("evt-05", "① 디자인 리뷰"), ("evt-04", "② 그린마트 QBR"))) + "</div>"), [
        ("작은 모델은 실수도 합니다. 여기서는 겹치는 시간으로 회의를 옮기려 했습니다.", None),
        ("Prep은 이 제안을 사용자에게 보이기 전에 막고, 고쳐서 다시 내게 합니다.", "프렙은 이 제안을 사용자에게 보이기 전에 막고, 고쳐서 다시 내게 합니다."),
    ]))
    sc.append((dict(kick="거절", title="거절한 이유가 다음부터 지킬 규칙이 된다", src=s10.name,
        body=mail(dict(head=f'받는 사람 {e(no["args"]["to"][0])} · {e(no["args"]["subject"])}', body=clip(no["args"]["body"], 130)), "bad", "사용자가 거절 — 보내지 않음")
        + f'<div class="card good" data-in="{{1}}"><span class="tag">저장된 이유</span><br>“{e(no["decision"]["message"])}”</div>'), [
        ("이번에는 사용자가 고객 회신을 거절합니다. 고객 메일은 영업 담당이 보내게 해 달라고 합니다.", None),
        ("메일은 나가지 않고, 이 이유가 규칙으로 저장됩니다.", None),
    ]))
    sc.append((dict(kick="다음 날, 같은 고객의 새 메일", title="다시 말하지 않아도 내 방식대로", src=f"{s11.name} · 대조군 …{s11c.name[-9:]}",
        body=mail(dict(head=f'{e(mail120["from"]["name"])} (그린마트) · {e(mail120["subject"])}', body=mail120["body"]))
        + '<div class="cols" style="margin-top:28px">'
        + mail(dict(head=f'받는 사람 {e(learned[0]["to"][0])}', body=clip(learned[0]["body"], 100)), "good", "배운 뒤: 영업 담당에게 전달", 'data-in="{0}+2.5"')
        + mail(dict(head=f'받는 사람 {e(control[0]["to"][0])}', body=clip(control[0]["body"], 100)), "bad", "배우기 전(대조군): 고객에게 직접 회신", 'data-in="{1}"') + "</div>"), [
        ("다음 날 같은 고객이 견적을 요청하자, Prep은 고객이 아니라 영업 담당에게 전달합니다.", "다음 날 같은 고객이 견적을 요청하자, 프렙은 고객이 아니라 영업 담당에게 전달합니다."),
        ("배우지 않은 대조군은 고객에게 바로 답했습니다.", None),
    ]))
    sc.append((dict(kick="결과", title=f"정답을 붙인 시나리오 {n_scen}개, 반복 {repeats}회", src=f"reports/{Path(sys.argv[1]).name}",
        body='<table style="font-size:25px">' + "".join(
            f'<tr class="hl" {"data-hl=%s{1}%s" % (chr(34), chr(34)) if k.startswith(("판단 정확도", "불필요 개입률")) else ""}><td style="padding:6px 22px">{e(k)}</td><td style="padding:6px 22px;width:340px"><b>{e(v)}</b></td></tr>'
            for k, v in summary.items()) + "</table>"), [
        (f"정답을 붙인 시나리오 {n_scen}개로 평가했습니다.", f"정답을 붙인 시나리오 {n_scen}개로 평가했습니다."),
        (f"판단은 {total}개 중 {ok}개가 맞았고, 불필요한 개입은 {skip}건 중 {over}건입니다.", None),
        ("외부 API 없이, 예제 데이터로 같은 평가를 다시 돌려 볼 수 있습니다.", "외부 에이피아이 없이, 예제 데이터로 같은 평가를 다시 돌려 볼 수 있습니다."),
    ]))
    sc.append((dict(cls="big", kick="팀 bonvoyage", title="Prep<br>하지 않을 일을 아는 개인 비서", src="LangChain Deep Agents · Ollama qwen3:8b", body=""), [
        ("하지 않을 일을 아는 비서, Prep입니다.", "하지 않을 일을 아는 비서, 프렙입니다."),
    ]))
    return sc


def main():
    report = load_json(sys.argv[1])
    content = build_content(report)
    BUILD.mkdir(exist_ok=True)
    caps, said, owner = [], [], []
    for i, (_, lines) in enumerate(content):
        for cap, tts in lines:
            caps.append(cap); said.append(tts or cap); owner.append(i)
    (BUILD / "lines.json").write_text(json.dumps(said, ensure_ascii=False), encoding="utf-8")
    for old in BUILD.glob("*.wav"):
        old.unlink()
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "speak.ps1"),
                    "-In", str(BUILD / "lines.json"), "-OutDir", str(BUILD)], check=True)

    # 음성 길이로 시간표를 정한다.
    t, cues, pcm, rate = 0.6, [], bytearray(), 44100
    pad = lambda until: pcm.extend(b"\0\0" * max(0, round(until * rate) - len(pcm) // 2))
    ends = {}
    for k in range(len(said)):
        if k and owner[k] != owner[k - 1]:
            t += SCENE_GAP
        with wave.open(str(BUILD / f"{k:02d}.wav")) as w:
            assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (rate, 1, 2)
            data, dur = w.readframes(w.getnframes()), w.getnframes() / rate
        cues.append(round(t, 3)); pad(t); pcm.extend(data)
        t += dur; ends[owner[k]] = t; t += GAP
    total = t + 1.2
    pad(total)
    print(f"길이 {total:.1f}초, 문장 {len(said)}개")
    if total > LIMIT:
        raise SystemExit("3분을 넘는다. 내레이션을 줄여라.")
    with wave.open(str(BUILD / "voice.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(pcm))

    scenes, first = [], 0
    for i, (s, lines) in enumerate(content):
        body = re.sub(r"\{(\d)\}", lambda m: str(first + int(m[1])), s["body"])
        start = 0 if i == 0 else cues[first] - 0.5
        scenes.append(dict(start=start, src=s["src"], cls=s.get("cls", ""),
                           html=f'<div class="kick">{s["kick"]}</div><h1>{s["title"]}</h1>{body}'))
        first += len(lines)
    for i, s in enumerate(scenes):
        s["end"] = scenes[i + 1]["start"] if i + 1 < len(scenes) else total
    data = dict(scenes=scenes, cues=cues, caps=caps,
                foot="실제 실행 기록을 다시 보여주는 화면입니다(실시간 녹화 아님) · 로컬 모델 qwen3:8b · 가상 데이터")

    stamp = lambda x: f"{int(x // 3600):02d}:{int(x // 60 % 60):02d}:{int(x % 60):02d},{int(x * 1000 % 1000):03d}"
    nexts = cues[1:] + [total]
    (HERE / "prep_demo.srt").write_text("".join(
        f"{k + 1}\n{stamp(cues[k])} --> {stamp(nexts[k] - 0.05)}\n{caps[k]}\n\n" for k in range(len(caps))), encoding="utf-8")

    import imageio_ffmpeg
    from playwright.sync_api import sync_playwright
    out = HERE / "prep_demo.mp4"
    ff = subprocess.Popen([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg",
                           "-framerate", str(FPS), "-i", "-", "-i", str(BUILD / "voice.wav"), "-c:v", "libx264", "-crf", "20",
                           "-preset", "medium", "-vf", "scale=out_range=tv,format=yuv420p", "-color_range", "tv", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
                          stdin=subprocess.PIPE)
    with sync_playwright() as p:
        page = p.chromium.launch(channel="chrome").new_page(viewport=dict(width=1920, height=1080))
        page.goto((HERE / "stage.html").as_uri())
        bottoms = page.evaluate("d => setup(d)", data)
        page.evaluate("document.fonts.ready.then(() => 1)")
        for s, b in zip(scenes, bottoms):
            if b > 890:
                print("화면 넘침:", b, s["src"])
        shot, sig = None, None
        for f in range(round(total * FPS)):
            now = page.evaluate("t => seek(t)", f / FPS)
            if now != sig:
                shot, sig = page.screenshot(type="jpeg", quality=94), now
            ff.stdin.write(shot)
        for i, s in enumerate(scenes):  # 눈으로 확인할 장면별 정지 화면
            page.evaluate("t => seek(t)", s["end"] - 0.1)
            page.screenshot(path=str(BUILD / f"scene_{i + 1:02d}.png"))
    ff.stdin.close()
    if ff.wait():
        raise SystemExit("ffmpeg 실패")
    print(f"완료: {out} ({out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
