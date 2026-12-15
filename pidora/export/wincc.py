"""WinCC V7.5 / V8 (Graphics Designer) export.

WinCC pictures (.PDL) are a closed binary format, so PIDORA writes what WinCC itself can turn
into a .PDL: a VBA module for Graphics Designer that draws every object of the screen into the
open picture (native pipes, I/O fields with tag links, texts, and the library icons as graphic
objects). Package contents:

  PIDORA_Screens.bas          VBA module: one Sub per screen + Build_All
  GraCS/*.svg (+ .png)        the library icons used (copy into <project>/GraCS)
  tags/WinCC_Tags.csv         internal tags used by the screens (paste into Tag Management)
  preview/*.svg               each screen as SVG (reference / documentation)
  README.txt
"""
from __future__ import annotations

import io
import zipfile

from pidora.core.models.screen import Screen
from pidora.export.common import (PIPE_BODY, PIPE_EDGE, IconSet, display_geometry, instrument_code, object_tag, valve_shapes,
                                  safe_name, screen_svg, svg_to_png, tags_for, write_text)
from pidora.library.symbol_map import SymbolMap


def _s(v: str) -> str:
    return '"' + (v or "").replace('"', '""') + '"'


def _n(v: float) -> str:
    return str(int(round(v)))


def _rgb(c) -> str:
    return f"RGB({c[0]}, {c[1]}, {c[2]})"


def _hex_rgb(h: str) -> str:
    h = h.lstrip("#")
    return f"RGB({int(h[0:2], 16)}, {int(h[2:4], 16)}, {int(h[4:6], 16)})" if len(h) == 6 else "RGB(217, 217, 217)"


HEADER = '''Attribute VB_Name = "PIDORA_Screens"
' ----------------------------------------------------------------------------
'  PIDORA -> WinCC Graphics Designer
'  1. Copy the files of the GraCS folder into your WinCC project's GraCS folder.
'  2. Graphics Designer: File > New (empty picture), keep it open.
'  3. Tools > Macros > Visual Basic Editor, File > Import File... this .bas file.
'  4. Run the Sub of the screen (e.g. Build_Screen_1) with the picture active.
'  5. Save the picture (File > Save As ... .PDL).
'  Re-running a Sub replaces the PIDORA objects of the active picture.
' ----------------------------------------------------------------------------
Option Explicit

Private Function NewObj(ByVal nm As String, ByVal typ As String) As HMIObject
    On Error Resume Next
    ActiveDocument.HMIObjects(nm).Delete
    Err.Clear
    On Error GoTo 0
    Set NewObj = ActiveDocument.HMIObjects.AddHMIObject(nm, typ)
End Function

Private Sub Pipe(ByVal nm As String, ByVal x1 As Long, ByVal y1 As Long, ByVal x2 As Long, ByVal y2 As Long, ByVal w As Long)
    Dim o As HMIObject, i As Integer
    ' dark edge, then the light pipe body on top = 3D pipe look
    For i = 0 To 1
        Set o = NewObj(nm & IIf(i = 0, "_e", ""), "HMIPolyLine")
        o.PointCount = 2
        o.Index = 1: o.ActualPointLeft = x1: o.ActualPointTop = y1
        o.Index = 2: o.ActualPointLeft = x2: o.ActualPointTop = y2
        o.BorderWidth = IIf(i = 0, w + 2, w)
        o.BorderColor = IIf(i = 0, EDGE_COLOR, BODY_COLOR)
        o.Layer = 1
    Next i
End Sub

Private Sub Icon(ByVal nm As String, ByVal pic As String, ByVal x As Long, ByVal y As Long, ByVal w As Long, ByVal h As Long)
    Dim o As HMIObject
    Set o = NewObj(nm, "HMIGraphicView")
    o.Left = x: o.Top = y: o.Width = w: o.Height = h
    On Error Resume Next
    o.PicReferenced = True
    o.PictureName = pic
    o.PicUseTransColor = False
    o.BorderWidth = 0
    o.FillStyle = 65536          ' transparent background
    o.Layer = 2
    On Error GoTo 0
End Sub

Private Sub Shape(ByVal nm As String, ByVal pts As String, ByVal closed As Boolean, ByVal fill As Long, ByVal edge As Long)
    ' pts = "x1,y1;x2,y2;..."  (screen pixels)
    Dim o As HMIObject, p() As String, xy() As String, i As Integer
    p = Split(pts, ";")
    Set o = NewObj(nm, IIf(closed, "HMIPolygon", "HMIPolyLine"))
    o.PointCount = UBound(p) + 1
    For i = 0 To UBound(p)
        xy = Split(p(i), ",")
        o.Index = i + 1: o.ActualPointLeft = CLng(xy(0)): o.ActualPointTop = CLng(xy(1))
    Next i
    On Error Resume Next
    o.BorderColor = edge
    o.BorderWidth = IIf(closed, 1, 2)
    If closed Then o.BackColor = fill
    o.Layer = 2
    On Error GoTo 0
End Sub

Private Sub Txt(ByVal nm As String, ByVal s As String, ByVal x As Long, ByVal y As Long, ByVal w As Long, ByVal h As Long, _
                ByVal size As Integer, ByVal bold As Boolean, ByVal color As Long, ByVal align As Integer)
    Dim o As HMIObject
    Set o = NewObj(nm, "HMIStaticText")
    o.Left = x: o.Top = y: o.Width = w: o.Height = h
    o.Text = s
    On Error Resume Next
    o.FontSize = size
    o.FontBold = bold
    o.ForeColor = color
    o.AlignmentLeft = align      ' 0 left, 1 centre, 2 right
    o.AlignmentTop = 1
    o.BorderWidth = 0
    o.FillStyle = 65536
    o.Layer = 3
    On Error GoTo 0
End Sub

Private Sub Instrument(ByVal nm As String, ByVal code As String, ByVal num As String, ByVal tagName As String, ByVal unitText As String, _
                       ByVal cx As Long, ByVal cy As Long, ByVal r As Long, ByVal fx As Long, ByVal fy As Long, ByVal fw As Long, ByVal fh As Long)
    Dim o As HMIObject
    Set o = NewObj(nm & "_b", "HMICircle")
    o.Left = cx - r: o.Top = cy - r: o.Radius = r
    On Error Resume Next
    o.BackColor = RGB(255, 255, 255): o.BorderColor = RGB(48, 54, 61): o.BorderWidth = 1
    o.Layer = 3
    On Error GoTo 0
    Txt nm & "_c", code, cx - r, cy - r + 1, 2 * r, r, 7, True, RGB(0, 0, 0), 1
    Txt nm & "_n", num, cx - r, cy, 2 * r, r - 1, 6, False, RGB(0, 0, 0), 1
    Set o = NewObj(nm & "_v", "HMIIOField")
    o.Left = fx: o.Top = fy: o.Width = fw: o.Height = fh
    On Error Resume Next
    o.BoxType = 0                ' output
    o.OutputFormat = "0.0"
    o.FontSize = 11: o.FontBold = True
    o.AlignmentLeft = 2
    o.BackColor = RGB(255, 255, 255)
    o.Layer = 3
    o.OutputValue.CreateDynamic hmiDynamicCreationTypeVariableDirect, tagName
    On Error GoTo 0
    If unitText <> "" Then Txt nm & "_u", unitText, fx + fw + 3, fy, 40, fh, 9, False, RGB(0, 0, 0), 0
End Sub

'''


def _screen_sub(i: int, sc: Screen, icons: IconSet) -> str:
    L: list[str] = [f"' {sc.name}", f"Public Sub Build_Screen_{i + 1}()",
                    f"    ActiveDocument.Width = {sc.width}", f"    ActiveDocument.Height = {sc.height}",
                    "    On Error Resume Next",
                    f"    ActiveDocument.BackColor = {_hex_rgb(sc.background)}",
                    "    On Error GoTo 0"]
    w = max(6, int(round(sc.pipe_width * 2.2)))
    k = 0
    from pidora.layout.tidy import tidy_pipes
    for p in tidy_pipes(sc, sc.pipes):
        for (x1, y1), (x2, y2) in zip(p.points, p.points[1:]):
            k += 1
            L.append(f"    Pipe \"PIPE_{k}\", {_n(x1)}, {_n(y1)}, {_n(x2)}, {_n(y2)}, {w}")
    for ob in sc.objects:
        nm = safe_name(object_tag(ob), 28) + "_" + ob.id[:4]
        if ob.kind == "display":
            g = display_geometry(ob)
            code, num = instrument_code(ob)
            L.append(f"    Instrument {_s(nm)}, {_s(code)}, {_s(num)}, {_s(object_tag(ob))}, {_s(ob.unit or '')}, "
                     f"{_n(g['bx'])}, {_n(g['by'])}, {_n(g['r'])}, {_n(g['fx'])}, {_n(g['fy'])}, {_n(g['fw'])}, {_n(g['fh'])}")
            L.append(f"    Txt {_s(nm + '_t')}, {_s(ob.label or '')}, {_n(ob.x)}, {_n(ob.y - 14)}, 160, 13, 8, False, RGB(0, 0, 0), 0")
            continue
        if ob.kind == "valve":    # native WinCC shapes: can be animated with the valve tags
            for j, (kd, pts, fill, stroke) in enumerate(valve_shapes(ob)):
                pp = ";".join(f"{_n(px)},{_n(py)}" for px, py in pts)
                L.append(f"    Shape {_s(f'{nm}_{j}')}, {_s(pp)}, {'True' if kd == 'poly' else 'False'}, "
                         f"{_hex_rgb(fill) if fill != 'none' else 'RGB(0, 0, 0)'}, {_hex_rgb(stroke)}")
            ic = None
        else:
            from pidora.export.common import _builtin_icon, _lib_icon
            ic = _builtin_icon(icons, ob) or _lib_icon(icons, ob) or icons.get(ob.symbol_id, 0)
        bx, by, bw, bh = ob.x, ob.y, ob.width, ob.height
        if ic is not None and ic.name.startswith("pidora_") and not ob.icon:
            from pidora.export import svgicon
            bx, by, bw, bh = svgicon.builtin_box(ob.symbol_id, bx, by, bw, bh, shape=ob.shape)
        if ic is not None:
            L.append(f"    Icon {_s(nm)}, {_s(ic.name)}, {_n(bx)}, {_n(by)}, {_n(bw)}, {_n(bh)}")
        if ob.label:
            if ob.kind == "equipment":
                L.append(f"    Txt {_s(nm + '_t')}, {_s(ob.label)}, {_n(ob.x + ob.width / 2 - 90)}, {_n(ob.y + ob.height + 2)}, "
                         f"180, 16, 10, True, RGB(0, 0, 0), 1")
            else:
                L.append(f"    Txt {_s(nm + '_t')}, {_s(ob.label)}, {_n(ob.x + ob.width + 2)}, {_n(ob.y + ob.height)}, "
                         f"140, 13, 8, False, RGB(0, 0, 0), 0")
    for j, t in enumerate(sc.texts):
        col = "RGB(29, 78, 216)" if t.kind == "stream" else "RGB(17, 17, 17)"
        tw = int(len(t.text) * t.size * 0.62) + 10
        x = t.x - tw / 2 if t.anchor == "middle" else t.x - tw if t.anchor == "end" else t.x
        al = 1 if t.anchor == "middle" else 2 if t.anchor == "end" else 0
        L.append(f"    Txt \"TEXT_{j + 1}\", {_s(t.text)}, {_n(x)}, {_n(t.y - t.size - 2)}, {tw}, {_n(t.size + 6)}, "
                 f"{int(round(t.size * 0.75))}, True, {col}, {al}")
    L += ["End Sub", ""]
    return "\n".join(L)


def build_package(screens: list[Screen], drawing: str, smap: SymbolMap | None = None) -> bytes:
    smap = smap or SymbolMap()
    icons = IconSet(smap, "wincc")
    subs = [_screen_sub(i, s, icons) for i, s in enumerate(screens)]
    bas = HEADER.replace("EDGE_COLOR", _rgb(PIPE_EDGE)).replace("BODY_COLOR", _rgb(PIPE_BODY))
    bas += "\n".join(subs)
    bas += "\n' Builds every screen into the active picture one after another (use one picture per screen normally)\n"
    bas += "Public Sub Build_All()\n" + "".join(f"    Build_Screen_{i + 1}\n" for i in range(len(screens))) + "End Sub\n"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("PIDORA_Screens.bas", bas.replace("\n", "\r\n").encode("cp1252", errors="replace"))
        for i, s in enumerate(screens):
            write_text(z, f"preview/{i + 1:02d}_{safe_name(s.name)}.svg", screen_svg(s, icons))
        for ic in icons.files.values():
            write_text(z, f"GraCS/{ic.name}", ic.svg)
            png = svg_to_png(ic.svg, max(64, int(ic.width * 2)))
            if png:
                z.writestr(f"GraCS/{ic.name[:-4]}.png", png)
        rows = ["Name;Data type;Comment;Unit;Group;Connection"]
        rows += [f"{t.name};{'Binary tag' if t.data_type == 'Bool' else 'Floating-point number 32-bit IEEE 754'};"
                 f"{t.comment};{t.unit};{t.group};Internal tags" for t in tags_for(screens)]
        z.writestr("tags/WinCC_Tags.csv", ("\r\n".join(rows)).encode("utf-8-sig"))
        write_text(z, "README.txt", README.format(drawing=drawing, n=len(screens), icons=len(icons.files),
                                                  tags=len(rows) - 1))
    return buf.getvalue()


README = """PIDORA export for Siemens WinCC V7.5 / V8 (Graphics Designer)
Drawing: {drawing}
Screens: {n}   Icons: {icons}   Tags: {tags}

1. Tags
   Open Tag Management > Internal tags, create group PIDORA and paste the rows of
   tags/WinCC_Tags.csv (or connect the names to your PLC driver later).

2. Icons
   Copy everything in GraCS/ into  <WinCC project>\\GraCS\\
   (the SVG files are your own library icons; PNG copies are added when available).

3. Screens
   Graphics Designer > File > New  (one empty picture per screen)
   Tools > Macros > Visual Basic Editor > File > Import File... > PIDORA_Screens.bas
   Put the cursor in Build_Screen_1 and press F5. Save the picture as a .PDL.
   Repeat with Build_Screen_2 ... in a new picture.

What is created: 3D pipes (polylines), library icons (graphic objects), instrument
bubbles with I/O fields linked to the tags, valve / equipment names and stream texts.
The preview/ folder shows how each screen should look.
"""
