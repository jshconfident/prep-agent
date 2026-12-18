"""Grounding: a briefing (or a mail) may only say what the agent actually read.

A small local model happily writes a briefing before reading anything, with invented
file names and figures. Asking it not to in the prompt does not work, so the check sits
where the file is saved: an ungrounded briefing is refused, and the refusal names the
real mails, notes and documents to read first.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import timedelta
from typing import Any

from .store import Store, event_keywords, parse_dt

MAIL_CITE_RE = re.compile(r"\b(?:mail|sent|evt)-\d+\b")
DOC_CITE_RE = re.compile(r"[\w./\-]+\.md\b")
# figures worth checking: a number with a unit that carries a claim (dates and clock times are not)
FIGURE_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(%|％|억|만|천|원|달러|개월|배|명|건|개)")
NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
CHANGE_RE = re.compile(r"옮기|옮길|옮겨|변경|미루|미룰|연기|앞당|당겨|(?:시간|일정)\s*조정")
MAX_WRITE_BOUNCES = 5
MAX_STYLE_BOUNCES = 2  # wording only (nothing false on the page): two tries, then keep it and log what is weak
MIN_DOC_SCORE = 15  # rare words shared with the event's mails and notes (sample data: unrelated <= 10.5, related >= 19)


def clearly_about(mail: dict[str, Any], ev: dict[str, Any], store: Store) -> bool:
    """Stricter than mail_matches_event (colleagues share every internal meeting): the mail comes
    from the event's outside company, or names the meeting."""
    own = store.own_email or ""
    own_dom = own.split("@")[-1].lower()
    sender_dom = mail["from"]["email"].split("@")[-1].lower()
    ext = {a["email"].split("@")[-1].lower() for a in ev.get("attendees", []) if a.get("email")} - {own_dom}
    colleagues = {a.get("name") for a in ev.get("attendees", []) if a.get("email", "").lower().endswith("@" + own_dom)}
    words = event_keywords(ev, own) - colleagues
    text = mail.get("subject", "") + " " + mail.get("body", "")
    # one passing word in a long body is not enough (a VC mail mentioning '채용 계획' is not about an interview)
    return (sender_dom in ext or any(w in mail.get("subject", "") for w in words)
            or sum(1 for w in words if w in text) >= 2)


def recent_mails_about(ev: dict[str, Any], store: Store, hours: int = 24 * 7) -> list[dict[str, Any]]:
    return [m for m in store.inbox if timedelta(0) <= store.now - parse_dt(m["date"]) <= timedelta(hours=hours)
            and clearly_about(m, ev, store)]


def move_requested(ev: dict[str, Any], store: Store) -> bool:
    mails = recent_mails_about(ev, store)
    if store.scope_kind == "email":  # a new mail is handled on its own: only what it asks for
        mails = [m for m in mails if m["id"] in (store.scope or [])]
    return any(CHANGE_RE.search(m["subject"] + " " + m["body"]) for m in mails)


def _terms(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z]{3,}|[가-힣]{2,}", text)}


def related_sources(ev: dict[str, Any], store: Store) -> dict[str, list[str]]:
    """What exists about this event: mails about it, past notes of its series, documents that
    are attached to those mails or share their (rare) vocabulary."""
    mails = recent_mails_about(ev, store)
    notes = store.notes_for_series(ev.get("series", "")) if ev.get("series") not in (None, "personal") else []
    need = " ".join([ev.get("title", ""), ev.get("description", "")]
                    + [m["subject"] + " " + m["body"] for m in mails] + [n["content"] for n in notes])
    attached = [a for m in mails for a in m.get("attachments", []) if store.read_doc(str(a)) is not None]
    docs = {f"docs/{p.name}": _terms(p.read_text(encoding="utf-8")) for p in store._doc_paths() if p.parent.name == "docs"}
    df: dict[str, int] = {}
    for words in docs.values():
        for w in words:
            df[w] = df.get(w, 0) + 1
    score = {d: sum(math.log((len(docs) + 1) / df[w]) for w in words if w in need.lower()) for d, words in docs.items()}
    best = max(score.values(), default=0)
    ranked = [d for d, s in sorted(score.items(), key=lambda x: -x[1]) if s >= MIN_DOC_SCORE and s >= best * 0.6]
    return {"mails": [m["id"] for m in mails], "notes": [n["path"] for n in notes],
            "docs": list(dict.fromkeys([str(a).lstrip("/") for a in attached] + ranked))[:3]}


def read_sources(store: Store) -> set[str]:
    """ids/paths whose full text was returned to the agent in this run."""
    out: set[str] = set()
    for a in store.read_audit():
        if a["kind"] != "tool":
            continue
        args = a["args"]
        if a["name"] == "read_email":
            out.add(str(args["email_id"]))
        elif a["name"] == "read_doc":
            out.add(str(args["path"]).lstrip("/"))
        elif a["name"] == "get_past_meeting_notes":
            out |= {n["path"] for n in store.notes_for_series(args["series"])}
        elif a["name"] == "search_sent_emails":
            out |= {m["id"] for m in store.search_emails(args["query"], folder="sent")}
    return out


def _source_text(src: str, store: Store) -> str:
    m = store.get_email(src)
    return (m["subject"] + " " + m["body"]) if m else (store.read_doc(src) or "")


def citations(text: str) -> set[str]:
    return set(MAIL_CITE_RE.findall(text)) | {c.lstrip("/") for c in DOC_CITE_RE.findall(text) if "_briefing" not in c}


def fake_citations(text: str, store: Store) -> list[str]:
    return sorted(c for c in citations(text)
                  if store.get_email(c) is None and store.get_event(c) is None and store.read_doc(c) is None)


def ungrounded_figures(text: str, store: Store) -> list[str]:
    """Figures in the text that appear in nothing the agent read (nor in the calendar/profile facts)."""
    known = " ".join(_source_text(s, store) for s in read_sources(store))
    known += " ".join(e.get("title", "") + " " + e.get("description", "") for e in store.calendar)
    numbers = {n.replace(",", "") for n in NUMBER_RE.findall(known)}
    # "15분" does not back "15%", nor a date "12/14" "12억"; other units may sit in a table header
    pairs = {(n.replace(",", ""), u.replace("％", "%")) for n, u in FIGURE_RE.findall(known)}
    body = DOC_CITE_RE.sub(" ", MAIL_CITE_RE.sub(" ", text))
    # bare numbers too ('SMB(10,000 미만)' for a segment of under 100); years, days and clock times are no claim
    bare = [n for n in NUMBER_RE.findall(FIGURE_RE.sub(" ", body)) if float(n.rstrip(",").replace(",", "")) >= 100
            and not re.fullmatch(r"20\d\d", n) and n.rstrip(",").replace(",", "") not in numbers]
    return list(dict.fromkeys([f"{n}{u}" for n, u in FIGURE_RE.findall(body)
                              if ((n.replace(",", ""), u.replace("％", "%")) not in pairs if u in "%％억명"
                                  else n.replace(",", "") not in numbers)
                              and not (len(n) == 1 and u == "개")] + bare))


# wording of the briefing format that a small model pastes instead of filling in
TEMPLATE_LINES = ("지난 회의에서 약속했는데 아직 안 한 것, 늦어진 것", "상대가 기대하는 수치와 실제 수치의 차이, 자료끼리 맞지 않는 숫자",
                  "구체적 수치 (출처 경로)", "이라고 쓴다")
REPORT_HEADINGS = ("오늘의 판단", "준비한 결과물", "승인 결과", "마지막 요약")


def tidy(text: str) -> str:
    """Mechanical clean-up that needs no judgement: pasted format wording, the run report appended to
    the page, 'mail-101' written as '메일-101', and the one word this model keeps breaking."""
    out = []
    for line in text.splitlines():
        if line.startswith("#") and any(h in line for h in REPORT_HEADINGS):
            break
        if any(t in line for t in TEMPLATE_LINES) or re.fullmatch(r"\s*(?:[-*]|\d+\.)?\s*\.\.\.\s*(?:\(출처\))?\s*", line):
            continue
        line = re.sub(r"메일-(\d+)", r"mail-\1", line.replace("미eting", "미팅"))
        out.append(re.sub(r"\b(mail-\d+), \1\b", r"\1", line))
    return "\n".join(out).rstrip() + "\n"


def section_lines(text: str, word: str) -> list[str] | None:
    """Content lines under the '##' heading containing `word`; None when there is no such heading."""
    found, on = None, False
    for line in text.splitlines():
        if line.startswith("#"):
            on = line.startswith("##") and word in line
            found = [] if on and found is None else found
        elif on and line.strip():
            found.append(line.strip())
    return found


def open_items(notes: list[str], store: Store) -> list[str]:
    """Promises still unticked in the notes of past meetings."""
    return [f"{m.strip()} ({n})" for n in notes for m in re.findall(r"^\s*- \[ \]\s*(.+)$", store.read_doc(n) or "", re.M)]


def short_recommendations(text: str) -> list[tuple[str, str]]:
    """(what is to be decided, recommendation) where the recommendation is a single word such as '공유'."""
    out = []
    for ln in section_lines(text, "결정") or []:
        if "추천:" in ln:
            item, rec = ln.split("추천:", 1)
            rec = re.sub(r"\([^)]*\)", "", rec).strip()
            if len(rec.replace(" ", "")) < 5:
                out.append((re.sub(r"^[-*\s]*(?:결정할 것\s*:)?|[→>\-\s]+$", "", item).strip(), rec))
    return out


def facts_for(item: str, sources: list[str], store: Store) -> str:
    """The passage of the sources that answers `item`, quoted with its path ('' when nothing fits)."""
    words = {w for w in _terms(item)}
    best, quote = 1, ""
    for src in sources:
        for part in re.split(r"\n(?=#|\s*\n)", _source_text(src, store)):
            hits = sum(1 for w in words if w in part.lower() or (len(w) >= 3 and w[:-1] in part.lower()))
            lines = [ln.strip(" -#") for ln in part.splitlines() if ln.strip(" -#|")]
            if hits > best and len(lines) > 1 and NUMBER_RE.search(" ".join(lines[1:])):
                best, quote = hits, f"{' / '.join(lines)[:180]} ({src})"
    return quote


def has_real_sections(text: str) -> bool:
    """The two sections that make it more than a summary hold sourced content, not just headings."""
    risks = [ln for ln in section_lines(text, "리스크") or [] if not any(t in ln for t in TEMPLATE_LINES)]
    decisions = section_lines(text, "결정") or []
    return (any(citations(ln) or "리스크 없음" in ln for ln in risks)
            and any("추천" in ln and citations(ln) for ln in decisions) and not short_recommendations(text))


SHORT_REC = "추천이 한 마디뿐이다"
REPEATED = "여러 절에 같은 문장이 되풀이된다"


def _thin_sections(text: str, rel: dict[str, list[str]], store: Store) -> list[str]:
    out = []
    risks = section_lines(text, "리스크")
    todo = open_items(rel["notes"], store)
    if risks is not None and (not risks or (todo and any("리스크 없음" in r for r in risks))):
        out.append("'⚠ 리스크·모순' 절에 실제 내용이 없다. "
                   + (f"회의록에 아직 끝나지 않은 약속이 있다: {'; '.join(todo[:4])}. 이것을 쓰고, " if todo else "")
                   + "상대가 요청하거나 기대하는 것과 실제 자료가 어긋나는 점을 숫자와 출처로 써라. 정말 없으면 '확인된 리스크 없음'이라고만 써라.")
    elif risks and not any(citations(r) or "리스크 없음" in r for r in risks):
        out.append("'⚠ 리스크·모순' 절에 출처가 하나도 없다. 줄마다 어느 자료에서 확인했는지 괄호로 붙여라.")
    short = short_recommendations(text)
    if short:
        facts = [(item, facts_for(item, rel["docs"], store) or facts_for(item, rel["notes"], store)) for item, _ in short]
        out.append(f"{SHORT_REC}(예: '추천: {short[0][1]}'). 상대에게 할 답을 자료의 사실로 한 문장 써라. "
                   + " ".join(f"'{item}' 에 쓸 사실: {fact}." for item, fact in facts if fact))
    figures = section_lines(text, "숫자")
    if figures is not None and any(NUMBER_RE.search(_source_text(d, store)) for d in rel["docs"]) \
            and not any(NUMBER_RE.search(re.sub(r"\d+차", "", DOC_CITE_RE.sub("", MAIL_CITE_RE.sub("", ln)))) for ln in figures):
        out.append(f"'숫자·자료' 절에 숫자가 없다. {rel['docs'][0]} 에 적힌 수치를 그대로 옮겨라.")
    return out


def _support(line: str, src: str, store: Store) -> tuple[bool, int, int]:
    """(every figure of the line is in src, how many of its words are in src, how many words it has)"""
    body = DOC_CITE_RE.sub(" ", MAIL_CITE_RE.sub(" ", line))
    text = _source_text(src, store)
    numbers = {n.replace(",", "") for n in NUMBER_RE.findall(text)}
    low = text.lower()
    words = _terms(body) - {"출처", "근거", "메일", "문서", "결정할", "추천"}
    hits = sum(1 for w in words if w in low or (len(w) >= 3 and w[:-1] in low))  # w[:-1]: trailing particle
    return all(n.replace(",", "") in numbers for n, _ in FIGURE_RE.findall(body)), hits, len(words)


def correct_citations(text: str, wanted: list[str], store: Store) -> tuple[str, list[str]]:
    """A small model copies the right fact but names the wrong source. Where a fact came from is
    checkable, so fix the label here instead of bouncing the whole page. Facts are never changed,
    and an invented source is left alone so that it is still refused."""
    read = read_sources(store)
    srcs = [w for w in wanted if w in read]
    for cut in fake_citations(text, store):  # a source cut short while writing: 'mail-10', '18.md'
        whole = [w for w in srcs or read if (w.startswith(cut) and len(cut) >= 7) or (cut.endswith(".md") and w.endswith(cut))]
        if len(whole) == 1:
            text = re.sub(rf"(?<![\w./\-]){re.escape(cut)}(?![\w])", whole[0], text)
    out, fixed, section = [], [], ""
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            section = line
            out.append(line)
            continue
        cited = citations(line)
        if not cited or not cited <= set(srcs):
            out.append(line)
            continue
        sup = {x: _support(line, x, store) for x in srcs}
        new = line
        if len(cited) == 1:
            old = next(iter(cited))
            others = [x for x in srcs if x != old and sup[x][0] and sup[x][1] >= sup[old][1]]
            if not sup[old][0]:  # its figures are not in the cited source
                better = others
            else:  # no figure to go by: only when another source clearly fits better
                better = [x for x in others if sup[x][1] >= max(3, sup[old][1] + 2)]
            better.sort(key=lambda x: -sup[x][1])
            if better and (len(better) == 1 or sup[better[0]][1] > sup[better[1]][1]):
                new = re.sub(r"메일\s*:\s*(?=/?(?:docs|notes)/)", "출처: ", line.replace(old, better[0]))
        if "요청" in section:  # what the other side asked for comes from their mail
            have = citations(new)
            asked = [x for x in srcs if x not in have and store.get_email(x) and sup[x][0] and sup[x][1] >= max(3, sup[x][2] / 2)]
            if asked:
                first = next(c for c in sorted(have, key=new.find))
                new = new.replace(first, f"{asked[0]}, {first}", 1)
        if new != line:
            fixed.append(new.strip())
        out.append(new)
    return "\n".join(out), fixed


def misattributed_lines(text: str, store: Store) -> list[str]:
    """Lines that share not one word with the source they cite, e.g. the investor's request put down to the
    customer's mail. (In 174 cited lines of real runs, 6 had no word in common and all 6 were wrong.)"""
    out = []
    for line in text.splitlines():
        cited = [c for c in citations(line) if _source_text(c, store)]
        if line.startswith("#") or not cited:
            continue
        sup = [_support(line, c, store) for c in cited]
        if sup[0][2] >= 5 and not any(hits for _, hits, _ in sup):
            out.append(line.strip())
    return out


def reversed_series(text: str, store: Store) -> str | None:
    """'9,640 → 8,950 → 8,200' for a table that runs 8,200, 8,950, 9,640: every figure is real, but
    growth reads as decline."""
    srcs = [_source_text(s, store) for s in read_sources(store)]
    for chain in re.findall(r"[^\n→]*(?:→[^\n→]*){2,}", text):
        nums = [m[-1] if i == 0 else m[0] for i, m in enumerate(NUMBER_RE.findall(p) for p in chain.split("→")) if m]
        if len(nums) < 3 or len(set(nums)) < len(nums):
            continue
        for src in srcs:
            at = [m.start() if (m := re.search(rf"(?<![\d,.]){re.escape(n)}(?![\d,])", src)) else -1 for n in nums]
            if -1 not in at and at == sorted(at, reverse=True):
                return " → ".join(nums)
    return None


def how_to_read(sources: list[str], store: Store) -> str:
    return ", ".join(f'read_email(email_id="{s}")' if store.get_email(s) else f'read_doc(path="{s}")' for s in sources)


def repetitive(text: str) -> bool:
    """True when the same point is pasted into 3+ sections (filler instead of analysis)."""
    seen: dict[str, set[str]] = {}
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            section = s
            continue
        core = re.sub(r"\((?:출처|근거)[^)]*\)", "", s)
        core = re.sub(r"^(?:[-*]|\d+[.)])\s*(?:\[[ x]\]\s*)?(?:결정할 것\s*:\s*)?", "", core).strip()
        core = re.split(r"\s*(?:→|->|이 아직|가 아직|을 아직|를 아직)", core)[0].strip()[:14]
        if len(core) >= 6 and section:
            seen.setdefault(core, set()).add(section)
    return sum(1 for secs in seen.values() if len(secs) >= 3) >= 2


def briefing_problems(target: str, text: str, store: Store) -> list[str]:
    ev = store.get_event(target)
    if ev:
        rel = related_sources(ev, store)
    else:
        rel = {"mails": [target] if store.get_email(target) else [], "notes": [], "docs": []}
    wanted = rel["mails"] + rel["notes"] + rel["docs"]
    read = read_sources(store)
    unread = [s for s in wanted if s not in read]
    if unread:  # nothing else is worth saying before the facts are read
        return [f"{store.label(target)} 에 관한 자료를 아직 읽지 않았다. 먼저 {how_to_read(unread, store)} 를 호출하고, "
                "읽은 내용의 사실과 숫자로 브리핑을 써라."]
    out = []
    fake = fake_citations(text, store)
    if fake:
        out.append(f"존재하지 않는 출처: {', '.join(fake)}. 쓸 수 있는 출처는 {', '.join(wanted) or target} 이다.")
    cited = citations(text)
    not_read = sorted(c for c in cited if c not in fake and c not in read and store.get_event(c) is None)
    if not_read:
        out.append(f"읽지 않은 출처를 인용했다: {', '.join(not_read)}. 이 회의의 출처는 {', '.join(wanted) or target} 이다.")
    figures = ungrounded_figures(text, store)
    if figures:
        out.append(f"읽은 자료 어디에도 없는 숫자: {', '.join(figures)}. 자료에 적힌 숫자를 그대로 옮기고, 없으면 지워라.")
    wrong = misattributed_lines(text, store)
    if wrong:
        out.append(f"인용한 자료에 없는 내용이다: {' / '.join(w[:70] for w in wrong[:3])}. 다른 회의의 내용이면 지우고, 맞는 내용이면 실제 자료로 출처를 고쳐라.")
    backwards = reversed_series(text, store)
    if backwards:
        out.append(f"'{backwards}' 는 시간 순서가 거꾸로다. 자료처럼 오래된 것부터 적어라.")
    if not cited & set(wanted or [target]):
        out.append(f"출처가 없다. 각 줄 끝에 출처를 괄호로 붙여라({', '.join(wanted) or target}).")
    if ev:
        words = event_keywords(ev, store.own_email)
        if words and not any(w in text for w in words):
            out.append("이 회의의 제목·참석자·회사를 언급하지 않는다(다른 회의 내용일 수 있다).")
        if not ("리스크" in text and "결정" in text):
            out.append("'## ⚠ 리스크·모순' 절과 '## 이번 회의에서 내릴 결정 → 추천 대응' 절이 있어야 한다.")
        missing = [d for d in rel["docs"][:1] + rel["mails"] if d not in cited]
        if missing:
            out.append(f"읽은 자료 {', '.join(missing)} 가 출처로 한 번도 적혀 있지 않다. 그 자료에서 가져온 줄의 출처를 "
                       "그 자료로 고치고, 그런 줄이 없으면 그 자료의 사실을 한 줄 추가하라.")
        if rel["docs"] and not FIGURE_RE.search(DOC_CITE_RE.sub(" ", text)):
            out.append(f"구체적인 숫자가 하나도 없다. {rel['docs'][0]} 의 수치를 '## 숫자·자료' 절에 적어라.")
    if ev:
        out += _thin_sections(text, rel, store)
    if repetitive(text):
        out.append(REPEATED + ". 절마다 다른 내용을 써라: 리스크는 어긋나는 점, 결정은 선택지와 추천, 숫자는 실제 수치.")
    return out


def keep_grounded_lines(text: str, store: Store) -> tuple[str, int]:
    """Last resort after MAX_WRITE_BOUNCES: drop the lines that cannot be backed, and say so in the file."""
    kept, dropped = [], 0
    read = read_sources(store)
    for line in text.splitlines():
        bad = (fake_citations(line, store) or ungrounded_figures(line, store)
               or misattributed_lines(line, store)
               or any(c not in read and store.get_event(c) is None for c in citations(line)))
        if bad and not line.lstrip().startswith("#"):
            dropped += 1
        else:
            kept.append(line)
    return "\n".join(kept), dropped


def guard_briefing(target: str, text: str, store: Store) -> tuple[str | None, str]:
    """(refusal, text to save). Called by the file backend whenever the agent writes a briefing."""
    ev = store.get_event(target)
    trig = store.get_email(store.scope[0]) if store.scope_kind == "email" and store.scope else None
    allowed = store.in_scope(target) or bool(ev and trig and clearly_about(trig, ev, store))
    if not allowed or (ev is None and store.get_email(target) is None):
        return f"{store.label(target)} 는 없는 대상이거나 이번 검토 대상이 아니다. 이 브리핑은 만들지 말고 여기서 마쳐라.", text
    rel = related_sources(ev, store) if ev else {"mails": [target], "notes": [], "docs": []}
    text, fixed = correct_citations(tidy(text), rel["mails"] + rel["notes"] + rel["docs"], store)
    problems = briefing_problems(target, text, store)
    if not problems:
        store.audit("briefing_saved", target_id=target, sources=sorted(citations(text)), fixed_citations=fixed)
        return None, text
    if any(a["kind"] == "briefing_saved" and a["target_id"] == target and not a.get("problems") for a in store.read_audit()):
        return "브리핑 저장 안 됨. 검증을 통과한 브리핑이 이미 저장돼 있다. 다시 쓰지 말고 다음 할 일로 넘어가라.", text
    before = [a for a in store.read_audit() if a["kind"] == "briefing_rejected" and a["target_id"] == target]
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    stuck = len(before) >= 3 and before[-1].get("digest") == digest  # no progress even in a fresh conversation
    style_only = all(p.startswith((SHORT_REC, REPEATED)) for p in problems)
    style_tries = sum(1 for a in before if any(p.startswith((SHORT_REC, REPEATED)) for p in a["problems"]))
    if style_only and style_tries >= MAX_STYLE_BOUNCES:
        stuck = True
    if len(before) < MAX_WRITE_BOUNCES and not stuck:
        store.audit("briefing_rejected", target_id=target, problems=problems, digest=digest)
        if before and before[-1].get("digest") == digest:  # stuck: a later self-check round retries in a fresh conversation
            return "브리핑 저장 안 됨. 방금과 똑같은 내용이다. 이 브리핑은 지금 멈추고 다음 할 일로 넘어가라(나중에 다시 쓴다).", text
        return "브리핑 저장 안 됨. " + " / ".join(problems) + " 고쳐서 write_file 을 다시 호출하라.", text
    clean, dropped = keep_grounded_lines(text, store)
    facts = [ln for ln in clean.splitlines() if citations(ln) and not ln.startswith("#")]
    if len(facts) < 3:
        store.audit("briefing_giveup", target_id=target, problems=problems)
        return "브리핑 저장 안 됨(중단). 근거를 확인할 수 없다. 이 브리핑은 그만두고 다음 일로 넘어가라.", text
    if dropped:
        clean += f"\n\n> 자동 검증: 읽은 자료로 확인되지 않은 {dropped}줄을 뺐습니다.\n"
    store.audit("briefing_saved", target_id=target, sources=sorted(citations(clean)), dropped_lines=dropped,
                problems=problems, fixed_citations=fixed)
    return None, clean
