"""Read-only assembly inspection and preview export."""
from __future__ import annotations

import os

from ..sw_session import (
    SW_DOC_ASSEMBLY,
    error,
    get_sw,
    get_components,
    ok,
    open_document,
    part_name,
    rgb_of,
)


def _component_info(comp):
    try:
        path = comp.GetPathName
    except Exception:
        path = None
    return {
        "component": comp.Name2,
        "part": part_name(comp.Name2),
        "path": path,
        "is_subassembly": bool(path and path.lower().endswith(".sldasm")),
        "rgb": rgb_of(comp.MaterialPropertyValues),
    }


def assembly_tree(assembly_path, max_depth=1, refresh=False):
    """Component tree. max_depth=1 is flat (fast); deeper levels use GetChildren."""
    try:
        doc = open_document(assembly_path, SW_DOC_ASSEMBLY)
        components = get_components(doc, refresh=refresh)  # one slow call, then memory only
        nodes = []
        for comp in components:
            info = _component_info(comp)
            if max_depth > 1 and info["is_subassembly"]:
                info["children"] = _children(comp, max_depth - 1)
            nodes.append(info)
        return ok(
            assembly=doc.GetTitle,
            path=doc.GetPathName,
            components=len(components),
            max_depth=max_depth,
            tree=nodes,
        )
    except (FileNotFoundError, ValueError) as exc:
        return error("bad_input", str(exc))
    except Exception as exc:
        return error("tree_failed", str(exc))


def _children(comp, depth):
    try:
        children = comp.GetChildren or []
    except Exception:
        return []
    result = []
    for child in children:
        info = _component_info(child)
        if depth > 1 and info["is_subassembly"]:
            info["children"] = _children(child, depth - 1)
        result.append(info)
    return result


def mass_properties(assembly_path):
    """Mass/volume/area in SI units (kg, m^3, m^2) — works for parts and assemblies.

    Includes `mass_basis`: average density derived from mass/volume. SolidWorks
    falls back to 1000 kg/m3 for parts without material, so a value of exactly
    1000 is reported as a suspected placeholder rather than real engineering data.
    """
    try:
        # Was hard-coded to SW_DOC_ASSEMBLY, which made every part fail with a
        # misleading "file may be locked" message (reported 2026-10-28).
        doc = open_document(assembly_path)
        try:
            mass = doc.Extension.CreateMassProperty
            center = mass.CenterOfMass
            mass_kg = float(mass.Mass)
            volume_m3 = float(mass.Volume)
            density = mass_kg / volume_m3 if volume_m3 else None
            if density is not None and abs(density - 1000.0) < 1.0:
                basis = (
                    "suspected default density: mass/volume = %.1f kg/m3, which matches "
                    "SolidWorks' fallback for parts without material — verify material "
                    "assignments before using this mass" % density
                )
            elif density is not None:
                basis = "average density %.1f kg/m3 from mass/volume" % density
            else:
                basis = "unknown (volume is zero)"
            return ok(
                assembly=doc.GetTitle,
                units={"mass": "kg", "volume": "m^3", "surface_area": "m^2", "center_of_mass": "m"},
                mass=mass_kg,
                volume=volume_m3,
                surface_area=float(mass.SurfaceArea),
                center_of_mass=[float(v) for v in center] if center else None,
                mass_basis=basis,
                average_density_kg_m3=round(density, 3) if density is not None else None,
            )
        except Exception as exc:
            return error(
                "mass_unavailable", str(exc),
                "CreateMassProperty failed on this binding; see docs/com-quirks.md "
                "section 5. Read per-part properties instead of guessing.",
            )
    except (FileNotFoundError, ValueError) as exc:
        return error("bad_input", str(exc))
    except Exception as exc:
        return error("mass_failed", str(exc))


# Named views: the canonical name is the English API token, but `ShowNamedView2` matches the
# view name AS THE UI PRINTS IT. Measured 2026-12-17 on SW 32.4 (chinese-simplified UI):
# "*Front"/"*Top" are accepted without an error and either do nothing or bounce the camera to
# the DEFAULT view; only "*前视"/"*上视"/"*等轴测" switch to the view they name. The call
# returns void, so the only way to tell what happened is to read `ActiveView.Orientation3`.
#
# The report that found this saw the SAME image for "*Isometric" and "*Front" — the parameter
# was accepted and silently ignored.
VIEW_NAMES = {
    "english": {"*isometric": "*Isometric", "*front": "*Front", "*back": "*Back",
                "*left": "*Left", "*right": "*Right", "*top": "*Top", "*bottom": "*Bottom",
                "*trimetric": "*Trimetric", "*dimetric": "*Dimetric"},
    "chinese-simplified": {"*isometric": "*等轴测", "*front": "*前视", "*back": "*后视",
                           "*left": "*左视", "*right": "*右视", "*top": "*上视",
                           "*bottom": "*下视", "*trimetric": "*三轴测",
                           "*dimetric": "*二轴测"},
    "chinese-traditional": {"*isometric": "*等角軸測", "*front": "*前視", "*back": "*後視",
                            "*left": "*左視", "*right": "*右視", "*top": "*上視",
                            "*bottom": "*下視", "*trimetric": "*三軸測",
                            "*dimetric": "*二軸測"},
}

# Orientation of the standard views (first 9 numbers of IModelView.Orientation3). Measured on
# SW 32.4; the front view is the identity. Used to VERIFY which view the camera actually
# reached — comparing "before != after" alone is not enough, because an UNKNOWN name bounces
# the camera to the default isometric view, which is also "a change".
EXPECTED_ORIENTATION = {
    "*front": (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
    "*back": (-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0),
    "*left": (0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0),
    "*right": (0.0, 0.0, 1.0, 0.0, 1.0, 0.0, -1.0, 0.0, 0.0),
    "*top": (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, -1.0, 0.0),
    "*bottom": (1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0),
    "*isometric": (0.707, -0.408, 0.577, 0.0, 0.817, 0.577, -0.707, -0.408, 0.577),
}
ORIENTATION_TOLERANCE = 0.01


def canonical_view(name):
    """'*前视' -> '*front'. Returns the lowercased input when it is not a standard view."""
    text = str(name or "").strip()
    lowered = text.lower()
    if lowered in VIEW_NAMES["english"]:
        return lowered
    for table in VIEW_NAMES.values():
        for key, local in table.items():
            if text == local or text.lower() == local.lower():
                return key
    return lowered


def view_candidates(wanted, language=None):
    """Names to try, in order: the UI language's name first, then English. PURE."""
    key = canonical_view(wanted)
    names = []
    table = VIEW_NAMES.get(str(language or "").strip().lower())
    if table and key in table:
        names.append(table[key])
    english = VIEW_NAMES["english"].get(key)
    if english and english not in names:
        names.append(english)
    if not names and str(wanted or "").strip():
        names.append(str(wanted).strip())
    return names


def _orientation(doc):
    try:
        return tuple(round(float(v), 3) for v in doc.ActiveView.Orientation3.ArrayData[:9])
    except Exception:
        return None


def orientation_matches(actual, canonical):
    """Does `actual` equal the standard orientation of `canonical`? None when unverifiable."""
    expected = EXPECTED_ORIENTATION.get(canonical)
    if expected is None or actual is None or len(actual) < 9:
        return None
    return all(abs(a - b) <= ORIENTATION_TOLERANCE for a, b in zip(actual[:9], expected))


def apply_named_view(doc, wanted, language=None):
    """Switch to a named view and VERIFY the camera actually got there.

    Returns requested / used / applied, where applied is:
      "changed"    a candidate moved the camera to the requested view
      "already"    the camera was already in that view
      "unchanged"  nothing worked (or the view cannot be verified on this binding)
    """
    key = canonical_view(wanted)
    candidates = view_candidates(wanted, language)
    current = _orientation(doc)
    if orientation_matches(current, key) is True:
        return {"requested": wanted, "used": None, "applied": "already",
                "tried": candidates}
    for name in candidates:
        try:
            doc.ShowNamedView2(name, 7)
        except Exception:
            continue
        after = _orientation(doc)
        if after is None:
            return {"requested": wanted, "used": name, "applied": "unchanged",
                    "tried": candidates}
        verdict = orientation_matches(after, key)
        if verdict is True:
            return {"requested": wanted, "used": name, "applied": "changed",
                    "tried": candidates}
        if verdict is None and after != current:
            # not a standard view we can check — accept the change, say it is unverified
            return {"requested": wanted, "used": name, "applied": "changed",
                    "tried": candidates, "verified": False}
        # a name the UI does not know bounces the camera to the default view: try the next
        current = after
    return {"requested": wanted, "used": None, "applied": "unchanged", "tried": candidates}


def export_preview(assembly_path, output_path, size="1600x1200", view="*Isometric", keep_bmp=False):
    """Save a view image. SolidWorks SaveBMP always writes BMP; PNG needs Pillow."""
    try:
        doc = open_document(assembly_path)  # type inferred from extension
        try:
            width, height = (int(x) for x in size.lower().split("x"))
        except Exception:
            width, height = 1600, 1200
        try:
            _lang = str(get_sw().GetCurrentLanguage)
        except Exception:
            _lang = None
        switched = apply_named_view(doc, view, language=_lang)
        doc.ViewZoomtofit2()

        output_path = os.path.abspath(output_path)
        wants_png = output_path.lower().endswith(".png")
        bmp_path = output_path[:-4] + ".bmp" if wants_png else output_path
        if not doc.SaveBMP(bmp_path, width, height):
            return error("preview_failed", "SaveBMP returned failure: %s" % bmp_path)

        result = ok(assembly=doc.GetTitle, image=bmp_path, width=width, height=height,
                    format="bmp",
                    view_requested=switched["requested"], view_used=switched["used"],
                    view_applied=switched["applied"])
        if switched["applied"] != "changed":
            # Say it out loud: the caller asked for a view and we cannot prove it got it.
            # (This is the 2026-12-17 report: *Isometric and *Front produced the SAME image
            # because neither name matched the Chinese UI.)
            result["view_warning"] = (
                "requested view %r did not change the camera (tried %r). The image shows "
                "whatever view was active before. If that was already the view you wanted, "
                "this is harmless." % (switched["requested"], switched["tried"]))
        if wants_png:
            try:
                from PIL import Image
                Image.open(bmp_path).save(output_path)
                if not keep_bmp:
                    try:
                        os.remove(bmp_path)  # avoid leaving a multi-MB intermediate
                    except OSError:
                        pass
                result.update(image=output_path, format="png")
            except ImportError:
                result["note"] = "Saved BMP instead. Install Pillow (pip install '.[png]') for PNG output."
        return result
    except (FileNotFoundError, ValueError) as exc:
        return error("bad_input", str(exc))
    except Exception as exc:
        return error("preview_failed", str(exc))
