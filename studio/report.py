"""Printable validation report for one drawing: P&ID vs screens vs MIL, pipe connectivity, layout clashes,
HMI bindings, I/O and the control logic. Opened in the browser and printed to PDF (Ctrl+P)."""
from __future__ import annotations

import datetime as dt
import html
import math

from pidora.core.models.screen import Screen
from pidora.layout.declutter import _hit, display_box, equip_box, valve_box
from pidora.layout.tidy import _box, connect_loose_ends, tidy_pipes
from studio import db
from studio.engineering import alarms, io_list, plant
from studio.plc import logic_doc


def _on_seg(pt, a, b, tol=3.5):
    (x, y), (ax, ay), (bx, by) = pt, a, b
    if abs(ay - by) < 1:
        return abs(y - ay) <= tol and min(ax, bx) - tol <= x <= max(ax, bx) + tol
    if abs(ax - bx) < 1:
        return abs(x - ax) <= tol and min(ay, by) - tol <= y <= max(ay, by) + tol
    return False


def loose_ends(s: Screen) -> tuple[int, list[tuple[int, int]]]:
    """Pipe ends (after the same tidy-up the exports use) that touch nothing."""
    pipes = connect_loose_ends(s, tidy_pipes(s, s.pipes))
    valves = [(o.x + o.width / 2, o.y + o.height / 2, max(o.width, o.height)) for o in s.objects if o.kind == "valve"]
    eqs = [_box(o) for o in s.objects if o.kind == "equipment"]
    disp = [(o.x, o.y, o.x + o.width, o.y + o.height) for o in s.objects if o.kind == "display"]
    texts = [(t.x, t.y) for t in s.texts]
    segs = [(i, a, b) for i, p in enumerate(pipes) for a, b in zip(p.points, p.points[1:])]
    out, n = [], 0
    for i, p in enumerate(pipes):
        for pt in (p.points[0], p.points[-1]):
            n += 1
            ok = any(math.dist(pt, (cx, cy)) <= r * 0.9 for cx, cy, r in valves)
            ok = ok or any(x0 - 6 <= pt[0] <= x1 + 6 and y0 - 6 <= pt[1] <= y1 + 6 for x0, y0, x1, y1 in eqs)
            ok = ok or any(j != i and _on_seg(pt, a, b) for j, a, b in segs)
            ok = ok or any(x0 - 10 <= pt[0] <= x1 + 10 and y0 - 10 <= pt[1] <= y1 + 10 for x0, y0, x1, y1 in disp)
            ok = ok or any(abs(pt[1] - (y - 5)) < 22 and abs(pt[0] - x) < 90 for x, y in texts)
            if not ok:
                out.append((round(pt[0]), round(pt[1])))
    return n, out


def clashes(s: Screen) -> list[str]:
    """Value boxes that overlap each other, a valve or an equipment body."""
    disp = [o for o in s.objects if o.kind == "display"]
    others = [(o.label, valve_box(o)) for o in s.objects if o.kind == "valve"]
    others += [(o.label, equip_box(o)) for o in s.objects if o.kind == "equipment"]
    out = []
    for i, a in enumerate(disp):
        ba = display_box(a)
        for b in disp[i + 1:]:
            if _hit(ba, display_box(b)) > 0:
                out.append(f"{a.label} overlaps {b.label}")
        for lb, bb in others:
            if _hit(ba, bb) > 0:
                out.append(f"{a.label} overlaps {lb}")
    return out


APPROVED = '<span class="b ok">approved</span>'
DRAFT = '<span class="b warn">draft</span>'


def _e(v) -> str:
    return html.escape(str(v if v is not None else ""))


def _badge(ok: bool, warn: bool = False) -> str:
    return ('<span class="b ok">PASS</span>' if ok else
            '<span class="b warn">CHECK</span>' if warn else '<span class="b bad">FAIL</span>')


def build(drawing_id: str) -> str:
    d = db.col("drawings").find_one({"_id": drawing_id}) or {}
    proj = db.col("projects").find_one({"_id": d.get("project_id")}) or {}
    model = plant(drawing_id)
    logic = logic_doc(drawing_id)
    io = io_list(model)
    al = alarms(model)
    devs = {v["tag"]: v for v in model["devices"]}
    mil = d.get("mil_check") or {}
    rows_scr, findings = [], []

    for sd in db.col("screens").find({"drawing_id": drawing_id}).sort("index", 1):
        s = Screen.model_validate(sd["data"])
        n, loose = loose_ends(s)
        cl = clashes(s)
        bound = [o for o in s.objects if o.kind in ("valve", "display") and o.label]
        unbound = [o.label or "?" for o in s.objects if o.kind in ("valve", "display") and not o.label]
        rows_scr.append((sd["name"], len([o for o in s.objects if o.kind == "equipment"]),
                         len([o for o in s.objects if o.kind == "valve"]), len([o for o in s.objects if o.kind == "display"]),
                         len(s.pipes), n, loose, cl, len(bound), unbound))
        if loose:
            findings.append(("CHECK", sd["name"], f"{len(loose)} pipe end(s) not connected: "
                             + ", ".join(f"({x},{y})" for x, y in loose[:8])))
        for c in cl[:10]:
            findings.append(("CHECK", sd["name"], c))
        for u in unbound:
            findings.append(("FAIL", sd["name"], f"object without a tag ({u}) – it cannot be bound to the PLC"))

    for v in model["devices"]:
        if v["kind"] == "transmitter" and v.get("range_from") != "MIL":
            findings.append(("CHECK", v["screen"], f"{v['tag']}: range {v['lo']:g}..{v['hi']:g} {v.get('unit', '')} is a default – confirm it"))
        if v["kind"] != "manual_valve" and not v.get("service"):
            findings.append(("CHECK", v["screen"], f"{v['tag']}: no service description (not in the MIL)"))
    for k in mil.get("mil_only", []):
        findings.append(("FAIL", "MIL", f"{k} is in the MIL but not on the P&ID / screens"))
    for k in mil.get("pid_only", []):
        findings.append(("CHECK", "P&ID", f"{k} is on the P&ID but not in the MIL"))
    for il in logic.get("interlocks", []):
        for t in [c.get("tag") for c in il["causes"] if c.get("tag")] + [e["tag"] for e in il["effects"]]:
            if t not in devs:
                findings.append(("FAIL", "Logic", f"interlock {il['id']} uses {t}, which is not on any screen"))
    for lp in logic.get("loops", []):
        if lp["pv"] not in devs:
            findings.append(("FAIL", "Logic", f"loop {lp['id']}: transmitter {lp['pv']} not found"))

    io_cnt = {k: sum(1 for r in io if r["io"] == k) for k in ("DI", "DO", "AI", "AO")}
    kinds = {}
    for v in model["devices"]:
        kinds[v["kind"]] = kinds.get(v["kind"], 0) + 1
    ils, sqs = logic.get("interlocks", []), logic.get("sequences", [])
    total_loose = sum(len(r[6]) for r in rows_scr)
    total_ends = sum(r[5] for r in rows_scr) or 1
    fails = sum(1 for f in findings if f[0] == "FAIL")

    scr_rows = "".join(
        f"<tr><td>{_e(r[0])}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td><td>{r[4]}</td>"
        f"<td>{r[5] - len(r[6])}/{r[5]} {_badge(not r[6], len(r[6]) <= 3)}</td>"
        f"<td>{len(r[7])} {_badge(not r[7], True)}</td><td>{r[8]} {_badge(not r[9])}</td></tr>" for r in rows_scr)
    find_rows = "".join(f"<tr><td>{_badge(False, f[0] == 'CHECK')}</td><td>{_e(f[1])}</td><td>{_e(f[2])}</td></tr>"
                        for f in sorted(findings, key=lambda f: (f[0] != "FAIL", f[1])))
    loop_rows = "".join(f"<tr><td>{_e(lp['id'])}</td><td>{_e(lp['cv'])}</td><td>{_e(lp['pv'])}</td>"
                        f"<td>{lp['sp']:g} {_e(lp.get('unit'))}</td><td>{lp['kp']:g} / {lp['ti']:g} s</td>"
                        f"<td>{'direct' if lp['direct'] else 'reverse'}</td></tr>" for lp in logic.get("loops", []))
    il_rows = "".join(
        f"<tr><td>{_e(il['id'])}</td><td>{_e(il['description'])}</td>"
        f"<td>{_e(', '.join('E-STOP' if c['kind'] == 'estop' else (c.get('tag') or '') + ' ' + c['kind'] for c in il['causes']))}</td>"
        f"<td>{_e(', '.join(e['action'] + ' ' + e['tag'] for e in il['effects']))}</td>"
        f"<td>{APPROVED if il.get('approved') else DRAFT}</td></tr>"
        for il in ils)
    sq_rows = "".join(
        f"<tr><td>{_e(s['name'])}</td><td>{_e(s['description'])}</td><td>{len(s['steps'])}</td>"
        f"<td>{APPROVED if s.get('approved') else DRAFT}</td></tr>"
        for s in sqs)

    def card(n, label):
        return f'<div class="k"><b>{n}</b><span>{label}</span></div>'

    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Validation report – {_e(model['title'])}</title>
<style>
body{{font:13px/1.45 Segoe UI,Arial,sans-serif;color:#1f2937;margin:28px auto;max-width:1100px;padding:0 20px}}
h1{{font-size:22px;margin:0}} h2{{font-size:16px;margin:26px 0 8px;border-bottom:2px solid #e5e7eb;padding-bottom:4px}}
.sub{{color:#6b7280}} table{{border-collapse:collapse;width:100%;margin:6px 0}}
th,td{{border:1px solid #e5e7eb;padding:4px 7px;text-align:left;vertical-align:top}} th{{background:#f3f4f6}}
.b{{display:inline-block;padding:0 6px;border-radius:4px;font-size:11px;font-weight:700}}
.ok{{background:#dcfce7;color:#166534}} .warn{{background:#fef3c7;color:#92400e}} .bad{{background:#fee2e2;color:#991b1b}}
.kp{{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}} .k{{border:1px solid #e5e7eb;border-radius:8px;padding:6px 12px;min-width:105px}}
.k b{{display:block;font-size:20px}} .k span{{color:#6b7280;font-size:11px}}
.note{{background:#fffbeb;border:1px solid #fde68a;padding:8px 12px;border-radius:8px}}
@media print{{.noprint{{display:none}} body{{margin:0}}}}
</style></head><body>
<button class="noprint" onclick="print()" style="float:right;padding:6px 14px">Print / save as PDF</button>
<h1>Validation report – {_e(model['title'])}</h1>
<div class="sub">Project: {_e(proj.get('name', ''))} · generated by PIDORA Studio {dt.datetime.now():%d %b %Y %H:%M}</div>
<div class="kp">
{card(len(rows_scr), 'screens')}{card(len(model['equipment']), 'equipment')}{card(len(model['devices']), 'devices')}
{card(sum(io_cnt.values()), 'I/O · ' + ' '.join(f'{v} {k}' for k, v in io_cnt.items()))}{card(len(al), 'alarms')}
{card(f'{100 * (total_ends - total_loose) / total_ends:.0f}%', 'pipe ends connected')}
{card(len(logic.get('loops', [])), 'control loops')}{card(f"{sum(1 for i in ils if i.get('approved'))}/{len(ils)}", 'interlocks approved')}
{card(f"{sum(1 for s in sqs if s.get('approved'))}/{len(sqs)}", 'sequences approved')}
{card(fails, 'findings to fix')}
</div>
<h2>1. Screens</h2>
<table><tr><th>Screen</th><th>Equipment</th><th>Valves</th><th>Values</th><th>Pipes</th><th>Pipe ends connected</th><th>Overlaps</th><th>Tagged objects</th></tr>{scr_rows}</table>
<h2>2. P&amp;ID vs MIL</h2>
{('<p>No MIL was uploaded with this drawing – ranges and services use defaults.</p>' if not mil or 'matched' not in mil else
  f"<p>{len(mil.get('matched', []))} instruments match · {_badge(not mil.get('mil_only'))} {len(mil.get('mil_only', []))} only in the MIL · "
  f"{_badge(not mil.get('pid_only'), True)} {len(mil.get('pid_only', []))} only on the P&amp;ID</p>")}
<h2>3. Devices</h2>
<p>{' · '.join(f'{v} {k.replace("_", " ")}' for k, v in sorted(kinds.items()))}</p>
<h2>4. Control loops</h2>
<table><tr><th>Loop</th><th>Valve</th><th>Measured by</th><th>Setpoint</th><th>Kp / Ti</th><th>Action</th></tr>{loop_rows or '<tr><td colspan=6>none</td></tr>'}</table>
<h2>5. Interlocks (cause &amp; effect)</h2>
<table><tr><th>ID</th><th>Reason</th><th>Cause</th><th>Effect</th><th>Status</th></tr>{il_rows or '<tr><td colspan=5>none yet</td></tr>'}</table>
<h2>6. Sequences</h2>
<table><tr><th>Sequence</th><th>Description</th><th>Steps</th><th>Status</th></tr>{sq_rows or '<tr><td colspan=4>none yet</td></tr>'}</table>
<h2>7. Findings ({len(findings)})</h2>
<table><tr><th style="width:70px">Result</th><th style="width:150px">Where</th><th>Finding</th></tr>{find_rows or '<tr><td colspan=3>No findings.</td></tr>'}</table>
<p class="note">The generated screens, lists and PLC code are engineering drafts. Review, simulate and test them (FAT/SAT) before use. Interlocks here are basic process control, not safety instrumented functions.</p>
</body></html>"""
