from __future__ import annotations

import copy
import csv
import json
import re
from pathlib import Path

from sheet_logic import Change, cell, find_player, find_summary, find_team_blocks, list_players, pad

TABS = ("auction", "roster")


def _google_said(r) -> str:
    html = r.text or ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()
    host = re.sub(r"^https?://([^/]+).*$", r"\1", str(getattr(r, "url", "") or ""))
    parts = [f"HTTP {r.status_code}", f"from {host}" if host else "", f"page title: '{title}'" if title else "",
             f"text: '{text[:160]}'" if text else "empty reply"]
    return "Google replied: " + ", ".join(p for p in parts if p) + "."


def _parse_ac(text):
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


class SheetConflict(RuntimeError):
    pass


class OutdatedScript(RuntimeError):
    pass


OUTDATED_MSG = ("The Apps Script in the sheet is an older version. Paste in the new Code.gs, then "
                "Deploy → Manage deployments → Edit → Version: New version → Deploy.")


class AppsScriptBackend:

    def __init__(self, url: str, token: str, auction_tab: str | None = None,
                 roster_tab: str | None = None, timeout: int = 60):
        import requests

        self.session = requests.Session()
        self.script_url = url.strip()
        self.token = token
        self.auction_tab = auction_tab or ""
        self.roster_tab = roster_tab or ""
        self.timeout = timeout
        self.titles = {"auction": "auction tab", "roster": "roster tab"}
        self.label = "Google Sheet (via Apps Script)"
        self.url = None
        self.is_demo = False
        self.sheet_id = None
        self.default_id = None

    def _call(self, action, **payload):
        body = {"token": self.token, "action": action, "auction_tab": self.auction_tab,
                "roster_tab": self.roster_tab, "sheet_id": self.sheet_id or "", **payload}
        r = self.session.post(self.script_url, data=json.dumps(body),
                              headers={"Content-Type": "text/plain;charset=utf-8"}, timeout=self.timeout)
        r.raise_for_status()
        try:
            out = r.json()
        except ValueError:
            raise RuntimeError(
                "The Apps Script didn't send back data. Check you used the web app URL ending in /exec "
                "and that the deployment has 'Who has access: Anyone'. " + _google_said(r)
            ) from None
        if not out.get("ok"):
            raise RuntimeError(out.get("error") or "Apps Script returned an error.")
        return out

    def tab_title(self, tab):
        return self.titles[tab]

    def read(self):
        return self._absorb(self._call("read"))

    def _absorb(self, out):
        self.label = f"Google Sheet · {out.get('title', '')}"
        self.url = out.get("url")
        self.sheet_id = out.get("id") or self.sheet_id
        self.default_id = out.get("default_id") or self.default_id
        return self._grids(out)

    @property
    def switched_elsewhere(self) -> bool:
        return bool(self.sheet_id and self.default_id and self.sheet_id != self.default_id)

    def unpin(self):
        self.sheet_id = None

    def preview(self, link: str):
        out = self._call("read", sheet_id=sheet_id_from(link))
        return out.get("title", ""), self._grids(out)

    def connect(self, link: str):
        try:
            out = self._call("connect", sheet_url=link)
        except RuntimeError as e:
            if "Unknown action" in str(e):
                raise RuntimeError(
                    "The Apps Script in the sheet is an older version. Paste in the new Code.gs, then "
                    "Deploy → Manage deployments → Edit → Version: New version → Deploy."
                ) from None
            raise
        self.sheet_id = self.default_id = out["id"]
        return out.get("title", "")

    def _grids(self, out):
        data = {}
        for tab in TABS:
            t = out["tabs"][tab]
            self.titles[tab] = t["title"]
            vals = [[str(v) for v in row] for row in t["values"]]
            forms = [[str(v) for v in row] for row in t["formulas"]]
            width = max([len(r) for r in vals + forms] + [1])
            vals, forms = pad(vals, width), pad(forms, width)
            forms += [[""] * width for _ in range(len(vals) - len(forms))]
            data[tab] = (vals, forms)
        data["ac"] = _parse_ac(out.get("ac"))
        return data

    def write(self, changes: list[Change]):
        if changes:
            self._call("write", changes=[{"tab": c.tab, "row": c.row, "col": c.col, "value": c.value}
                                         for c in changes])

    def copy_format(self, tab, src_row, dst_row, col, ncols=2):
        self._call("copy_format", tab=tab, src_row=src_row, dst_row=dst_row, col=col, ncols=ncols)

    def run_batch(self, ops: list[dict], read_after: bool = False):
        if not ops and not read_after:
            return None
        try:
            out = self._call("batch", ops=ops, read_after=read_after)
        except RuntimeError as e:
            if "Unknown action" in str(e):
                raise OutdatedScript(OUTDATED_MSG) from None
            if "CONFLICT" in str(e):
                raise SheetConflict(str(e)) from None
            raise
        if read_after and "tabs" in out:
            return self._absorb(out)
        return None


def sheet_id_from(link: str) -> str:
    s = (link or "").strip()
    m = re.search(r"/d/([a-zA-Z0-9_-]{20,})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", s):
        return s
    raise ValueError("That doesn't look like a Google Sheets link. Copy it from the browser's address bar.")


class LocalBackend:

    def __init__(self, folder: str | Path):
        folder = Path(folder)
        self.grids = {}
        for tab in TABS:
            with open(folder / f"{tab}.csv", encoding="utf-8", newline="") as f:
                self.grids[tab] = pad([row for row in csv.reader(f)])
        self.backgrounds = {tab: {} for tab in TABS}
        self.ac_text = None
        self.label = "Demo copy (nothing is written to Google)"
        self.url = None
        self.is_demo = True

    def tab_title(self, tab):
        return {"auction": "Sheet", "roster": "ROSTER"}[tab]

    def read(self):
        data = {t: (copy.deepcopy(g), copy.deepcopy(g)) for t, g in self.grids.items()}
        data["ac"] = _parse_ac(self.ac_text)
        return data

    def _ensure(self, tab, r, c):
        g = self.grids[tab]
        while len(g) <= r:
            g.append([""] * len(g[0]))
        if c >= len(g[0]):
            for row in g:
                row.extend([""] * (c + 1 - len(row)))

    def write(self, changes):
        for ch in changes:
            self._ensure(ch.tab, ch.row, ch.col)
            v = ch.value
            if isinstance(v, float):
                v = f"{v:.2f}".rstrip("0").rstrip(".")
            self.grids[ch.tab][ch.row][ch.col] = str(v)

    def copy_format(self, *a, **k):
        pass

    def delete_rows(self, tab, rows):
        for r in sorted(set(rows), reverse=True):
            del self.grids[tab][r]
            self.backgrounds[tab] = {(rr - (rr > r), c): v for (rr, c), v in self.backgrounds[tab].items() if rr != r}

    def set_rows(self, tab, row, values, col=0):
        for i, vals in enumerate(values):
            for j, v in enumerate(vals):
                self._ensure(tab, row + i, col + j)
                if isinstance(v, float):
                    v = f"{v:.2f}".rstrip("0").rstrip(".")
                self.grids[tab][row + i][col + j] = "" if v is None else str(v)

    def set_backgrounds(self, tab, ranges):
        for g in ranges:
            for r in range(g["row"], g["row"] + g.get("nrows", 1)):
                for c in range(g["col"], g["col"] + g.get("ncols", 1)):
                    if g.get("color"):
                        self.backgrounds[tab][(r, c)] = g["color"]
                    else:
                        self.backgrounds[tab].pop((r, c), None)

    def run_batch(self, ops: list[dict], read_after: bool = False):
        for op in ops:
            if op["action"] != "expect":
                continue
            for c in op["cells"]:
                g = self.grids[c["tab"]]
                now = g[c["row"]][c["col"]] if c["row"] < len(g) and c["col"] < len(g[c["row"]]) else ""
                if str(now).strip() != str(c["value"] if c["value"] is not None else "").strip():
                    raise SheetConflict("CONFLICT: the sheet was changed by someone else.")
        for op in ops:
            a = op["action"]
            if a == "expect":
                continue
            if a == "ac_put":
                self.ac_text = op.get("data") or None
            elif a == "write":
                self.write([Change(c["tab"], c["row"], c["col"], c["value"]) for c in op["changes"]])
            elif a == "copy_format":
                pass
            elif a == "delete_rows":
                self.delete_rows(op["tab"], op["rows"])
            elif a == "set_rows":
                self.set_rows(op["tab"], op["row"], op["values"], op.get("col", 0))
            elif a == "set_backgrounds":
                self.set_backgrounds(op["tab"], op["ranges"])
            else:
                raise RuntimeError(f"Unknown action '{a}'.")
        return self.read() if read_after else None


def record_sale(backend, player, price, team, *, dry_run=False, **opts):
    from sheet_logic import plan_sale

    data = backend.read()
    a_vals, _ = data["auction"]
    r_vals, r_forms = data["roster"]
    plan = plan_sale(a_vals, r_vals, r_forms, player, price, team, **opts)
    if plan.errors or dry_run:
        return plan
    backend.write(plan.changes)
    if plan.format_from:
        try:
            backend.copy_format("roster", *plan.format_from)
        except Exception:
            pass
    return plan


def reverse_sale(backend, player, *, dry_run=False):
    from sheet_logic import plan_reverse

    data = backend.read()
    plan = plan_reverse(data["auction"][0], data["roster"][0], data["roster"][1], player)
    if not plan.errors and not dry_run:
        backend.write(plan.changes)
    return plan


def _guards(data, changes, extra=()):
    grids = {tab: data[tab][0] for tab in TABS}
    keys = {(c.tab, c.row, c.col) for c in changes} | set(extra)
    return [{"tab": t, "row": r, "col": c, "value": cell(grids[t], r, c)} for t, r, c in sorted(keys)]


def change_ops(changes, format_from=None):
    ops = [{"action": "write", "changes": [{"tab": c.tab, "row": c.row, "col": c.col, "value": c.value}
                                           for c in changes]}]
    if format_from:
        src, dst, col = format_from
        ops.append({"action": "copy_format", "tab": "roster", "src_row": src, "dst_row": dst, "col": col, "ncols": 2})
    return ops


def apply_changes(backend, data, changes, extra=(), format_from=None, extra_ops=()):
    ops = [{"action": "expect", "cells": _guards(data, changes, extra)}]
    ops += change_ops(changes, format_from) + list(extra_ops)
    return backend.run_batch(ops, read_after=True)


def _sale_guard_cells(data, player, code):
    a_vals = data["auction"][0]
    r_vals, r_forms = data["roster"]
    lay, players = list_players(a_vals)
    cells = []
    p = find_player(players, player)
    if p is not None:
        cells += [("auction", p.row, lay.name_col), ("auction", p.row, lay.team_col), ("auction", p.row, lay.price_col)]
    b = find_team_blocks(r_vals, r_forms).get(code)
    if b and b.purse_cell:
        cells.append(("roster", *b.purse_cell))
    s = find_summary(r_vals).get(code)
    if s:
        cells += [("roster", s.row, c) for c in s.cols.values()]
    return cells


def quick_sale(backend, data, player, price, team, **opts):
    from sheet_logic import plan_sale

    if data is not None:
        a_vals = data["auction"][0]
        r_vals, r_forms = data["roster"]
        plan = plan_sale(a_vals, r_vals, r_forms, player, price, team, **opts)
        if not plan.errors:
            try:
                new = apply_changes(backend, data, plan.changes, _sale_guard_cells(data, player, team),
                                    plan.format_from)
                return plan, new
            except (SheetConflict, OutdatedScript):
                pass
    return record_sale(backend, player, price, team, **opts), None


def quick_reverse(backend, data, player, restore_team=None):
    from sheet_logic import plan_reverse

    def finish(plan, d):
        if restore_team is None or plan.errors:
            return plan
        lay, players = list_players(d["auction"][0])
        p = find_player(players, player)
        if p is not None:
            backend.write([Change("auction", p.row, lay.team_col, restore_team),
                           Change("auction", p.row, lay.price_col, "")])
        return plan

    if data is not None:
        plan = plan_reverse(data["auction"][0], data["roster"][0], data["roster"][1], player)
        if not plan.errors:
            changes = list(plan.changes)
            if restore_team is not None:
                lay, players = list_players(data["auction"][0])
                p = find_player(players, player)
                if p is not None:
                    changes = [c for c in changes if not (c.tab == "auction" and c.row == p.row)]
                    changes += [Change("auction", p.row, lay.team_col, restore_team),
                                Change("auction", p.row, lay.price_col, "")]
            try:
                return plan, apply_changes(backend, data, changes)
            except (SheetConflict, OutdatedScript):
                pass
    plan = reverse_sale(backend, player)
    return finish(plan, backend.read()), None


def quick_write(backend, data, make_changes):
    if data is not None:
        changes, extra = make_changes(data)
        if not changes:
            return None
        try:
            return apply_changes(backend, data, changes, extra)
        except (SheetConflict, OutdatedScript):
            pass
    changes, _ = make_changes(backend.read())
    if changes:
        backend.write(changes)
    return None
