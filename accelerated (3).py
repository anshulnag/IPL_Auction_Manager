from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field

from sheet_logic import (TEAM_FULL_NAME, TEAMS, UNSOLD_MARK, Change, find_summary, free_slot, find_team_blocks, fmt_money, is_formula,
                         list_players, norm, parse_money, plan_sale, row_blank, squad, team_code, cell,
                         OVERSEAS_MAX, SQUAD_MAX, team_status)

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


@dataclass
class Nominee:
    name: str
    country: str
    base: float | None
    teams: list[str]
    source: str
    price: str = ""
    locked: bool = False
    note: str = ""


@dataclass
class ACPlan:
    nominees: list[Nominee] = field(default_factory=list)
    ops: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    unreadable: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    moved: int = 0
    new_names: int = 0


def _fmt_num(v: float | None):
    if v is None:
        return ""
    return int(v) if float(v).is_integer() else round(float(v), 2)


def _set_label(p) -> str:
    return f"Set {p.set_no} · {p.set_name}" if p.set_no else (p.set_name or "an earlier set")


def is_ac(p) -> bool:
    return norm(p.set_name) == norm(AC_SET)


def build_ac_plan(auction_values, texts: dict[str, str], team_order: list[str]) -> ACPlan:
    plan = ACPlan()
    lay, players = list_players(auction_values)
    if lay.set_col is None:
        plan.errors.append("The auction tab needs a SET column so the AC set can be labelled.")
        return plan

    known = {}
    for p in players:
        if p.country.strip():
            known.setdefault(norm(p.country), p.country.strip())

    existing_ac = [p for p in players if is_ac(p)]
    others = {norm(p.name): p for p in players if not is_ac(p)}
    all_names = [p.name for p in players]

    merged: dict[str, Nominee] = {}
    rows_to_delete: list[int] = []
    for p in existing_ac:
        locked = p.sold and p.price is not None
        teams = [p.team.strip()] if locked else [t for t in (team_code(x) or x for x in split_teams(p.team)) if t]
        if p.unsold:
            teams = []
        merged[norm(p.name)] = Nominee(p.name, p.country, p.base, teams, "AC",
                                       price=_fmt_num(p.price) if p.price is not None else "", locked=locked)
        rows_to_delete.append(p.row)

    pasted_any = False
    for code in team_order:
        parsed, skipped = parse_list(texts.get(code, ""), known)
        if skipped:
            plan.unreadable[code] = skipped
        for item in parsed:
            pasted_any = True
            key = norm(item.name)
            if key in merged:
                n = merged[key]
                if n.locked:
                    plan.problems.append(f"{n.name} is already sold in the AC set to {n.teams[0]}, so "
                                         f"{code}'s nomination was ignored.")
                    continue
                if code not in n.teams:
                    n.teams.append(code)
                if not n.country and item.country:
                    n.country = item.country
                if n.base is None and item.base is not None:
                    n.base = item.base
                continue
            orig = others.get(key)
            if orig is not None and orig.sold:
                plan.problems.append(f"{orig.name} was already sold to {orig.team} in {_set_label(orig)}, "
                                     f"so {code}'s nomination was ignored.")
                continue
            if orig is not None:
                n = Nominee(orig.name, orig.country or item.country, orig.base if orig.base is not None else item.base,
                            [code], f"Moved from {_set_label(orig)}")
                rows_to_delete.append(orig.row)
                plan.moved += 1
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

    width = max(c for c in (lay.set_no_col, lay.set_col, lay.name_col, lay.base_col, lay.country_col,
                            lay.price_col, lay.team_col) if c is not None) + 1
    set_no = next((p.set_no for p in existing_ac if p.set_no), "")
    if not set_no:
        nums = [int(float(p.set_no)) for p in players if re.fullmatch(r"\d+(\.0+)?", p.set_no or "")]
        set_no = (max(nums) + 1) if nums else ""

    rows, blue = [], []
    for i, n in enumerate(plan.nominees):
        r = [""] * width
        if lay.set_no_col is not None:
            r[lay.set_no_col] = set_no
        r[lay.set_col] = AC_SET
        r[lay.name_col] = n.name
        if lay.base_col is not None:
            r[lay.base_col] = _fmt_num(n.base)
            if n.base is None:
                blue.append((i, lay.base_col))
        if lay.country_col is not None:
            r[lay.country_col] = n.country
            if not n.country:
                blue.append((i, lay.country_col))
        r[lay.price_col] = n.price
        r[lay.team_col] = "/".join(n.teams)
        rows.append(r)

    last = max((r for r in range(len(auction_values)) if not row_blank(auction_values, r)), default=lay.header_row)
    rows_to_delete = sorted(set(rows_to_delete))
    start = last + 1 - len(rows_to_delete)

    if rows_to_delete:
        plan.ops.append({"action": "delete_rows", "tab": "auction", "rows": rows_to_delete})
    plan.ops.append({"action": "set_rows", "tab": "auction", "row": start, "col": 0, "values": rows})
    ranges = [{"row": start, "col": 0, "nrows": len(rows), "ncols": width, "color": None}]
    ranges += [{"row": start + i, "col": c, "nrows": 1, "ncols": 1, "color": MISSING_COLOR} for i, c in blue]
    plan.ops.append({"action": "set_backgrounds", "tab": "auction", "ranges": ranges})
    return plan


READY, DONE = "Ready", "Already in squad"


def ac_status(auction_values, roster_values, roster_formulas) -> list[tuple[object, str, str | None]]:
    _, players = list_players(auction_values)
    blocks = find_team_blocks(roster_values, roster_formulas)
    in_squad = {}
    for code, b in blocks.items():
        for _, n, _ in squad(roster_values, b):
            in_squad.setdefault(norm(n), code)
    out = []
    for p in players:
        if not is_ac(p):
            continue
        teams = split_teams(p.team)
        code = team_code(p.team)
        if not p.team.strip():
            out.append((p, "No team (no buyer?)", None))
        elif p.unsold:
            out.append((p, "Unsold", None))
        elif len(teams) > 1:
            out.append((p, "Still has several teams", None))
        elif code is None:
            out.append((p, f"Unknown team '{p.team}'", None))
        elif p.price is None or p.price <= 0:
            out.append((p, "No price", code))
        elif norm(p.name) in in_squad:
            other = in_squad[norm(p.name)]
            out.append((p, DONE if other == code else f"Already in {other}'s squad", code))
        else:
            out.append((p, READY, code))
    return out


def _simulate_formula_cells(rv, rf, block, srow, price, overseas):
    cells = []
    if block.purse_cell:
        cells.append((*block.purse_cell, -price))
    if srow:
        deltas = {"purse_available": -price, "purse_used": price}
        if overseas:
            deltas.update({"overseas_used": 1, "overseas_left": -1})
        cells += [(srow.row, srow.cols[k], d) for k, d in deltas.items() if k in srow.cols]
    for r, c, d in cells:
        if is_formula(cell(rf, r, c)):
            v = parse_money(cell(rv, r, c)) or 0
            rv[r][c] = f"{round(v + d, 2)}"


def _apply(rv, changes):
    for ch in changes:
        if ch.tab != "roster":
            continue
        while len(rv) <= ch.row:
            rv.append([""] * len(rv[0]))
        if ch.col >= len(rv[ch.row]):
            rv[ch.row].extend([""] * (ch.col + 1 - len(rv[ch.row])))
        rv[ch.row][ch.col] = str(ch.value)


def push_ac(backend) -> dict:
    report = {"pushed": [], "skipped": [], "failed": []}
    data = backend.read()
    av = data["auction"][0]
    rv, rf = data["roster"]
    pending, formats = [], []

    def flush():
        ops = []
        if pending:
            ops.append({"action": "write", "changes": [
                {"tab": c.tab, "row": c.row, "col": c.col, "value": c.value} for c in pending]})
        ops += [{"action": "copy_format", "tab": "roster", "src_row": s, "dst_row": d, "col": c, "ncols": 2}
                for s, d, c in formats]
        backend.run_batch(ops)
        pending.clear()
        formats.clear()

    for p, state, code in ac_status(av, rv, rf):
        if state == DONE:
            continue
        if state != READY:
            report["skipped"].append((p.name, state))
            continue
        plan = plan_sale(av, rv, rf, p.name, p.price, code, roster_only=True)
        if plan.errors:
            report["failed"].append((p.name, " ".join(plan.errors)))
            continue
        blocks = find_team_blocks(rv, rf)
        _apply(rv, plan.changes)
        _simulate_formula_cells(rv, rf, blocks[code], find_summary(rv).get(code), p.price, p.overseas)
        pending.extend(plan.changes)
        if plan.format_from:
            formats.append(plan.format_from)
        warn = [w for w in plan.warnings if "isn't in the auction list" not in w]
        if not p.country.strip():
            warn.append("Country is blank, so they were counted as Indian.")
        report["pushed"].append((p.name, code, p.price, " ".join(warn)))
    flush()
    return report


TEAM_COLORS = {
    "CSK": "#F9CD05", "DC": "#17479E", "GT": "#1B2133", "KKR": "#3A225D", "LSG": "#00A7E1",
    "MI": "#004BA0", "PBKS": "#D71920", "RCB": "#EC1C24", "RR": "#EA1A85", "SRH": "#F26522",
}


def _ac_player(data, name):
    lay, players = list_players(data["auction"][0])
    p = next((p for p in players if is_ac(p) and norm(p.name) == norm(name)), None)
    if p is None:
        raise RuntimeError(f"{name} isn't in the AC set any more. Refresh and try again.")
    return lay, p


def _cells(lay, p):
    return [("auction", p.row, lay.name_col), ("auction", p.row, lay.team_col), ("auction", p.row, lay.price_col)]


def sell_ac(backend, name, price, code, data=None):
    from backends import quick_sale

    if price is None or price <= 0:
        raise RuntimeError("Enter the price first.")
    lay, p = _ac_player(data if data is not None else backend.read(), name)
    if not p.nominated:
        raise RuntimeError(f"{p.name} is already {'unsold' if p.unsold else 'sold to ' + p.team}. Refresh the table.")
    plan, new = quick_sale(backend, data, p.name, price, code)
    if plan.errors:
        raise RuntimeError(" ".join(plan.errors))
    return p.team, plan.warnings, new


def unsold_ac(backend, name, data=None):
    from backends import quick_write

    lay, p = _ac_player(data if data is not None else backend.read(), name)
    if not p.nominated:
        raise RuntimeError(f"{p.name} is already {'unsold' if p.unsold else 'sold to ' + p.team}. Refresh the table.")

    def make(d):
        lay2, p2 = _ac_player(d, name)
        if not p2.nominated:
            return [], []
        return ([Change("auction", p2.row, lay2.team_col, UNSOLD_MARK), Change("auction", p2.row, lay2.price_col, "")],
                _cells(lay2, p2))

    return p.team, quick_write(backend, data, make)


def undo_ac(backend, name, kind, original_team, data=None):
    from backends import quick_reverse, quick_write

    if kind == "sale":
        plan, new = quick_reverse(backend, data, name, restore_team=original_team)
        if plan.errors:
            raise RuntimeError(" ".join(plan.errors))
        return new

    def make(d):
        lay2, p2 = _ac_player(d, name)
        return ([Change("auction", p2.row, lay2.team_col, original_team), Change("auction", p2.row, lay2.price_col, "")],
                _cells(lay2, p2))

    return quick_write(backend, data, make)


def render(backend, data, load, badge):
    import pandas as pd
    import streamlit as st

    if st.session_state.pop("ac_clear", False):
        for code in TEAMS:
            st.session_state[f"ac_{code}"] = ""

    a_vals = data["auction"][0]
    r_vals, r_forms = data["roster"]
    _, players = list_players(a_vals)
    blocks = find_team_blocks(r_vals, r_forms)
    status = team_status(r_vals, players, blocks, find_summary(r_vals))
    order = [c for c, _ in sorted(blocks.items(), key=lambda kv: (kv[1].header_row, kv[1].name_col))] or list(TEAMS)

    st.title("⚡ Accelerated auction")
    for kind, msg in st.session_state.pop("ac_flash", []):
        getattr(st, kind)(msg)

    st.subheader("1. Team nominations")
    st.caption("Paste each team's list from Discord or WhatsApp, one player per line, "
               "e.g. `Akash Madhwal (India) - 0.3`. Country and base price are optional.")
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

    plan = build_ac_plan(a_vals, texts, order) if any(t.strip() for t in texts.values()) else None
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
            st.caption(f"Preview: {len(plan.nominees)} players in the AC set, {plan.moved} moved from earlier sets, "
                       f"{plan.new_names} new. Blue = missing, left blank in the sheet.")
            st.dataframe(styled, hide_index=True, width="stretch")

    if st.button("⚡ Create AC set", type="primary", width="stretch",
                 disabled=not (plan and plan.nominees and not plan.errors)):
        try:
            with st.spinner("Writing the AC set…"):
                fresh = build_ac_plan(backend.read()["auction"][0], texts, order)
                if fresh.errors:
                    raise RuntimeError(" ".join(fresh.errors))
                backend.run_batch(fresh.ops)
            st.session_state.ac_flash = [("success", f"AC set ready: {len(fresh.nominees)} players "
                                                     f"({fresh.moved} moved from earlier sets).")]
            st.session_state.ac_clear = True
        except Exception as e:
            st.session_state.ac_flash = [("error", f"Couldn't create the AC set: {e}")]
        load(force=True)
        st.rerun()

    st.divider()
    st.subheader("2. Run the AC set")
    st.caption("Type the winning price, then click the team that won. Players with no buyer: 🚫 Unsold. "
               "Prefer the sheet? Edit the AC set there the usual way and press UPDATE SHEET below.")
    rows = ac_status(a_vals, r_vals, r_forms)
    if not rows:
        st.info("There's no AC set in the sheet yet.")
        return

    css = []
    for code, color in TEAM_COLORS.items():
        fg = "#111" if code == "CSK" else "#fff"
        css.append(f'[class*="st-key-acb_{code}_"] button {{background:{color};color:{fg};border:none;'
                   f'font-weight:700;min-height:2rem;padding:0 .7rem}}'
                   f'[class*="st-key-acb_{code}_"] button:disabled {{opacity:.3}}')
    st.markdown("<style>" + "".join(css) + ".ac-sub{font-size:.8rem;opacity:.7}"
                ".ac-head{font-size:.8rem;font-weight:600;opacity:.6;text-transform:uppercase}</style>",
                unsafe_allow_html=True)

    pending = [r for r in rows if r[0].nominated]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("To auction", len(pending))
    m2.metric("Sold", sum(r[1] == DONE for r in rows))
    m3.metric("Unsold", sum(r[0].unsold for r in rows))
    m4.metric("Sold in sheet, not in squads", sum(r[1] == READY for r in rows))

    hist = st.session_state.setdefault("ac_history", [])
    f1, f2, f3 = st.columns([2, 1, 1.4])
    query = f1.text_input("Find a player", key="ac_search", placeholder="Type a name", label_visibility="collapsed")
    show_done = f2.toggle("Show finished", value=True, key="ac_show_done")
    if hist:
        name, kind, original, team, price = hist[-1]
        label = f"↩️ Undo {name} → {team}" if kind == "sale" else f"↩️ Undo {name} unsold"
        if f3.button(label, width="stretch", key="ac_undo"):
            new = None
            try:
                new = undo_ac(backend, name, kind, original, data=data)
                hist.pop()
                st.session_state.ac_flash = [("info", f"Undone: {name} is back up for auction ({original}).")]
            except Exception as e:
                st.session_state.ac_flash = [("error", f"Undo failed: {e}")]
            if new is not None:
                st.session_state.data = new
            else:
                load(force=True)
            st.rerun()

    widths = [0.35, 2.6, 1.3, 5, 0.9]
    h = st.columns(widths)
    for col, text in zip(h, ["#", "Player", "Price (Cr)", "Teams", ""]):
        col.markdown(f'<span class="ac-head">{text}</span>', unsafe_allow_html=True)

    action = None
    with st.container(height=640, border=False):
        for i, (p, state, code) in enumerate(rows, 1):
            if query and query.lower() not in p.name.lower():
                continue
            if not show_done and not p.nominated:
                continue
            key = norm(p.name)
            c = st.columns(widths, vertical_alignment="center")
            c[0].markdown(f'<span class="ac-sub">{i}</span>', unsafe_allow_html=True)
            info = " · ".join(x for x in (p.country or "country?", f"base {p.base:g}" if p.base is not None else "base?"))
            c[1].markdown(f"**{p.name}**<br><span class='ac-sub'>{info}</span>", unsafe_allow_html=True)
            if p.nominated:
                default = float(p.price) if p.price else float(p.base or 0.3)
                price = c[2].number_input("Price", key=f"acp_{key}", value=default, min_value=0.0, step=0.05,
                                          format="%.2f", label_visibility="collapsed")
                codes = [team_code(t) for t in split_teams(p.team)]
                with c[3].container(horizontal=True, gap="small"):
                    for t in split_teams(p.team):
                        tc = team_code(t)
                        if tc is None:
                            st.markdown(f"`{t}`?")
                            continue
                        s = status.get(tc)
                        why = None
                        if price <= 0:
                            why = "Enter a price first"
                        elif s and s.purse_left is not None and price > s.purse_left + 1e-9:
                            why = f"{tc} only has {fmt_money(s.purse_left)} left"
                        elif s and s.squad_size >= SQUAD_MAX:
                            why = f"{tc} already has {SQUAD_MAX} players"
                        elif p.overseas and s and s.overseas is not None and s.overseas >= OVERSEAS_MAX:
                            why = f"{tc} has no overseas slots left"
                        elif tc in blocks and free_slot(r_vals, blocks[tc]) is None:
                            why = f"No empty row left in the {tc} squad column"
                        if st.button(tc, key=f"acb_{tc}_{key}", disabled=why is not None,
                                     help=why or f"Sold to {TEAM_FULL_NAME[tc]} for {fmt_money(price)}"):
                            action = ("sale", p, price, tc)
                if not any(codes):
                    c[3].markdown("<span class='ac-sub'>No teams listed</span>", unsafe_allow_html=True)
                if c[4].button("🚫", key=f"acu_{key}", help="Unsold: no team bought him"):
                    action = ("unsold", p, None, None)
            else:
                c[2].markdown(fmt_money(p.price) if p.price is not None else "—")
                if state == DONE:
                    c[3].markdown(f"{badge(code)} &nbsp;✅ Sold", unsafe_allow_html=True)
                elif state == READY:
                    c[3].markdown(f"{badge(code)} &nbsp;Sold in the sheet · press **UPDATE SHEET**",
                                  unsafe_allow_html=True)
                elif p.unsold:
                    c[3].markdown("🚫 Unsold")
                else:
                    c[3].markdown(f"<span class='ac-sub'>{state}</span>", unsafe_allow_html=True)

    if action:
        kind, p, price, tc = action
        new = None
        try:
            with st.spinner("Updating the sheet…"):
                if kind == "sale":
                    original, warnings, new = sell_ac(backend, p.name, price, tc, data=data)
                    hist.append((p.name, "sale", original, tc, price))
                    extra = (" " + " ".join(warnings)) if warnings else ""
                    st.session_state.ac_flash = [("success", f"🎉 {p.name} sold to {TEAM_FULL_NAME[tc]} for "
                                                             f"{fmt_money(price)}.{extra}")]
                else:
                    original, new = unsold_ac(backend, p.name, data=data)
                    hist.append((p.name, "unsold", original, None, None))
                    st.session_state.ac_flash = [("info", f"🚫 {p.name} marked unsold.")]
        except Exception as e:
            st.session_state.ac_flash = [("error", f"Not saved: {e}")]
        if new is not None:
            st.session_state.data = new
        else:
            load(force=True)
        st.rerun()

    st.divider()
    st.subheader("3. Ran it in the sheet? Update the squads")
    ready = [r for r in rows if r[1] == READY]
    st.caption("Only needed for sales typed straight into the sheet. Sales made with the team buttons above "
               "are already in the squads.")
    c1, c2, c3 = st.columns([1, 1, 2])
    if backend.url:
        c1.link_button("Open the sheet", backend.url, width="stretch")
    if c2.button("🔄 Refresh from sheet", width="stretch", key="ac_refresh"):
        load(force=True)
        st.rerun()
    if c3.button(f"UPDATE SHEET ({len(ready)})", type="primary", width="stretch", disabled=not ready,
                 key="ac_update"):
        try:
            with st.spinner("Adding sales to the squads…"):
                rep = push_ac(backend)
            msgs = []
            if rep["pushed"]:
                lines = [f"{n} → {c} ({fmt_money(pr)})" + (f" — {w}" if w else "") for n, c, pr, w in rep["pushed"]]
                msgs.append(("success", f"Added {len(rep['pushed'])} to squads: " + "; ".join(lines)))
            if rep["failed"]:
                msgs.append(("error", "Not added: " + "; ".join(f"{n}: {why}" for n, why in rep["failed"])))
            if rep["skipped"]:
                msgs.append(("warning", "Skipped: " + "; ".join(f"{n} ({why})" for n, why in rep["skipped"])))
            st.session_state.ac_flash = msgs or [("info", "Nothing to add.")]
        except Exception as e:
            st.session_state.ac_flash = [("error", f"Update failed: {e}")]
        load(force=True)
        st.rerun()
