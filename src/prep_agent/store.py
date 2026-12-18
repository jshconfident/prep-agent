"""Mock workspace: calendar, inbox, docs, notes + action outbox + audit log.

All data comes from a data directory (default: data/sample). A scenario may
overlay extra emails / events and fix the current time, so every run is
reproducible without real accounts.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = ROOT / "data" / "sample"
KST_SUFFIX = "+09:00"


KST = timezone(timedelta(hours=9))


def parse_dt(value: str) -> datetime:
    """ISO8601; a time without offset (a model often drops '+09:00') is read as KST."""
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=KST)


def is_briefing_for(filename: str, target: str) -> bool:
    """'evt-02_briefing.md' and slugged names like 'evt-02_hanbit-vc_briefing.md'."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return name == f"{target}_briefing.md" or (name.startswith(f"{target}_") and name.endswith("_briefing.md"))


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


@dataclass
class Store:
    data_dir: Path
    now: datetime
    run_dir: Path
    calendar: list[dict[str, Any]] = field(default_factory=list)
    inbox: list[dict[str, Any]] = field(default_factory=list)
    sent: list[dict[str, Any]] = field(default_factory=list)
    # schedule triggers: the event ids under review (None = no scope limit, e.g. email triggers)
    scope: list[str] | None = None
    scope_kind: str | None = None  # "schedule" (events in a window) or "email" (the trigger mail)
    mail_rules: list[dict[str, str]] = field(default_factory=list)  # from the user's rejections, see runner.mail_rules_from
    active_prefs: str = ""  # preferences the user added to the profile (may allow sending ahead)
    # events outside the scope that validation itself suggested moving (to clear a clash)
    knock_on: set[str] = field(default_factory=set)
    # LangGraph runs the tool calls of one turn in parallel threads; they share these files
    _lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def in_scope(self, item_id: str) -> bool:
        return self.scope is None or item_id in self.scope or item_id in self.knock_on

    # ------------------------------------------------------------------ setup
    @classmethod
    def load(
        cls,
        run_dir: Path,
        now: str,
        data_dir: Path | None = None,
        overlay: dict[str, Any] | None = None,
    ) -> "Store":
        data_dir = Path(data_dir or DEFAULT_DATA_DIR)
        calendar = json.loads((data_dir / "calendar.json").read_text(encoding="utf-8"))
        inbox = json.loads((data_dir / "inbox.json").read_text(encoding="utf-8"))
        sent_p = data_dir / "sent.json"
        sent = json.loads(sent_p.read_text(encoding="utf-8")) if sent_p.exists() else []
        overlay = overlay or {}
        calendar += copy.deepcopy(overlay.get("extra_events", []))
        inbox += copy.deepcopy(overlay.get("extra_emails", []))
        sent += copy.deepcopy(overlay.get("extra_sent", []))
        remove = set(overlay.get("remove_events", []))
        calendar = [e for e in calendar if e["id"] not in remove]
        for e in calendar:  # e.g. an event that was already moved
            e.update(overlay.get("patch_events", {}).get(e["id"], {}))
        run_dir.mkdir(parents=True, exist_ok=True)
        store = cls(data_dir=data_dir, now=parse_dt(now), run_dir=run_dir, calendar=calendar, inbox=inbox, sent=sent)
        # mail dated after "now" has not happened yet
        store.inbox = [m for m in store.inbox if parse_dt(m["date"]) <= store.now]
        store.sent = [m for m in store.sent if parse_dt(m["date"]) <= store.now]
        return store

    # ----------------------------------------------------------------- audit
    def audit(self, kind: str, **payload: Any) -> None:
        line = {"ts": datetime.now().isoformat(timespec="seconds"), "kind": kind, **payload}
        with self._lock, (self.run_dir / "audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    def read_audit(self) -> list[dict[str, Any]]:
        p = self.run_dir / "audit.jsonl"
        with self._lock:
            text = p.read_text(encoding="utf-8") if p.exists() else ""
        return [json.loads(line) for line in text.split("\n") if line.strip()]

    # -------------------------------------------------------------- calendar
    def events_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        out = [e for e in self.calendar if _overlaps(parse_dt(e["start"]), parse_dt(e["end"]), start, end)]
        return sorted(out, key=lambda e: e["start"])

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        return next((e for e in self.calendar if e["id"] == event_id), None)

    def conflicts(self, start: datetime, end: datetime, ignore: set[str] | None = None) -> list[dict[str, Any]]:
        ignore = ignore or set()
        return [e for e in self.events_between(start, end) if e["id"] not in ignore]

    def free_slots(self, day: datetime, minutes: int, work_start: int = 9, work_end: int = 19) -> list[tuple[datetime, datetime]]:
        day0 = day.replace(hour=work_start, minute=0, second=0, microsecond=0)
        day1 = day.replace(hour=work_end, minute=0, second=0, microsecond=0)
        cursor = max(day0, self.now) if day0.date() == self.now.date() else day0
        # round cursor up to next 30-min boundary
        if cursor.minute % 30 or cursor.second:
            cursor = cursor.replace(minute=(cursor.minute // 30) * 30, second=0, microsecond=0) + timedelta(minutes=30)
        slots = []
        step = timedelta(minutes=30)
        length = timedelta(minutes=minutes)
        while cursor + length <= day1:
            if not self.conflicts(cursor, cursor + length):
                slots.append((cursor, cursor + length))
            cursor += step
        return slots

    # ----------------------------------------------------------------- inbox
    @property
    def own_email(self) -> str | None:
        return next((m["from"]["email"] for m in self.sent if "@" in m["from"]["email"]), None)

    def label(self, item_id: str) -> str:
        """'evt-02(한빛벤처스 시리즈A 후속 미팅)' — ids alone are easy for a small model to mix up."""
        ev = self.get_event(item_id)
        if ev:
            return f"{item_id}({ev['title']})"
        m = self.get_email(item_id)
        return f"{item_id}({m['subject']})" if m else item_id

    def get_email(self, email_id: str) -> dict[str, Any] | None:
        return next((m for m in self.inbox + self.sent if m["id"] == email_id), None)

    def search_emails(self, query: str, limit: int = 8, folder: str = "inbox") -> list[dict[str, Any]]:
        terms = [t.lower() for t in query.split() if t.strip()]
        scored = []
        for m in (self.sent if folder == "sent" else self.inbox):
            hay = " ".join(
                [m["subject"], m["body"], m["from"]["name"], m["from"]["email"], " ".join(m.get("to", [])), " ".join(m.get("cc", []))]
            ).lower()
            score = sum(1 for t in terms if t in hay)
            if score:
                scored.append((score, m["date"], m))
        scored.sort(key=lambda x: (-x[0], -parse_dt(x[1]).timestamp()))
        return [m for _, _, m in scored[:limit]]

    # ------------------------------------------------------------ documents
    def _doc_paths(self) -> list[Path]:
        return sorted((self.data_dir / "docs").glob("*.md")) + sorted((self.data_dir / "notes").glob("*.md"))

    def search_docs(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        terms = [t.lower() for t in query.split() if t.strip()]
        out = []
        for p in self._doc_paths():
            text = p.read_text(encoding="utf-8")
            score = sum(1 for t in terms if t in text.lower() or t in p.name.lower())
            if score:
                first = next((l.lstrip("# ").strip() for l in text.splitlines() if l.startswith("#")), p.stem)
                out.append({"path": str(p.relative_to(self.data_dir)).replace("\\", "/"), "title": first, "score": score})
        out.sort(key=lambda d: -d["score"])
        return out[:limit]

    def read_doc(self, rel_path: str) -> str | None:
        rel_path = rel_path.lstrip("/")
        p = (self.data_dir / rel_path).resolve()
        if self.data_dir.resolve() not in p.parents or not p.exists():
            return None
        return p.read_text(encoding="utf-8")

    def notes_for_series(self, series: str) -> list[dict[str, Any]]:
        out = []
        for p in sorted((self.data_dir / "notes").glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if f"series: {series}" in text:
                out.append({"path": f"notes/{p.name}", "content": text})
        return out

    # --------------------------------------------------------------- outbox
    def _append_json(self, name: str, item: dict[str, Any]) -> None:
        p = self.run_dir / name
        items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        items.append(item)
        p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def send_email(self, to: list[str], subject: str, body: str, cc: list[str] | None = None, in_reply_to: str | None = None) -> dict[str, Any]:
        item = {"to": to, "cc": cc or [], "subject": subject, "body": body, "in_reply_to": in_reply_to, "sent_at": self.now.isoformat()}
        self._append_json("outbox.json", item)
        self.sent.append({"id": f"sent-new-{len(self.sent) + 1}", "from": {"name": "me", "email": "me"}, "to": to, "cc": cc or [],
                          "date": self.now.isoformat(), "subject": subject, "body": body, "in_reply_to": in_reply_to, "attachments": []})
        return item

    def update_event(self, event_id: str, start: str | None, end: str | None, note: str | None) -> dict[str, Any]:
        ev = self.get_event(event_id)
        if ev is None:
            raise KeyError(event_id)
        before = {"start": ev["start"], "end": ev["end"]}
        if start:
            ev["start"] = start
        if end:
            ev["end"] = end
        item = {"op": "update", "event_id": event_id, "before": before, "after": {"start": ev["start"], "end": ev["end"]}, "note": note}
        self._append_json("calendar_changes.json", item)
        return item

    def create_event(self, title: str, start: str, end: str, attendees: list[str], note: str | None) -> dict[str, Any]:
        new_id = f"evt-new-{len([e for e in self.calendar if e['id'].startswith('evt-new')]) + 1}"
        ev = {
            "id": new_id, "title": title, "start": start, "end": end, "organizer": "me",
            "attendees": [{"name": a, "email": a, "org": ""} for a in attendees],
            "location": "", "description": note or "", "recurring": None, "series": "new",
        }
        self.calendar.append(ev)
        item = {"op": "create", "event": ev}
        self._append_json("calendar_changes.json", item)
        return item


GENERIC_WORDS = {"미팅", "회의", "리뷰", "후속", "분기", "비즈니스", "인터뷰", "개발자", "제품팀", "데일리", "점심", "the", "and"}


def event_keywords(ev: dict[str, Any], own_email: str | None) -> set[str]:
    """Words that should show up in anything about this event: title words, other attendees' names and orgs."""
    words = {w for w in re.split(r"[\s\-()/·,]+", ev.get("title", "")) if len(w) >= 2 and w.lower() not in GENERIC_WORDS}
    for a in ev.get("attendees", []):
        if own_email and a.get("email", "").lower() == own_email.lower():
            continue
        for v in (a.get("name"), a.get("org")):
            if v and len(v) >= 2 and v not in ("루프랩",):
                words.add(v)
    return words


def mail_matches_event(mail: dict[str, Any], ev: dict[str, Any], own_email: str | None) -> bool:
    """Is this mail plausibly about this event? (shared participant, shared outside company, or names the event)"""
    own = (own_email or "").lower()
    own_domain = own.split("@")[-1] if own else ""
    people = {mail["from"]["email"].lower(), *(a.lower() for a in mail.get("to", []) + mail.get("cc", []))} - {own}
    attendees = {a["email"].lower() for a in ev.get("attendees", []) if a.get("email")} - {own}
    if people & attendees:
        return True
    outside = lambda xs: {x.split("@")[-1] for x in xs if x.split("@")[-1] != own_domain}  # noqa: E731
    if outside(people) & outside(attendees):
        return True
    text = mail.get("subject", "") + " " + mail.get("body", "")
    return any(w in text for w in event_keywords(ev, own_email))


def prepare_workspace(workspace: Path, data_dir: Path | None = None, fresh: bool = False) -> Path:
    """Agent-visible filesystem root: /memory/AGENTS.md (profile) and /outputs/."""
    data_dir = Path(data_dir or DEFAULT_DATA_DIR)
    if fresh and workspace.exists():
        shutil.rmtree(workspace)
    (workspace / "memory").mkdir(parents=True, exist_ok=True)
    (workspace / "outputs").mkdir(parents=True, exist_ok=True)
    profile = workspace / "memory" / "AGENTS.md"
    if not profile.exists():
        shutil.copy(data_dir / "profile" / "AGENTS.md", profile)
    return workspace
