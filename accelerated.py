from __future__ import annotations

import difflib
import json
import random
import re
import time
import unicodedata
from dataclasses import dataclass, field

from sheet_logic import (HOME_COUNTRY, OVERSEAS_MAX, SQUAD_MAX, TEAM_FULL_NAME, TEAMS, find_player,
                         find_summary, find_team_blocks, fmt_money, free_slot, list_players, norm, plan_reverse,
                         plan_sale, row_blank, team_code, team_status)

AC_SET = "AC"
MISSING_COLOR = "#cfe2ff"

COUNTRY_ALIASES = {
    "ind": "India", "india": "India", "indian": "India",
    "aus": "Australia", "australia": "Australia", "australian": "Australia",
    "eng": "England", "england": "England", "english": "England",
    "sa": "South Africa", "rsa": "South Africa", "southafrica": "South Africa",
    "nz": "New Zealand", "newzealand": "New Zealand",
    "wi": "West Indies", "westindies": "West Indies",
    "afg": "Afghanistan", "afghanistan": "Afghanistan",
    "sl": "Sri Lanka", "srilanka": "Sri Lanka",
    "ban": "Bangladesh", "bd": "Bangladesh", "bangladesh": "Bangladesh",
    "zim": "Zimbabwe", "zimbabwe": "Zimbabwe",
    "ire": "Ireland", "ireland": "Ireland",
    "ned": "Netherlands", "netherlands": "Netherlands",
    "sco": "Scotland", "scotland": "Scotland",
    "usa": "USA", "us": "USA",
    "nep": "Nepal", "nepal": "Nepal",
    "uae": "UAE",
}

_WA_PREFIX = re.compile(r"^\s*\[[^\]]{3,40}\]\s*[^:]{1,40}:\s*")
_BULLET = re.compile(r"^\s*(?:[-*•·>–—+]+|\(?\d{1,3}\s*[.):\]-]+)\s*")
_PRICE_TAIL = re.compile(
    r"[\s\-–—:|,=@/]*(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)\s*(crores?|cr|c|lakhs?|lacs?|lac|l)?\.?\s*$", re.I)
_SEPARATORS = re.compile(r"\s+[-–—|]\s+|\s*\|\s*|\s*,\s*")


@dataclass
class ParsedLine:
    name: str
    country: str
    base: float | None


def _clean(line: str) -> str:
    s = unicodedata.normalize("NFC", line)
    s = _WA_PREFIX.sub("", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) not in ("So", "Sk", "Cf", "Co", "Cs") or ch == "₹")
    s = re.sub(r"[*_~`]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _to_crore(value: str, unit: str | None) -> float:
    v = float(value)
    u = (unit or "").lower()
    if u.startswith("l"):
        return round(v / 100, 2)
    if not u and v > 5:
        return round(v / 100, 2)
    return v


def canonical_country(text: str, known: dict[str, str]) -> str:
    key = norm(text)
    if not key:
        return ""
    if key in known:
        return known[key]
    if key in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[key]
    return text.strip().title()


def _is_country(text: str, known: dict[str, str]) -> bool:
    key = norm(text)
    return bool(key) and (key in known or key in COUNTRY_ALIASES)


_HEADER_WORDS = {"list", "lists", "nomination", "nominations", "nominee", "nominees", "pick", "picks",
                 "accelerated", "players", "targets", "shortlist", "squad", "wishlist"}


def _is_header(s: str) -> bool:
    if not s or s.endswith(":"):
        return True
    bare = s.strip(" -–—:|,.!>=")
    if not bare or team_code(bare):
        return True
    words = re.findall(r"[a-z]+", s.lower())
    names_team = any(team_code(w) for w in words) or any(norm(n) in norm(s) for ns in TEAMS.values() for n in ns)
    return names_team and any(w in _HEADER_WORDS for w in words)


def parse_line(line: str, known_countries: dict[str, str] | None = None) -> ParsedLine | None:
    known = known_countries or {}
    s = _clean(line)
    if _is_header(s):
        return None
    s = _BULLET.sub("", s).strip()
    country, base = "", None

    for inner in re.findall(r"\(([^)]*)\)", s):
        if re.search(r"\d", inner):
            m = _PRICE_TAIL.search(inner)
            if m and base is None:
                base = _to_crore(m.group(1), m.group(2))
            rest = _PRICE_TAIL.sub("", inner).strip(" ,-")
            if rest and not country:
                country = rest
        elif not country:
            country = inner
    s = re.sub(r"\([^)]*\)", " ", s)

    m = _PRICE_TAIL.search(s)
    if m and re.search(r"[A-Za-z]", s[:m.start()]):
        if base is None:
            base = _to_crore(m.group(1), m.group(2))
        s = s[:m.start()]

    parts = [p for p in _SEPARATORS.split(s) if p.strip()]
    if not country and len(parts) >= 2 and _is_country(parts[-1], known):
        country = parts[-1]
        parts = parts[:-1]
    name = " ".join(" ".join(parts).split()).strip(" -–—:|,.")
    if not re.search(r"[A-Za-z]", name):
        return None
    if team_code(name):
        return None
    return ParsedLine(name=name, country=canonical_country(country, known), base=base)


def parse_list(text: str, known_countries: dict[str, str] | None = None) -> tuple[list[ParsedLine], list[str]]:
    out, skipped, seen = [], [], set()
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        p = parse_line(raw, known_countries)
        if p is None:
            if not _is_header(_clean(raw)):
                skipped.append(raw.strip())
            continue
        if norm(p.name) in seen:
            continue
        seen.add(norm(p.name))
        out.append(p)
    return out, skipped


def split_teams(text: str) -> list[str]:
    return [t.strip() for t in re.split(r"[/,&+]", text or "") if t.strip()]


TEAM_COLORS = {
    "CSK": "#F9CD05", "DC": "#17479E", "GT": "#1B2133", "KKR": "#3A225D", "LSG": "#00A7E1",
    "MI": "#004BA0", "PBKS": "#D71920", "RCB": "#EC1C24", "RR": "#EA1A85", "SRH": "#F26522",
}

PENDING, SOLD, UNSOLD = "pending", "sold", "unsold"


@dataclass
class Nominee:
    name: str
    country: str
    base: float | None
    teams: list[str]
    source: str
    unsold: bool = False
    note: str = ""


@dataclass
class ACPlan:
    nominees: list[Nominee] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    unreadable: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    from_list: int = 0
    new_names: int = 0
    set_no: object = ""

    def store(self) -> dict:
        return {"set_no": self.set_no, "players": [
            {"name": n.name, "country": n.country, "base": n.base, "teams": n.teams, "unsold": n.unsold}
            for n in self.nominees]}


def _fmt_num(v: float | None):
    if v is None:
        return ""
    return int(v) if float(v).is_integer() else round(float(v), 2)


def _set_label(p) -> str:
    return f"Set {p.set_no} · {p.set_name}" if p.set_no else (p.set_name or "an earlier set")


def is_overseas(country: str) -> bool:
    return bool((country or "").strip()) and norm(country) != HOME_COUNTRY


def build_ac_plan(store, auction_values, texts: dict[str, str], team_order: list[str]) -> ACPlan:
    plan = ACPlan()
    lay, players = list_players(auction_values)
    known = {}
    for p in players:
        if p.country.strip():
            known.setdefault(norm(p.country), p.country.strip())
    in_list = {norm(p.name): p for p in players}
    all_names = [p.name for p in players]

    merged: dict[str, Nominee] = {}
    for e in (store or {}).get("players", []):
        merged[norm(e["name"])] = Nominee(e["name"], e.get("country", ""), e.get("base"), list(e.get("teams", [])),
                                          "Already in the AC set", unsold=bool(e.get("unsold")))

    pasted_any = False
    for code in team_order:
        parsed, skipped = parse_list(texts.get(code, ""), known)
        if skipped:
            plan.unreadable[code] = skipped
        for item in parsed:
            pasted_any = True
            key = norm(item.name)
            orig = in_list.get(key)
            if orig is not None and orig.sold:
                where = "the AC set" if key in merged else _set_label(orig)
                plan.problems.append(f"{orig.name} was already sold to {orig.team} in {where}, "
                                     f"so {code}'s nomination was ignored.")
                continue
            if key in merged:
                n = merged[key]
                if code not in n.teams:
                    n.teams.append(code)
                if not n.country and item.country:
                    n.country = item.country
                if n.base is None and item.base is not None:
                    n.base = item.base
                continue
            if orig is not None:
                n = Nominee(orig.name, orig.country or item.country, orig.base if orig.base is not None else item.base,
                            [code], f"In the list · {_set_label(orig)}" + (" (unsold)" if orig.unsold else ""))
                plan.from_list += 1
            else:
                close = difflib.get_close_matches(item.name, all_names, n=1, cutoff=0.85)
                note = f"Not in the list. Did you mean {close[0]}?" if close else ""
                shown = item.name.title() if item.name.islower() else item.name
                n = Nominee(shown, item.country, item.base, [code], "New", note=note)
                plan.new_names += 1
            merged[key] = n

    if not pasted_any:
        plan.errors.append("Paste at least one team's list first.")
        return plan
    plan.nominees = sorted(merged.values(), key=lambda n: -len(n.teams))
    plan.set_no = (store or {}).get("set_no") or ""
    if not plan.set_no:
        nums = [int(float(p.set_no)) for p in players if re.fullmatch(r"\d+(\.0+)?", p.set_no or "")]
        plan.set_no = (max(nums) + 1) if nums else ""
    return plan


@dataclass
class ACRow:
    entry: dict
    player: object
    state: str
    team: str | None = None
    price: float | None = None

    @property
    def name(self):
        return self.player.name if self.player is not None else self.entry["name"]

    @property
    def country(self):
        return (self.player.country if self.player is not None and self.player.country else "") or \
            self.entry.get("country", "")

    @property
    def base(self):
        if self.player is not None and self.player.base is not None:
            return self.player.base
        return self.entry.get("base")

    @property
    def overseas(self):
        return is_overseas(self.country)


def ac_rows(store, auction_values) -> list[ACRow]:
    if not store:
        return []
    _, players = list_players(auction_values)
    rows = []
    for e in store.get("players", []):
        p = find_player(players, e["name"])
        if p is not None and p.sold:
            rows.append(ACRow(e, p, SOLD, team_code(p.team), p.price))
        elif e.get("unsold"):
            rows.append(ACRow(e, p, UNSOLD))
        else:
            rows.append(ACRow(e, p, PENDING))
    return rows


def _put_store(backend, store, guards=None):
    ops = [{"action": "expect", "cells": guards}] if guards else []
    ops.append({"action": "ac_put", "data": json.dumps(store) if store else ""})
    return backend.run_batch(ops, read_after=True)


def save_ac(backend, store):
    return _put_store(backend, store)


def _entry(store, name):
    e = next((e for e in (store or {}).get("players", []) if norm(e["name"]) == norm(name)), None)
    if e is None:
        raise RuntimeError(f"{name} isn't in the AC set any more. Refresh and try again.")
    return e


def _append_plan(d, entry, set_no, price, code):
    from backends import _guards, _sale_guard_cells, change_ops

    av = d["auction"][0]
    rv, rf = d["roster"]
    lay, players = list_players(av)
    if find_player(players, entry["name"]) is not None:
        raise RuntimeError(f"{entry['name']} has just been added to the player list. Refresh and try again.")
    plan = plan_sale(av, rv, rf, entry["name"], price, code, overseas_override=is_overseas(entry.get("country", "")))
    if plan.errors:
        raise RuntimeError(" ".join(plan.errors))
    last = max((r for r in range(len(av)) if not row_blank(av, r)), default=lay.header_row)
    row = last + 1
    width = max(c for c in (lay.set_no_col, lay.set_col, lay.name_col, lay.base_col, lay.country_col,
                            lay.price_col, lay.team_col) if c is not None) + 1
    values = [""] * width
    if lay.set_no_col is not None:
        values[lay.set_no_col] = set_no
    if lay.set_col is not None:
        values[lay.set_col] = AC_SET
    values[lay.name_col] = entry["name"]
    if lay.base_col is not None:
        values[lay.base_col] = _fmt_num(entry.get("base"))
    if lay.country_col is not None:
        values[lay.country_col] = entry.get("country", "")
    values[lay.price_col] = _fmt_num(price)
    values[lay.team_col] = code
    ranges = [{"row": row, "col": 0, "nrows": 1, "ncols": width, "color": None}]
    if lay.base_col is not None and entry.get("base") is None:
        ranges.append({"row": row, "col": lay.base_col, "color": MISSING_COLOR})
    if lay.country_col is not None and not entry.get("country"):
        ranges.append({"row": row, "col": lay.country_col, "color": MISSING_COLOR})
    ops = change_ops(plan.changes, plan.format_from) + [
        {"action": "set_rows", "tab": "auction", "row": row, "col": 0, "values": [values]},
        {"action": "set_backgrounds", "tab": "auction", "ranges": ranges},
    ]
    guards = _guards(d, plan.changes, _sale_guard_cells(d, entry["name"], code) + [("auction", row, lay.name_col)])
    return plan, ops, guards


def sell_ac(backend, name, price, code, data=None):
    from backends import OutdatedScript, SheetConflict, quick_sale

    if price is None or price <= 0:
        raise RuntimeError("Enter the price first.")
    d = data if data is not None else backend.read()
    store = d.get("ac")
    entry = _entry(store, name)
    _, players = list_players(d["auction"][0])
    p = find_player(players, entry["name"])
    if p is not None and p.sold:
        raise RuntimeError(f"{p.name} is already sold to {p.team}. Refresh the table.")
    if p is not None:
        plan, new = quick_sale(backend, data, p.name, price, code)
        if plan.errors:
            raise RuntimeError(" ".join(plan.errors))
        return p.team, plan.warnings, new, False
    try:
        plan, ops, guards = _append_plan(d, entry, store.get("set_no", ""), price, code)
        new = backend.run_batch([{"action": "expect", "cells": guards}] + ops, read_after=True)
    except (SheetConflict, OutdatedScript):
        fresh = backend.read()
        plan, ops, _ = _append_plan(fresh, _entry(fresh.get("ac"), name), store.get("set_no", ""), price, code)
        new = backend.run_batch(ops, read_after=True)
    warnings = [w for w in plan.warnings if "isn't in the auction list" not in w]
    return "", warnings, new, True


def _set_unsold(backend, d, name, flag):
    store = json.loads(json.dumps(d.get("ac") or {}))
    _entry(store, name)["unsold"] = flag
    return _put_store(backend, store)


def unsold_ac(backend, name, data=None):
    d = data if data is not None else backend.read()
    rows = {norm(r.entry["name"]): r for r in ac_rows(d.get("ac"), d["auction"][0])}
    r = rows.get(norm(name))
    if r is None:
        raise RuntimeError(f"{name} isn't in the AC set any more. Refresh and try again.")
    if r.state != PENDING:
        raise RuntimeError(f"{r.name} is already {r.state}. Refresh the table.")
    return "", _set_unsold(backend, d, name, True)


def undo_ac(backend, name, kind, original_team, data=None, appended=False):
    from backends import OutdatedScript, SheetConflict, _guards, change_ops, quick_reverse

    d = data if data is not None else backend.read()
    if kind == "unsold":
        return _set_unsold(backend, d, name, False)
    if not appended:
        plan, new = quick_reverse(backend, data, name, restore_team=original_team)
        if plan.errors:
            raise RuntimeError(" ".join(plan.errors))
        return new

    def build(dd):
        lay, players = list_players(dd["auction"][0])
        p = find_player(players, name)
        if p is None:
            raise RuntimeError(f"{name} is no longer in the player list.")
        plan = plan_reverse(dd["auction"][0], dd["roster"][0], dd["roster"][1], name)
        if plan.errors:
            raise RuntimeError(" ".join(plan.errors))
        roster = [c for c in plan.changes if c.tab == "roster"]
        ops = change_ops(roster) + [{"action": "delete_rows", "tab": "auction", "rows": [p.row]}]
        cells = [("auction", p.row, lay.name_col), ("auction", p.row, lay.team_col)]
        return ops, _guards(dd, roster, cells)

    try:
        ops, guards = build(d)
        return backend.run_batch([{"action": "expect", "cells": guards}] + ops, read_after=True)
    except (SheetConflict, OutdatedScript):
        ops, _ = build(backend.read())
        return backend.run_batch(ops, read_after=True)


def render(backend, data, load, badge):
    import pandas as pd
    import streamlit as st

    if st.session_state.pop("ac_clear", False):
        for code in TEAMS:
            st.session_state[f"ac_{code}"] = ""

    a_vals = data["auction"][0]
    r_vals, r_forms = data["roster"]
    store = data.get("ac")
    _, players = list_players(a_vals)
    blocks = find_team_blocks(r_vals, r_forms)
    status = team_status(r_vals, players, blocks, find_summary(r_vals))
    order = [c for c, _ in sorted(blocks.items(), key=lambda kv: (kv[1].header_row, kv[1].name_col))] or list(TEAMS)

    def keep(new):
        if new is not None:
            st.session_state.data = new
        else:
            load(force=True)

    st.title("⚡ Accelerated auction")
    for kind, msg in st.session_state.pop("ac_flash", []):
        getattr(st, kind)(msg)

    st.subheader("1. Team nominations")
    st.caption("Paste each team's list from Discord or WhatsApp, one player per line, "
               "e.g. `Akash Madhwal (India) - 0.3`. Country and base price are optional. "
               "The AC set is kept privately in the app; nothing appears in the sheet until a player is sold.")
    cols = st.columns(2)
    texts = {}
    for i, code in enumerate(order):
        s = status[code]
        purse = fmt_money(s.purse_left) if s.purse_left is not None else "—"
        ov = f"{s.overseas}/{OVERSEAS_MAX}" if s.overseas is not None else "—"
        with cols[i % 2]:
            st.markdown(f"{badge(code)} &nbsp;**{TEAM_FULL_NAME[code]}** &nbsp;·&nbsp; {purse} · "
                        f"{s.squad_size}/{SQUAD_MAX} · ✈️ {ov}", unsafe_allow_html=True)
            texts[code] = st.text_area(code, key=f"ac_{code}", height=130, label_visibility="collapsed",
                                       placeholder="One player per line")

    plan = build_ac_plan(store, a_vals, texts, order) if any(t.strip() for t in texts.values()) else None
    if plan is not None:
        for e in plan.errors:
            st.error(e)
        for code, lines in plan.unreadable.items():
            st.warning(f"{code}: couldn't read " + ", ".join(f"“{l}”" for l in lines))
        for msg in plan.problems:
            st.warning(msg)
        if plan.nominees:
            df = pd.DataFrame([{"Player": n.name, "Teams": "/".join(n.teams), "Nominations": len(n.teams),
                                "Country": n.country, "Base (Cr)": "" if n.base is None else f"{n.base:g}",
                                "From": n.source + (f" · {n.note}" if n.note else "")} for n in plan.nominees])
            blue = f"background-color: {MISSING_COLOR}"
            styled = df.style.map(lambda v: blue if v == "" else "", subset=["Country", "Base (Cr)"])
            st.caption(f"Preview: {len(plan.nominees)} players in the AC set, {plan.from_list} from the player list, "
                       f"{plan.new_names} new. Blue = missing.")
            st.dataframe(styled, hide_index=True, width="stretch")

    b1, b2 = st.columns([3, 1])
    if b1.button("⚡ Save AC set" if not store else "⚡ Add to AC set", type="primary", width="stretch",
                 disabled=not (plan and plan.nominees and not plan.errors)):
        try:
            with st.spinner("Saving the AC set…"):
                fresh = backend.read()
                p2 = build_ac_plan(fresh.get("ac"), fresh["auction"][0], texts, order)
                if p2.errors:
                    raise RuntimeError(" ".join(p2.errors))
                new = save_ac(backend, p2.store())
            st.session_state.ac_flash = [("success", f"AC set saved: {len(p2.nominees)} players. "
                                                     f"Nothing was written to the sheet.")]
            st.session_state.ac_clear = True
        except Exception as e:
            new = None
            st.session_state.ac_flash = [("error", f"Couldn't save the AC set: {e}")]
        keep(new)
        st.rerun()
    if store:
        with b2.popover("🗑 Clear AC set", width="stretch"):
            st.caption("Removes the saved AC set. Sales already made stay in the sheet.")
            if st.button("Yes, clear it", type="primary", key="ac_clear_yes"):
                try:
                    keep(save_ac(backend, None))
                    st.session_state.ac_history = []
                    st.session_state.ac_flash = [("info", "AC set cleared.")]
                except Exception as e:
                    st.session_state.ac_flash = [("error", f"Couldn't clear it: {e}")]
                st.rerun()

    st.divider()
    st.subheader("2. Run the AC set")
    rows = ac_rows(store, a_vals)
    if not rows:
        st.info("No AC set yet. Paste the teams' lists above and press Save AC set.")
        return

    css = []
    for code, color in TEAM_COLORS.items():
        fg = "#111" if code == "CSK" else "#fff"
        css.append(f'[class*="st-key-acb_{code}_"] button {{background:{color};color:{fg};border:none;'
                   f'font-weight:700;min-height:2rem;padding:0 .7rem}}'
                   f'[class*="st-key-acb_{code}_"] button:disabled {{opacity:.3}}')
    st.markdown("<style>" + "".join(css) + ".ac-sub{font-size:.8rem;opacity:.7}"
                ".ac-head{font-size:.8rem;font-weight:600;opacity:.6;text-transform:uppercase}"
                ".acwheel{font-size:1.9rem;font-weight:800;text-align:center;padding:16px 8px 10px;border-radius:14px;"
                "background:linear-gradient(135deg,#3b0a57,#7a1fa2);color:#fff}"
                ".acwheel small{display:block;font-size:.9rem;font-weight:500;opacity:.85;margin-top:4px}"
                ".acwheel .teams{margin-top:8px;font-size:1rem}</style>", unsafe_allow_html=True)

    m1, m2, m3 = st.columns(3)
    m1.metric("To auction", sum(r.state == PENDING for r in rows))
    m2.metric("Sold", sum(r.state == SOLD for r in rows))
    m3.metric("Unsold", sum(r.state == UNSOLD for r in rows))

    hist = st.session_state.setdefault("ac_history", [])
    action = None

    def team_buttons(r, price, prefix):
        nonlocal action
        key = norm(r.entry["name"])
        for t in r.entry.get("teams", []):
            tc = team_code(t)
            if tc is None:
                continue
            s = status.get(tc)
            why = None
            if price <= 0:
                why = "Enter a price first"
            elif s and s.purse_left is not None and price > s.purse_left + 1e-9:
                why = f"{tc} only has {fmt_money(s.purse_left)} left"
            elif s and s.squad_size >= SQUAD_MAX:
                why = f"{tc} already has {SQUAD_MAX} players"
            elif r.overseas and s and s.overseas is not None and s.overseas >= OVERSEAS_MAX:
                why = f"{tc} has no overseas slots left"
            elif tc in blocks and free_slot(r_vals, blocks[tc]) is None:
                why = f"No empty row left in the {tc} squad column"
            if st.button(tc, key=f"acb_{tc}_{prefix}{key}", disabled=why is not None,
                         help=why or f"Sold to {TEAM_FULL_NAME[tc]} for {fmt_money(price)}"):
                action = ("sale", r, price, tc)

    def info_line(r):
        return " · ".join((r.country or "country?", f"base {r.base:g}" if r.base is not None else "base?"))

    st.markdown("##### 🎡 Wheel")
    w1, w2 = st.columns([1, 1.2], gap="large")
    with w1:
        include_unsold = st.checkbox("Include unsold players", key="acw_unsold")
        pool = [r for r in rows if r.state == PENDING or (include_unsold and r.state == UNSOLD)]
        wheel = st.empty()
        if st.button("Spin the wheel", type="primary", width="stretch", disabled=not pool, key="acw_spin"):
            winner = random.choice(pool)
            names = [r.name for r in pool]
            for i in range(22 if len(pool) > 1 else 1):
                wheel.markdown(f'<div class="acwheel">{random.choice(names)}<small>spinning…</small></div>',
                               unsafe_allow_html=True)
                time.sleep(0.04 + i * 0.012)
            st.session_state.ac_pick = winner.entry["name"]
        picked = next((r for r in rows if norm(r.entry["name"]) == norm(st.session_state.get("ac_pick", ""))), None)
        if picked is not None:
            badges = " ".join(badge(t) for t in picked.entry.get("teams", []) if team_code(t))
            wheel.markdown(f'<div class="acwheel">{picked.name}<small>{info_line(picked)}</small>'
                           f'<div class="teams">{badges}</div></div>', unsafe_allow_html=True)
        else:
            wheel.markdown(f'<div class="acwheel">?<small>{len(pool)} players to draw from</small></div>',
                           unsafe_allow_html=True)
    with w2:
        if picked is not None and picked.state in (PENDING, UNSOLD):
            key = norm(picked.entry["name"])
            default = float(picked.base or 0.3)
            price = st.number_input("Price (₹ Cr)", key=f"acw_p_{key}", value=default, min_value=0.0, step=0.05,
                                    format="%.2f")
            st.caption("Click the team that won")
            with st.container(horizontal=True, gap="small"):
                team_buttons(picked, price, "w_")
            if picked.state == PENDING and st.button("🚫 Unsold", key=f"acu_w_{key}"):
                action = ("unsold", picked, None, None)
        elif picked is not None:
            st.markdown(f"**{picked.name}** is already sold to {badge(picked.team)} for "
                        f"{fmt_money(picked.price)}.", unsafe_allow_html=True)
        else:
            st.caption("Spin the wheel, or use the table below to pick any player.")

    st.markdown("##### 📋 AC set")
    f1, f2, f3 = st.columns([2, 1, 1.4])
    query = f1.text_input("Find a player", key="ac_search", placeholder="Type a name", label_visibility="collapsed")
    show_done = f2.toggle("Show finished", value=True, key="ac_show_done")
    if hist:
        name, kind, original, team, price, appended = hist[-1]
        label = f"↩️ Undo {name} → {team}" if kind == "sale" else f"↩️ Undo {name} unsold"
        if f3.button(label, width="stretch", key="ac_undo"):
            new = None
            try:
                new = undo_ac(backend, name, kind, original, data=data, appended=appended)
                hist.pop()
                st.session_state.ac_flash = [("info", f"Undone: {name} is back up for auction.")]
            except Exception as e:
                st.session_state.ac_flash = [("error", f"Undo failed: {e}")]
            keep(new)
            st.rerun()

    widths = [0.35, 2.6, 1.3, 5, 0.9]
    h = st.columns(widths)
    for col, text in zip(h, ["#", "Player", "Price (Cr)", "Teams", ""]):
        col.markdown(f'<span class="ac-head">{text}</span>', unsafe_allow_html=True)

    with st.container(height=640, border=False):
        for i, r in enumerate(rows, 1):
            if query and query.lower() not in r.name.lower():
                continue
            if not show_done and r.state != PENDING:
                continue
            key = norm(r.entry["name"])
            c = st.columns(widths, vertical_alignment="center")
            c[0].markdown(f'<span class="ac-sub">{i}</span>', unsafe_allow_html=True)
            c[1].markdown(f"**{r.name}**<br><span class='ac-sub'>{info_line(r)}</span>", unsafe_allow_html=True)
            if r.state == PENDING:
                price = c[2].number_input("Price", key=f"acp_{key}", value=float(r.base or 0.3), min_value=0.0,
                                          step=0.05, format="%.2f", label_visibility="collapsed")
                with c[3].container(horizontal=True, gap="small"):
                    team_buttons(r, price, "")
                if c[4].button("🚫", key=f"acu_{key}", help="Unsold: no team bought him"):
                    action = ("unsold", r, None, None)
            elif r.state == SOLD:
                c[2].markdown(fmt_money(r.price) if r.price is not None else "—")
                c[3].markdown(f"{badge(r.team)} &nbsp;✅ Sold", unsafe_allow_html=True)
            else:
                c[2].markdown("—")
                c[3].markdown("🚫 Unsold")

    if action:
        kind, r, price, tc = action
        new = None
        try:
            with st.spinner("Updating the sheet…"):
                if kind == "sale":
                    original, warnings, new, appended = sell_ac(backend, r.entry["name"], price, tc, data=data)
                    hist.append((r.name, "sale", original, tc, price, appended))
                    extra = (" " + " ".join(warnings)) if warnings else ""
                    st.session_state.ac_flash = [("success", f"🎉 {r.name} sold to {TEAM_FULL_NAME[tc]} for "
                                                             f"{fmt_money(price)}.{extra}")]
                else:
                    original, new = unsold_ac(backend, r.entry["name"], data=data)
                    hist.append((r.name, "unsold", original, None, None, False))
                    st.session_state.ac_flash = [("info", f"🚫 {r.name} marked unsold.")]
        except Exception as e:
            st.session_state.ac_flash = [("error", f"Not saved: {e}")]
        keep(new)
        st.rerun()
