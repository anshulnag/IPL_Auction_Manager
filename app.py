from __future__ import annotations

import hmac
import random
import time
from pathlib import Path

import pandas as pd
import streamlit as st

import accelerated
from backends import AppsScriptBackend, LocalBackend, quick_reverse, quick_sale, quick_write
from sheet_logic import (OVERSEAS_MAX, SQUAD_MAX, TEAM_FULL_NAME, TEAMS, UNSOLD_MARK, plan_mark_unsold, find_player,
                         find_summary, find_team_blocks, fmt_money, list_players, norm,
                         plan_reverse, plan_sale, squad, team_status)

st.set_page_config(page_title="IPL Auction Desk", page_icon="🏏", layout="wide")

TEAM_COLORS = {
    "CSK": "#F9CD05", "DC": "#17479E", "GT": "#1B2133", "KKR": "#3A225D", "LSG": "#00A7E1",
    "MI": "#004BA0", "PBKS": "#D71920", "RCB": "#EC1C24", "RR": "#EA1A85", "SRH": "#F26522",
}

st.markdown("""
<style>
.block-container {padding-top: 1.6rem;}
.badge {display:inline-block;padding:2px 10px;border-radius:999px;color:#fff;font-weight:600;font-size:.85rem}
.wheel {font-size:2.1rem;font-weight:800;text-align:center;padding:18px 8px;border-radius:14px;
        background:linear-gradient(135deg,#0b1f4b,#1d3f8f);color:#fff;letter-spacing:.5px}
.wheel small {display:block;font-size:.9rem;font-weight:500;opacity:.8;margin-top:4px}
</style>
""", unsafe_allow_html=True)


def password_gate():
    try:
        password = str(st.secrets.get("app_password", ""))
    except Exception:
        password = ""
    if not password or st.session_state.get("unlocked"):
        return
    st.title("IPL Auction Desk")
    with st.form("unlock"):
        entered = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Unlock", type="primary")
    if submitted:
        if hmac.compare_digest(entered.encode(), password.encode()):
            st.session_state.unlocked = True
            st.rerun()
        st.error("Wrong password.")
    st.stop()


password_gate()


def badge(code: str) -> str:
    fg = "#111" if code == "CSK" else "#fff"
    return f'<span class="badge" style="background:{TEAM_COLORS.get(code, "#555")};color:{fg}">{code}</span>'


def get_backend():
    try:
        cfg = dict(st.secrets["apps_script"]) if "apps_script" in st.secrets else None
    except Exception:
        cfg = None
    if cfg:
        key = (cfg["url"], cfg["token"], cfg.get("auction_tab", ""), cfg.get("roster_tab", ""))
        if st.session_state.get("backend_key") != key or type(st.session_state.get("backend")) is not AppsScriptBackend:
            st.session_state.backend = AppsScriptBackend(cfg["url"], cfg["token"], key[2] or None, key[3] or None)
            st.session_state.backend_key = key
            st.session_state.pop("data", None)
        return st.session_state.backend
    if type(st.session_state.get("demo_backend")) is not LocalBackend:
        st.session_state.demo_backend = LocalBackend(Path(__file__).parent / "sample_data")
    return st.session_state.demo_backend


try:
    backend = get_backend()
except Exception as e:
    st.error(f"Couldn't connect to the Google Sheet: {e}")
    st.stop()


def load(force=False):
    if force or "data" not in st.session_state:
        with st.spinner("Reading the sheet…"):
            st.session_state.data = backend.read()
    return st.session_state.data


def keep(new_data):
    if new_data is not None:
        st.session_state.data = new_data
    else:
        load(force=True)


try:
    data = load()
except Exception as e:
    st.error(f"Couldn't read the sheet: {e}")
    st.info("Check the Apps Script URL and token in your Streamlit secrets, and that the script is deployed "
            "as a web app with 'Execute as: Me' and 'Who has access: Anyone'.")
    st.stop()

a_vals, _ = data["auction"]
r_vals, r_forms = data["roster"]
try:
    _, players = list_players(a_vals)
except ValueError as e:
    st.error(str(e))
    st.stop()
blocks = find_team_blocks(r_vals, r_forms)
summary = find_summary(r_vals)
status = team_status(r_vals, players, blocks, summary)
missing = [c for c in TEAMS if c not in blocks]

st.session_state.setdefault("history", [])
st.session_state.setdefault("flash", None)


MAIN_PAGE, AC_PAGE = "🔨 Main auction", "⚡ Accelerated auction"

with st.sidebar:
    st.markdown("### 🏏 IPL Auction Desk")
    st.caption(backend.label)
    page = st.radio("Page", [MAIN_PAGE, AC_PAGE], key="page", label_visibility="collapsed")
    if st.session_state.get("unlocked") and st.button("🔒 Lock", width="stretch"):
        st.session_state.unlocked = False
        st.rerun()
    if backend.url:
        st.link_button("Open the sheet", backend.url, width="stretch")
    if st.button("🔄 Refresh from sheet", width="stretch"):
        if hasattr(backend, "unpin"):
            backend.unpin()
        load(force=True)
        st.rerun()
    if hasattr(backend, "connect"):
        if backend.switched_elsewhere:
            st.warning("The sheet was switched on another device. Press **Refresh from sheet** to use the new one.")
        if st.session_state.pop("clear_sheet_link", False):
            st.session_state.new_sheet_link = ""
        with st.expander("🔗 Change sheet"):
            link = st.text_input("Google Sheet link", key="new_sheet_link", placeholder="https://docs.google.com/spreadsheets/d/…",
                                 help="The sheet must be shared as Editor with the Google account the Apps Script runs as.")
            if st.button("Connect", type="primary", width="stretch", disabled=not link.strip()):
                problem = None
                try:
                    title, grids = backend.preview(link)
                    _, new_players = list_players(grids["auction"][0])
                    new_blocks = find_team_blocks(*grids["roster"])
                    if not new_players:
                        problem = "The first tab has no players under FULL NAME."
                    elif not new_blocks:
                        problem = ("Couldn't find any team columns on the squads tab (a team name with 'in CR' "
                                   "next to it).")
                except Exception as e:
                    problem = str(e)
                if problem:
                    st.error(f"Not connected: {problem}")
                else:
                    try:
                        title = backend.connect(link)
                    except Exception as e:
                        st.error(f"Not connected: {e}")
                    else:
                        for k in ("data", "player", "team", "price", "reverse_pick", "ac_history"):
                            st.session_state.pop(k, None)
                        st.session_state.clear_sheet_link = True
                        st.session_state.ac_clear = True
                        st.session_state.history = []
                        missing_teams = [c for c in TEAMS if c not in new_blocks]
                        note = f" No squad column for: {', '.join(missing_teams)}." if missing_teams else ""
                        msg = ("success", f"Connected to **{title}**.{note}")
                        if page == AC_PAGE:
                            st.session_state.ac_flash = [msg]
                        else:
                            st.session_state.flash = msg
                        st.rerun()
    if backend.is_demo:
        st.warning("**Demo mode.** Sales go into a local copy of your sample sheet. "
                   "Add your Apps Script URL and token to the Streamlit secrets to write to the real sheet "
                   "(see README).")
        if st.button("Reset demo data", width="stretch"):
            del st.session_state["demo_backend"]
            st.session_state.pop("data", None)
            st.session_state.history = []
            st.rerun()
    if missing:
        st.error("No squad column found for: " + ", ".join(missing))

    st.markdown("#### Purses")
    for code in sorted(TEAMS, key=lambda c: -(status[c].purse_left or 0)):
        s = status[code]
        purse = fmt_money(s.purse_left) if s.purse_left is not None else "—"
        ov = f"{s.overseas}/{OVERSEAS_MAX}" if s.overseas is not None else "—"
        st.markdown(f"{badge(code)} &nbsp;**{purse}** &nbsp;·&nbsp; {s.squad_size}/{SQUAD_MAX} · ✈️ {ov}",
                    unsafe_allow_html=True)


if page == AC_PAGE:
    accelerated.render(backend, data, load, badge)
    st.stop()

st.title("IPL Auction Desk")
sold_n = sum(p.sold for p in players)
unsold_n = sum(p.unsold for p in players)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Players in auction", len(players))
c2.metric("Sold", sold_n)
c3.metric("Unsold", unsold_n)
c4.metric("Still to go", len(players) - sold_n - unsold_n)

if st.session_state.flash:
    kind, msg = st.session_state.flash
    getattr(st, kind)(msg)
    st.session_state.flash = None


by_name = {p.name: p for p in players}


def set_label(p):
    return f"Set {p.set_no} · {p.set_name}" if p.set_no else (p.set_name or "No set")


sets: dict[str, list] = {}
for p in players:
    sets.setdefault(set_label(p), []).append(p)


def on_player_change():
    p = by_name.get(st.session_state.get("player"))
    if p and p.base:
        st.session_state.price = float(p.base)


left, right = st.columns([1, 1.35], gap="large")

with left:
    st.subheader("🎡 Roulette")
    set_names = list(sets)
    first_open = next((s for s in set_names if any(p.available for p in sets[s])), set_names[0] if set_names else None)

    def set_option(s):
        left_n = sum(p.available for p in sets[s])
        un = sum(p.unsold for p in sets[s])
        return f"{s}  ({left_n} left" + (f" · {un} unsold)" if un else ")")

    chosen_set = st.selectbox("Set", set_names, index=set_names.index(first_open) if first_open else 0,
                              format_func=set_option)
    include_unsold = st.checkbox("Include unsold players (re-auction)", value=False)
    pool = [p for p in sets.get(chosen_set, []) if p.available or (include_unsold and p.unsold)]
    wheel = st.empty()
    spin = st.button("Spin the wheel", type="primary", width="stretch", disabled=not pool)
    if spin and pool:
        winner = random.choice(pool)
        names = [p.name for p in pool]
        frames = 22 if len(pool) > 1 else 1
        for i in range(frames):
            n = random.choice(names)
            wheel.markdown(f'<div class="wheel">{n}<small>spinning…</small></div>', unsafe_allow_html=True)
            time.sleep(0.04 + i * 0.012)
        st.session_state.player = winner.name
        if winner.base:
            st.session_state.price = float(winner.base)
    current = by_name.get(st.session_state.get("player"))
    if current:
        info = f"{current.country} · {current.set_name} · base {fmt_money(current.base) if current.base else '—'}"
        wheel.markdown(f'<div class="wheel">{current.name}<small>{info}</small></div>', unsafe_allow_html=True)
    elif not pool:
        wheel.info("No players left to draw in this set.")
    else:
        wheel.markdown(f'<div class="wheel">?<small>{len(pool)} players left in this set</small></div>',
                       unsafe_allow_html=True)


with right:
    st.subheader("🔨 Record a sale")

    def player_label(name):
        p = by_name.get(name)
        if not p:
            return f"{name}  (not in auction list)"
        if p.unsold:
            tag = "  🚫 UNSOLD"
        elif p.nominated:
            tag = f"  ⚡ {p.team}"
        elif p.sold:
            tag = f"  ✅ SOLD → {p.team} {p.price:g}" if p.price is not None else "  ✅ SOLD"
        else:
            tag = ""
        return f"{p.name}  ·  {p.set_name}{tag}"

    unsold_first = ([p.name for p in players if p.available] + [p.name for p in players if p.unsold]
                    + [p.name for p in players if p.sold])
    st.selectbox("Player name", unsold_first, key="player", index=None, placeholder="Type to search…",
                 format_func=player_label, accept_new_options=True, on_change=on_player_change)
    pc1, pc2 = st.columns(2)
    pc1.number_input("Price (₹ Cr)", min_value=0.0, step=0.05, format="%.2f", key="price")

    def team_label(code):
        s = status[code]
        purse = fmt_money(s.purse_left) if s.purse_left is not None else "?"
        return f"{code} · {purse} left"

    pc2.selectbox("Team", list(TEAMS), key="team", index=None, placeholder="Pick the buyer", format_func=team_label)

    player_name = st.session_state.get("player") or ""
    price = st.session_state.get("price") or 0.0
    team = st.session_state.get("team")
    known = find_player(players, player_name) if player_name else None

    overseas = None
    if player_name and not known:
        overseas = st.checkbox("Overseas player", value=False,
                               help="This player isn't in the auction list, so the app can't read their country.")

    preview = None
    if player_name and team and price > 0:
        preview = plan_sale(a_vals, r_vals, r_forms, player_name, price, team, overseas_override=overseas)
        for e in preview.errors:
            st.error(e)
        for w in preview.warnings:
            st.warning(w)
        if not preview.errors:
            s = status[team]
            after = (s.purse_left - price) if s.purse_left is not None else None
            st.markdown(
                f"{badge(team)} &nbsp; buys **{known.name if known else player_name}** for **{fmt_money(price)}**"
                + (f" &nbsp;→&nbsp; purse left **{fmt_money(after)}**" if after is not None else "")
                + f" &nbsp;·&nbsp; squad {s.squad_size + 1}/{SQUAD_MAX}",
                unsafe_allow_html=True,
            )

    b1, b2 = st.columns([2, 1])
    can_mark_unsold = bool(known and known.available)
    if b2.button("🚫 Mark unsold", width="stretch", disabled=not can_mark_unsold,
                 help="No team bought this player. Writes UNSOLD in the TEAM column."):
        new = None
        try:
            plan = plan_mark_unsold(a_vals, known.name)
            if not plan.errors:
                def make(d, name=known.name):
                    lay_, ps_ = list_players(d["auction"][0])
                    p_ = find_player(ps_, name)
                    cells = [("auction", p_.row, c) for c in (lay_.name_col, lay_.team_col)] if p_ else []
                    return plan_mark_unsold(d["auction"][0], name).changes, cells
                new = quick_write(backend, data, make)
        except Exception as e:
            plan = None
            st.session_state.flash = ("error", f"Sheet update failed: {e}")
        if plan is not None:
            if plan.errors:
                st.session_state.flash = ("error", " ".join(plan.errors))
            else:
                st.session_state.history.append((known.name, UNSOLD_MARK, None))
                st.session_state.flash = ("info", f"🚫 {known.name} marked unsold.")
                for k in ("player", "team", "price"):
                    st.session_state.pop(k, None)
        keep(new)
        st.rerun()

    if b1.button("✅ Confirm sale", type="primary", width="stretch",
                 disabled=not (preview and not preview.errors)):
        new = None
        with st.spinner("Writing to the sheet…"):
            try:
                plan, new = quick_sale(backend, data, player_name, price, team, overseas_override=overseas)
            except Exception as e:
                plan = None
                st.session_state.flash = ("error", f"Sheet update failed: {e}")
        if plan is not None:
            if plan.errors:
                st.session_state.flash = ("error", " ".join(plan.errors))
            else:
                name = known.name if known else player_name
                st.session_state.history.append((name, team, price))
                extra = (" " + " ".join(plan.warnings)) if plan.warnings else ""
                st.session_state.flash = ("success", f"🎉 {name} sold to {TEAM_FULL_NAME[team]} for {fmt_money(price)}.{extra}")
                for k in ("player", "team", "price"):
                    st.session_state.pop(k, None)
        keep(new)
        st.rerun()

    if st.session_state.history:
        name, t, pr = st.session_state.history[-1]
        was_unsold = t == UNSOLD_MARK
        undo_label = (f"↩️ Undo: {name} marked unsold" if was_unsold
                      else f"↩️ Undo last sale ({name} → {t}, {pr:g} Cr)")
        if st.button(undo_label, width="stretch"):
            plan, new = quick_reverse(backend, data, name)
            done = (f"Undone: {name} is no longer marked unsold." if was_unsold
                    else f"Reversed: {name} is back in the pool and {t}'s purse was refunded.")
            st.session_state.flash = ("error", " ".join(plan.errors)) if plan.errors else ("info", done)
            if not plan.errors:
                st.session_state.history.pop()
            keep(new)
            st.rerun()

st.divider()


t1, t2, t3, t4 = st.tabs(["🏟️ Teams", "👥 Squads", "📋 Auction list", "↩️ Reverse a sale"])

with t1:
    rows = []
    for code in TEAMS:
        s = status[code]
        rows.append({"Team": f"{code} — {TEAM_FULL_NAME[code]}", "Purse left (Cr)": s.purse_left,
                     "Purse used (Cr)": s.purse_used, "Squad": s.squad_size, "Overseas": s.overseas,
                     "Slots left": SQUAD_MAX - s.squad_size})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                 column_config={"Purse left (Cr)": st.column_config.NumberColumn(format="₹%.2f"),
                                "Purse used (Cr)": st.column_config.NumberColumn(format="₹%.2f")})

with t2:
    code = st.selectbox("Team", list(TEAMS), format_func=lambda c: f"{c} — {TEAM_FULL_NAME[c]}", key="squad_team")
    if code in blocks:
        bought_here = {norm(p.name) for p in players if p.sold}
        df = pd.DataFrame([{"Player": n, "Price (Cr)": pr, "Bought at this auction": "🆕" if norm(n) in bought_here else ""}
                           for _, n, pr in squad(r_vals, blocks[code])])
        s = status[code]
        m1, m2, m3 = st.columns(3)
        m1.metric("Purse left", fmt_money(s.purse_left) if s.purse_left is not None else "—")
        m2.metric("Squad", f"{s.squad_size}/{SQUAD_MAX}")
        m3.metric("Overseas", f"{s.overseas}/{OVERSEAS_MAX}" if s.overseas is not None else "—")
        st.dataframe(df, hide_index=True, width="stretch",
                     column_config={"Price (Cr)": st.column_config.NumberColumn(format="₹%.2f")})
    else:
        st.info("This team's column wasn't found in the roster tab.")

with t3:
    f1, f2 = st.columns([1, 2])
    show = f1.radio("Show", ["All", "Still to go", "Sold", "Unsold"], horizontal=True)
    q = f2.text_input("Search", placeholder="Name, country, set or team")
    shown = {"All": players, "Still to go": [p for p in players if p.available],
             "Sold": [p for p in players if p.sold], "Unsold": [p for p in players if p.unsold]}[show]
    df = pd.DataFrame([{"Set": set_label(p), "Player": p.name, "Country": p.country, "Base (Cr)": p.base,
                        "Price (Cr)": p.price, "Team": p.team} for p in shown],
                      columns=["Set", "Player", "Country", "Base (Cr)", "Price (Cr)", "Team"])
    if q:
        mask = df.apply(lambda r: q.lower() in " ".join(map(str, r.values)).lower(), axis=1)
        df = df[mask]
    st.dataframe(df, hide_index=True, width="stretch", height=420)

with t4:
    st.caption("For a sold player: clears the price and team, removes them from the squad and refunds the purse. "
               "For an unsold player: clears the UNSOLD mark so they're back in the pool.")
    sold_names = [p.name for p in players if p.sold] + [p.name for p in players if p.unsold]
    target = st.selectbox("Sold or unsold player", sold_names, index=None, placeholder="Pick a player",
                          key="reverse_pick", accept_new_options=True,
                          format_func=lambda n: f"{n}  🚫 UNSOLD" if by_name.get(n) and by_name[n].unsold else n)
    if target:
        rp = plan_reverse(a_vals, r_vals, r_forms, target)
        for e in rp.errors:
            st.error(e)
        for w in rp.warnings:
            st.warning(w)
        target_unsold = bool(by_name.get(target) and by_name[target].unsold)
        if st.button("Clear unsold mark" if target_unsold else "Reverse this sale", disabled=bool(rp.errors)):
            plan, new = quick_reverse(backend, data, target)
            st.session_state.flash = (("error", " ".join(plan.errors)) if plan.errors
                                      else ("info", f"Cleared the unsold mark on {target}." if target_unsold
                                                else f"Reversed the sale of {target}."))
            st.session_state.history = [h for h in st.session_state.history if norm(h[0]) != norm(target)]
            st.session_state.pop("reverse_pick", None)
            keep(new)
            st.rerun()
