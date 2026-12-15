"""Movicon (11 / NExT) export.

Package contents:
  screens/*.movscr       native Movicon 11 screens built from your own Movicon symbols
                         (copy into the project's 'Screens' folder, or Resources > Import)
  screens/*.svg          each screen as one SVG with your Movicon library icons inside
                         (Movicon 11: insert as Image / Symbol; NExT: Import > SVG)
  symbols/*.svg          the library icons used, one per type, to build animated symbols
  tags/Movicon_Tags.csv  variables used by the screens (RealTime DB > Import)
  layout/*.json          object positions, sizes, labels and tag links (for scripting / checks)
  README.txt
"""
from __future__ import annotations

import io
import json
import zipfile

from pidora.core.models.screen import Screen
from pidora.export.common import IconSet, object_tag, safe_name, screen_svg, write_text
from pidora.export.movscr import build_movscr, var_name, variables
from pidora.library.symbol_map import SymbolMap


def build_package(screens: list[Screen], drawing: str, smap: SymbolMap | None = None) -> bytes:
    smap = smap or SymbolMap()
    icons = IconSet(smap, "movicon")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, s in enumerate(screens):
            base = f"{i + 1:02d}_{safe_name(s.name)}"
            z.writestr(f"screens/{base}.movscr", build_movscr(s).encode("latin-1", errors="replace"))
            write_text(z, f"screens/{base}.svg", screen_svg(s, icons))
            layout = {
                "name": s.name, "width": s.width, "height": s.height, "background": s.background,
                "objects": [{"name": object_tag(o), "kind": o.kind, "type": o.symbol_id, "label": o.label,
                             "x": round(o.x), "y": round(o.y), "width": round(o.width), "height": round(o.height),
                             "rotation": o.rotation, "unit": o.unit,
                             "symbol_file": (icons.get(o.symbol_id, o.rotation if o.kind == "valve" else 0).name
                                             if o.kind != "display" and icons.get(o.symbol_id) else None),
                             "variable": var_name(o)} for o in s.objects],
                "pipes": [[[round(x), round(y)] for x, y in p.points] for p in s.pipes],
                "texts": [{"text": t.text, "x": round(t.x), "y": round(t.y), "kind": t.kind} for t in s.texts],
            }
            write_text(z, f"layout/{base}.json", json.dumps(layout, indent=1, ensure_ascii=False))
        for ic in icons.files.values():
            write_text(z, f"symbols/{ic.name}", ic.svg)
        tags = variables(screens)
        rows = ["Name,Type,Area,Description,Group"]
        rows += [f'{n},{t},Internal,"{d}",PIDORA' for n, t, d in tags]
        z.writestr("tags/Movicon_Tags.csv", ("\r\n".join(rows)).encode("utf-8-sig"))
        write_text(z, "README.txt", README.format(drawing=drawing, n=len(screens), icons=len(icons.files), tags=len(tags)))
    return buf.getvalue()


README = """PIDORA export for Movicon 11 / Movicon.NExT
Drawing: {drawing}
Screens: {n}   Icons: {icons}   Tags: {tags}

1. Tags      Real Time DB > Variables > Import... > tags/Movicon_Tags.csv
             (Bit = digital, Float = analog; Area Internal until you map them to the PLC)
2. Screens   Movicon 11: close the project, copy screens/NN_*.movscr into the project's
             Resources folder (next to your other .movscr files), open the project and
             add it to the Screens resource (or use Resources > Import).
             The screens use your own symbols: 3-D valves coloured by ACMD_<tag>,
             control valves by SCVOUT_<tag>, pumps by <tag>_ACMD, values PV_<tag>.
             Other versions (Movicon.NExT): Graphics > Import > SVG > screens/NN_*.svg
3. Symbols   symbols/*.svg are your Movicon library icons used on the screens;
             add them to the Symbols Library to animate valves / pumps with the tags.
             layout/*.json lists every object with position, size, icon file and tag.
"""
