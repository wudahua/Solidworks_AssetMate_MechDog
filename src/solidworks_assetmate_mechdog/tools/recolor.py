"""Recolor assembly components by part type (component-level appearance only).

Ported from the validated sw_recolor.py CLI. The three critical rules:
1. Write comp.MaterialPropertyValues (component level), never the document level.
2. The 9-element array must be VARIANT(VT_ARRAY | VT_R8).
3. Keep SolidWorks' default lighting components; only replace RGB.
"""
from __future__ import annotations

from ..sw_session import (
    SW_DOC_ASSEMBLY,
    double_array,
    error,
    get_components,
    ok,
    open_document,
    part_name,
    rgb_of,
)

# ambient, diffuse, specular, shininess, transparency, emission (SW defaults)
DEFAULT_LIGHTING = [1.0, 1.0, 0.88, 0.21, 0.0, 0.21]


def normalize_palette(raw):
    if not isinstance(raw, dict) or not raw:
        raise ValueError("palette must be a non-empty object: {part_name: [r,g,b]}")
    palette = {}
    for key, rgb in raw.items():
        if not (isinstance(rgb, (list, tuple)) and len(rgb) == 3):
            raise ValueError("bad color for %r: expected [r,g,b] in 0..1" % key)
        palette[str(key)] = [max(0.0, min(1.0, float(c))) for c in rgb]
    return palette


def _color_array(rgb):
    return double_array([float(c) for c in rgb] + DEFAULT_LIGHTING)


def describe_parts(components):
    """Group components in memory; never re-query SolidWorks per group."""
    groups = {}
    for comp in components:
        name = part_name(comp.Name2)
        group = groups.setdefault(name, {"part": name, "instances": 0, "rgb": None})
        group["instances"] += 1
        if group["rgb"] is None:
            group["rgb"] = rgb_of(comp.MaterialPropertyValues)
    return [groups[name] for name in sorted(groups)]


VALID_SCOPES = ("component", "part")
# The property readback is NOT a visual check. Report 2026-12-17: on SolidWorks 2026 a
# component-level color written and read back perfectly was invisible in the viewport, because
# the part document / display-state appearance took precedence. The receipt says which kind of
# proof it has, and never claims the screen was checked.
READBACK_SCOPE = {
    "component": "component_property_only",
    "part": "part_property_only",
}


def _paint_parts(doc, matched, palette, save):
    """Write each matched part's own color and drop the component override.

    This is the sequence that made the color VISIBLE in report 2026-12-17: the part document
    carries the color, and `RemoveMaterialProperty2` removes the component-level override that
    otherwise shadows it. The `IMaterialVisualPropertiesData` flags are attempted but not
    required — `GetMaterialVisualProperties` is missing on some bindings (measured SW 32.4:
    "找不到成员"), and the color still applied.
    """
    try:
        doc.ResolveAllLightWeightComponents(True)
    except Exception:
        pass
    try:
        doc.ForceRebuild3(False)
    except Exception:
        pass

    painted_parts, not_loaded, parts_readback = [], [], []
    previous_part_colors = {}
    seen = set()
    components_done = 0
    overrides_removed = 0
    override_errors = []
    for comp in matched:
        name = part_name(comp.Name2)
        if name in seen:
            continue
        seen.add(name)
        model = None
        try:
            model = comp.GetModelDoc2
        except Exception:
            model = None
        if model is None:
            not_loaded.append(name)
            continue
        expected = palette[name]
        try:
            previous_part_colors[name] = rgb_of(model.MaterialPropertyValues)
        except Exception:
            previous_part_colors[name] = None
        try:
            model.MaterialPropertyValues = _color_array(expected)
            try:
                data = model.GetMaterialVisualProperties()
                data.AdvancedGraphics = False
                data.ApplyAppearance = True
                data.ApplyMaterialColorToPart = True
                data.BlendColor = True
                model.SetMaterialVisualProperties(data, 1, "")
            except Exception:
                pass
            if save:
                try:
                    model.SaveSilent
                except Exception:
                    pass
            painted_parts.append(name)
            actual = rgb_of(model.MaterialPropertyValues)
            parts_readback.append({
                "part": name,
                "requested": expected,
                "readback": actual,
                "matches": bool(actual) and all(
                    abs(a - b) <= 0.02 for a, b in zip(actual[:3], expected[:3])),
            })
        except Exception as exc:
            not_loaded.append("%s (%s)" % (name, str(exc)[:40]))
            continue
    # drop the component-level override on EVERY matched component so the part color shows
    for comp in matched:
        try:
            comp.RemoveMaterialProperty2(1, "")
            overrides_removed += 1
        except Exception as exc:
            override_errors.append("%s: %s" % (comp.Name2, str(exc)[:50]))
        components_done += 1
    try:
        doc.ForceRebuild3(False)
    except Exception:
        pass
    if save:
        try:
            doc.SaveSilent
        except Exception:
            pass
    readback_ok = bool(parts_readback) and all(i["matches"] for i in parts_readback)
    return {
        "applied": bool(painted_parts),
        "scope": "part",
        "painted_parts": painted_parts,
        "previous_part_colors": previous_part_colors,
        "painted_part_count": len(painted_parts),
        "painted_components": components_done,
        "overrides_removed": overrides_removed,
        "override_errors": override_errors[:8],
        "parts_not_loaded": not_loaded,
        "readback_sample": parts_readback,
        "saved": bool(save and painted_parts),
        "readback_verified": readback_ok,
        "property_readback_verified": readback_ok,
        "readback_scope": READBACK_SCOPE["part"],
        "visual_verified": None,
        "note": ("scope=\"part\": 写零件文档颜色并移除组件级覆盖（RemoveMaterialProperty2）。"
                 "仍只用 export_preview 目视核对；本回执不采样像素。"),
    }


def recolor_assembly(assembly_path, palette, apply=False, save=True, scope="component"):
    """Dry-run by default. With apply=True, paints and returns previous colors for undo.

    scope="component" (default): writes `IComponent2.MaterialPropertyValues`. Fast, does not
    touch part files, but on SolidWorks 2026 a component override may be SHADOWED by the part's
    own appearance and not show up on screen (report 2026-12-17).

    scope="part": writes the PART document's color for each matched part and REMOVES the
    component-level override (`RemoveMaterialProperty2`), which is what actually made the color
    visible in that report. Modifies the part files when save=True.

    Neither scope verifies pixels: `readback_verified` / `property_readback_verified` only mean
    the COM property reads back what was written. `visual_verified` is always null.
    """
    try:
        scope = str(scope or "component").strip().lower()
        if scope not in VALID_SCOPES:
            return error("bad_input", "Unknown scope %r (use one of: %s)"
                         % (scope, ", ".join(VALID_SCOPES)))
        palette = normalize_palette(palette)
        doc = open_document(assembly_path, SW_DOC_ASSEMBLY)
        components = get_components(doc)
        if not components:
            return error("empty_assembly", "No components found in %s" % doc.GetTitle)

        parts = describe_parts(components)
        present = {p["part"] for p in parts}
        missing = sorted(set(palette) - present)
        matched = [c for c in components if part_name(c.Name2) in palette]
        base = {
            # See bom.py: "assembly" kept for compatibility; document_type is the truth.
            "assembly": doc.GetTitle,
            "document": doc.GetTitle,
            "document_type": ("assembly" if str(assembly_path).lower().endswith(".sldasm")
                              else "part" if str(assembly_path).lower().endswith(".sldprt")
                              else "unknown"),
            "path": doc.GetPathName,
            "components": len(components),
            "parts": parts,
            "matched_components": len(matched),
            "palette_keys_not_found": missing,
            "applied": False,
            "scope": scope,
        }
        if not matched:
            available = sorted(present)
            # dry-run is read-only: keep it exploratory so the caller can fix the keys
            # from `parts` instead of paying an extra get_assembly_tree round trip.
            if not apply:
                base["dry_run"] = True
                base["matched_components"] = 0
                base["available_parts"] = available
                base["message"] = (
                    "No palette key matches this assembly; nothing would change. "
                    "Use `parts` / available_parts to correct the names, then call again."
                )
                return ok(**base)
            return error(
                "no_match",
                "No component matches palette keys: %s" % ", ".join(sorted(palette)),
                "Run a dry-run first and use part names without the '-N' instance suffix.",
                available_parts=available,
            )
        if not apply:
            base["dry_run"] = True
            base["message"] = "Nothing changed. Call again with apply=true to paint."
            return ok(**base)

        if scope == "part":
            return ok(**dict(base, **_paint_parts(doc, matched, palette, save)))

        previous = {}
        painted = 0
        for comp in matched:
            name = comp.Name2
            if name not in previous:
                previous[name] = comp.MaterialPropertyValues
            comp.MaterialPropertyValues = _color_array(palette[part_name(name)])
            painted += 1

        try:
            doc.ForceRebuild3(False)
        except Exception:
            doc.EditRebuild3
        if painted and save:
            # pywin32 exposes SaveSilent as a property: bare access performs the
            # save and returns 0/1. Calling it raises "'int' object is not callable".
            doc.SaveSilent

        # Read-back check, one instance per palette key (up to 8). On some bindings
        # (SolidWorks 2026 with a gen_py cache) the getter returns white or None even
        # though the render and the saved file are correct — never trust it blindly.
        sample_components, seen_keys = [], set()
        for comp in matched:
            name = part_name(comp.Name2)
            if name in seen_keys:
                continue
            seen_keys.add(name)
            sample_components.append(comp)
            if len(sample_components) >= 8:
                break
        readback = []
        for comp in sample_components:
            name = part_name(comp.Name2)
            expected = palette[name]
            actual = rgb_of(comp.MaterialPropertyValues)
            matched_ok = bool(actual) and all(
                abs(a - b) <= 0.02 for a, b in zip(actual[:3], expected[:3])
            )
            readback.append({
                "component": comp.Name2,
                "requested": expected,
                "readback": actual,
                "matches": matched_ok,
            })
        readback_ok = bool(readback) and all(item["matches"] for item in readback)

        # 0.8.387 (report 2026-12-17 §2/§3): a component-level color can be SHADOWED by the
        # part document's own appearance — written and read back fine, never visible. We
        # cannot see pixels here, but we CAN see whether the part document carries its own
        # non-default color (default is white [1,1,1]). Those are the parts that may not
        # show the component override; name them so the caller can switch to scope="part".
        own_appearance = []
        for comp in sample_components:
            try:
                model = comp.GetModelDoc2
            except Exception:
                model = None
            if model is None:
                continue
            try:
                part_rgb = rgb_of(model.MaterialPropertyValues)
            except Exception:
                part_rgb = None
            if part_rgb and any(abs(c - 1.0) > 0.02 for c in part_rgb[:3]):
                own_appearance.append({"part": part_name(comp.Name2),
                                       "part_color": part_rgb,
                                       "component": comp.Name2})

        base.update({
            "applied": True,
            "painted_components": painted,
            "saved": bool(painted and save),
            "previous_colors": {
                name: rgb_of(values) for name, values in previous.items()
            },
            "readback_sample": readback,
            # 0.8.386 (report 2026-12-17 §1): the old name hinted at a visual check it never
            # did. Both names are kept — the old one for callers that gate on it — but the
            # receipt now states the scope and that pixels were never looked at.
            "readback_verified": readback_ok,
            "property_readback_verified": readback_ok,
            "readback_scope": READBACK_SCOPE["component"],
            "visual_verified": None,
            "parts_with_own_appearance": own_appearance,
        })
        if own_appearance:
            base["visibility_warning"] = (
                "%d 个零件的零件文档自带颜色（见 parts_with_own_appearance）——SolidWorks 2026 上"
                "组件级覆盖可能被零件外观压过而看不见（report 2026-12-17）。这些零件请用 "
                "scope=\"part\" 重涂。这只是读零件属性的提示，不是像素验证。"
                % len(own_appearance))
        if readback_ok:
            base["warning"] = (
                "readback_verified 只证明组件属性被写入并读回，**不证明视口显示了这个颜色**。"
                "SolidWorks 2026 实测：零件级/显示状态外观会压过组件级覆盖（report 2026-12-17），"
                "组件颜色写了却看不见。要真正着色请用 scope=\"part\"（写零件文档并移除组件覆盖），"
                "并用 export_preview 目视核对。")
        else:
            base["warning"] = (
                "MaterialPropertyValues does not read back the color just written, although "
                "the model renders and saves correctly (known on some bindings: the getter "
                "returns white [1,1,1] or null). Treat get_assembly_tree rgb and "
                "previous_colors as unreliable here; verify visually with export_preview "
                "instead of restoring colors from previous_colors.")
        return ok(**base)
    except (FileNotFoundError, ValueError) as exc:
        return error("bad_input", str(exc))
    except Exception as exc:
        return error(
            "recolor_failed", str(exc),
            "See docs/com-quirks.md sections 1 and 4 for common COM failures.",
        )
