"""Audience-weighted reach review for screening sessions, with versioned reports."""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import audiences, decisions, index, releases

ROSTER_KINDS = ("booking", "attendance")
KIND_LABEL = {"booking": "今晚订座", "attendance": "上周入座"}
RELATION_LABEL = {"underestimated": "低估", "overestimated": "高估", "matched": "一致"}
POLICY = "booking-first"
POLICY_NOTE = "订座反映今晚换座后的观众构成，系统以订座为准；上周入座仅作对照。"


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reach_sessions (
        shelf TEXT NOT NULL REFERENCES live_shelf(id),
        session TEXT NOT NULL,
        venue TEXT NOT NULL,
        stage TEXT NOT NULL,
        channel TEXT NOT NULL,
        selected TEXT NOT NULL,
        rosters TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        PRIMARY KEY(shelf, session)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS reach_reviews (
        shelf TEXT NOT NULL,
        session TEXT NOT NULL,
        version INTEGER NOT NULL,
        generation INTEGER NOT NULL,
        clock INTEGER NOT NULL,
        edition TEXT,
        report TEXT NOT NULL,
        PRIMARY KEY(shelf, session, version),
        FOREIGN KEY(shelf, session) REFERENCES reach_sessions(shelf, session)
    )""")


def _entry(raw):
    releases.fields(raw, ("screen", "control", "firmware", "locale"), ("languages", "actor", "viewers"))
    locale = releases.key(raw["locale"]).lower()
    alternatives = decisions.keys(raw.get("languages", []), lambda item: releases.key(item).lower(), 0, 4)
    if locale in alternatives:
        raise ValueError("The main locale cannot be one of its alternatives")
    entry = {"screen": releases.key(raw["screen"]),
             "control": decisions.choice(raw["control"], decisions.CONTROLS),
             "firmware": releases.integer(raw["firmware"], 0, 199),
             "locale": locale, "languages": alternatives,
             "viewers": releases.integer(raw.get("viewers", 1), 1, 999)}
    if raw.get("actor") is not None:
        entry["actor"] = releases.key(raw["actor"])
    return entry


def _roster(raw):
    releases.fields(raw, ("source", "kind", "entries"))
    entries = raw["entries"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 1024:
        raise ValueError("Provide between one and 1024 roster entries")
    normalized = [_entry(item) for item in entries]
    seen = set()
    for entry in normalized:
        seat = (entry["screen"], entry["locale"], entry.get("actor", ""))
        if seat in seen:
            raise ValueError("Each screen and language counts once per viewer")
        seen.add(seat)
    return {"source": releases.key(raw["source"]),
            "kind": decisions.choice(raw["kind"], ROSTER_KINDS), "entries": normalized}


def _rosters(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(ROSTER_KINDS):
        raise ValueError("Provide one or two roster sources")
    rosters = [_roster(item) for item in raw]
    if len({item["kind"] for item in rosters}) != len(rosters):
        raise ValueError("Provide at most one roster per kind")
    if len({item["source"] for item in rosters}) != len(rosters):
        raise ValueError("Roster sources need distinct names")
    return rosters


def _select(rosters):
    # Tonight's booking reflects the latest seat changes, so it leads; last
    # week's attendance stays as the annotated comparison batch.
    return next((item for item in rosters if item["kind"] == "booking"), rosters[0])


def _note(selected_kind, roster, viewers, relation):
    note = (f"系统以{KIND_LABEL[selected_kind]}场次构成为准；该来源（{KIND_LABEL[roster['kind']]}）"
            f"观众{viewers}人，另一批观众记为{RELATION_LABEL[relation]}")
    if roster["kind"] == "attendance" and relation == "underestimated":
        note += "（上周入座漏掉今晚包场观众）"
    if roster["kind"] == "booking" and relation == "overestimated":
        note += "（订座换座放大包场观众）"
    return note


def _roster_note(rosters, selected_source):
    selected = next(item for item in rosters if item["source"] == selected_source)
    selected_viewers = sum(entry["viewers"] for entry in selected["entries"])
    alternates = []
    for roster in rosters:
        if roster["source"] == selected_source:
            continue
        viewers = sum(entry["viewers"] for entry in roster["entries"])
        if viewers < selected_viewers:
            relation = "underestimated"
        elif viewers > selected_viewers:
            relation = "overestimated"
        else:
            relation = "matched"
        alternates.append({"source": roster["source"], "kind": roster["kind"], "viewers": viewers,
                           "relation": relation,
                           "note": _note(selected["kind"], roster, viewers, relation)})
    return {"policy": POLICY, "policy_note": POLICY_NOTE,
            "selected": {"source": selected["source"], "kind": selected["kind"], "viewers": selected_viewers},
            "alternates": alternates}


def create(db, data):
    releases.fields(data, ("shelf", "session", "actor", "venue", "channel", "rosters"), ("stage",))
    shelf = releases.head(db, data["shelf"])
    audiences.require(db, shelf, data["actor"])
    session = releases.key(data["session"])
    venue = releases.key(data["venue"])
    stage = decisions.choice(data.get("stage", "changing-language"), decisions.STAGES)
    channel = decisions.choice(data["channel"], decisions.CHANNELS)
    rosters = _rosters(data["rosters"])
    selected = _select(rosters)
    digest = payload_hash({"shelf": shelf["id"], "session": session, "venue": venue, "stage": stage,
                           "channel": channel, "rosters": rosters})
    former = db.execute("SELECT * FROM reach_sessions WHERE shelf=? AND session=?",
                        (shelf["id"], session)).fetchone()
    if former:
        if former["request_digest"] != digest:
            raise ServiceError(409, "session_conflict", "Session rosters are immutable")
        stored = json.loads(former["rosters"])
        return {"session": session, "replayed": True,
                "roster": _roster_note(stored, json.loads(former["selected"])["source"])}
    db.execute("INSERT INTO reach_sessions VALUES(?,?,?,?,?,?,?,?)",
               (shelf["id"], session, venue, stage, channel,
                encode({"source": selected["source"], "kind": selected["kind"]}), encode(rosters), digest))
    return {"session": session, "replayed": False, "roster": _roster_note(rosters, selected["source"])}


def _session(db, shelf, name):
    row = db.execute("SELECT * FROM reach_sessions WHERE shelf=? AND session=?",
                     (shelf["id"], releases.key(name))).fetchone()
    if row is None:
        raise ServiceError(404, "session_unknown", "Reach session is unavailable")
    return dict(row) | {"rosters": json.loads(row["rosters"]), "selected": json.loads(row["selected"])}


def _cell_paths(rows, venue, screen, locale, stage, control, firmware, clock):
    """Complete step sets of one (screen, language) cell, scored like the live guide."""
    question = {"venue": venue, "screen": screen, "stage": stage, "control": control,
                "firmware": firmware, "locale": locale, "languages": []}
    pools = {}
    for row in rows:
        weight = decisions.relevance(question, row["payload"], clock)
        if weight is not None:
            pools.setdefault(row["payload"]["track"], []).append((weight, row))
    paths, conflict = {}, False
    for track, pool in pools.items():
        steps, broken = {}, None
        for step in decisions.PARTS[stage]:
            candidates = [(weight, row) for weight, row in pool if row["payload"]["step"] == step]
            if not candidates:
                broken = "incomplete"
                break
            weight = max(score for score, _ in candidates)
            selected = [row for score, row in candidates if score == weight]
            if len({row["payload"]["instruction"] for row in selected}) != 1:
                broken = "conflict"
                break
            steps[step] = sorted({row["scope"] for row in selected})
        if broken is None:
            paths[track] = steps
        elif broken == "conflict":
            conflict = True
    if paths:
        return paths, "complete"
    return paths, "conflict" if conflict else "incomplete"


def _permits_any_path(reader, paths):
    return any(all(any(reader.permits(scope) for scope in scopes) for scopes in steps.values())
               for steps in paths.values())


def _rate(readable, viewers):
    return round(readable / viewers, 4) if viewers else 0.0


def _bucket():
    return {"viewers": 0, "readable": 0, "unreachable": 0, "fallback_readable": 0,
            "screens": {}, "reasons": {}}


def _review(db, shelf, session, rosters, selected_source):
    grouped = {}
    for row in index._documents(db, shelf):
        record = dict(row) | {"payload": json.loads(row["record"])}
        grouped.setdefault((record["payload"]["screen"], record["payload"]["locale"]), []).append(record)
    cache = {}

    def cell(screen, control, firmware, locale):
        name = (screen, control, firmware, locale)
        if name not in cache:
            cache[name] = _cell_paths(grouped.get((screen, locale), []), session["venue"], screen,
                                      locale, session["stage"], control, firmware, shelf["clock"])
        return cache[name]

    selected = next(item for item in rosters if item["source"] == selected_source)
    languages = {}
    for entry in selected["entries"]:
        bucket = languages.setdefault(entry["locale"], _bucket())
        viewers = entry["viewers"]
        bucket["viewers"] += viewers
        primary_paths, primary_status = cell(entry["screen"], entry["control"], entry["firmware"],
                                             entry["locale"])
        marked = bucket["screens"].get(entry["screen"], False)
        bucket["screens"][entry["screen"]] = marked or bool(primary_paths)
        reader, reason = None, None
        if "actor" in entry:
            try:
                reader = audiences.require(db, shelf, entry["actor"], session["channel"])
            except ServiceError as exc:
                if exc.status != 403:
                    raise
                reason = exc.code  # De-permissioned viewers only ever count as unreachable.
        if reason is None:
            paths, fallback, statuses = primary_paths, False, [primary_status]
            if not paths:
                for alternative in entry["languages"]:
                    alt_paths, alt_status = cell(entry["screen"], entry["control"], entry["firmware"],
                                                 alternative)
                    statuses.append(alt_status)
                    if alt_paths:
                        paths, fallback = alt_paths, True
                        break
            if not paths:
                reason = "guide_conflict" if "conflict" in statuses else "guide_incomplete"
            elif reader is not None and not _permits_any_path(reader, paths):
                reason = "scope_denied"
            else:
                bucket["readable"] += viewers
                if fallback:
                    bucket["fallback_readable"] += viewers
        if reason is not None:
            bucket["unreachable"] += viewers
            bucket["reasons"][reason] = bucket["reasons"].get(reason, 0) + viewers
    report, totals = [], _bucket()
    for locale in sorted(languages):
        bucket = languages[locale]
        listed = len(bucket["screens"])
        screens_readable = sum(1 for flag in bucket["screens"].values() if flag)
        report.append({"locale": locale, "viewers": bucket["viewers"], "readable": bucket["readable"],
                       "unreachable": bucket["unreachable"],
                       "coverage": _rate(bucket["readable"], bucket["viewers"]),
                       "fallback_readable": bucket["fallback_readable"],
                       "screens": {"listed": listed, "readable": screens_readable,
                                   "coverage": _rate(screens_readable, listed)},
                       "unreachable_reasons": dict(sorted(bucket["reasons"].items()))})
        for name in ("viewers", "readable", "unreachable", "fallback_readable"):
            totals[name] += bucket[name]
        totals["screens"][locale] = screens_readable
        for reason, count in bucket["reasons"].items():
            totals["reasons"][reason] = totals["reasons"].get(reason, 0) + count
    screens_listed = sum(len(languages[locale]["screens"]) for locale in languages)
    screens_readable = sum(totals["screens"].values())
    summary = {"viewers": totals["viewers"], "readable": totals["readable"],
               "unreachable": totals["unreachable"],
               "coverage": _rate(totals["readable"], totals["viewers"]),
               "fallback_readable": totals["fallback_readable"],
               "screens": {"listed": screens_listed, "readable": screens_readable,
                           "coverage": _rate(screens_readable, screens_listed)},
               "unreachable_reasons": dict(sorted(totals["reasons"].items()))}
    return {"session": session["session"], "venue": session["venue"], "stage": session["stage"],
            "channel": session["channel"], "roster": _roster_note(rosters, selected_source),
            "languages": report, "totals": summary}


def run(db, data):
    releases.fields(data, ("shelf", "session", "actor"))
    shelf = releases.head(db, data["shelf"])
    audiences.require(db, shelf, data["actor"])
    session = _session(db, shelf, data["session"])
    report = _review(db, shelf, session, session["rosters"], session["selected"]["source"])
    serialized = encode(report)
    latest = db.execute("""SELECT version, generation, clock, report FROM reach_reviews
                           WHERE shelf=? AND session=? ORDER BY version DESC LIMIT 1""",
                        (shelf["id"], session["session"])).fetchone()
    if (latest and latest["generation"] == shelf["generation"] and latest["clock"] == shelf["clock"]
            and latest["report"] == serialized):
        return {"version": latest["version"], "computed": False, "current": True,
                "generation": shelf["generation"], "clock": shelf["clock"],
                "edition": shelf["active"]} | report
    version = (latest["version"] if latest else 0) + 1
    db.execute("INSERT INTO reach_reviews VALUES(?,?,?,?,?,?,?)",
               (shelf["id"], session["session"], version, shelf["generation"], shelf["clock"],
                shelf["active"], serialized))
    return {"version": version, "computed": True, "current": True,
            "generation": shelf["generation"], "clock": shelf["clock"], "edition": shelf["active"]} | report


def show(db, data):
    releases.fields(data, ("shelf", "session", "actor"), ("version",))
    shelf = releases.head(db, data["shelf"])
    audiences.require(db, shelf, data["actor"])
    session = _session(db, shelf, data["session"])
    if "version" in data:
        row = db.execute("SELECT * FROM reach_reviews WHERE shelf=? AND session=? AND version=?",
                         (shelf["id"], session["session"],
                          releases.integer(data["version"], 1))).fetchone()
    else:
        row = db.execute("""SELECT * FROM reach_reviews WHERE shelf=? AND session=?
                            ORDER BY version DESC LIMIT 1""",
                         (shelf["id"], session["session"])).fetchone()
    if row is None:
        raise ServiceError(404, "review_unknown", "Reach review is unavailable")
    latest = db.execute("SELECT MAX(version) FROM reach_reviews WHERE shelf=? AND session=?",
                        (shelf["id"], session["session"])).fetchone()[0]
    current = (row["version"] == latest and row["generation"] == shelf["generation"]
               and row["clock"] == shelf["clock"])
    return {"version": row["version"], "current": current, "generation": row["generation"],
            "clock": row["clock"], "edition": row["edition"]} | json.loads(row["report"])
