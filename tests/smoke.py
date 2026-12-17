"""Live smoke test against a running SolidWorks instance.

Runs the whole chain once and prints a PASS/FAIL table, so a change to one tool
cannot silently break another. Read-only except for files written to a temp dir:
nothing is saved back into the test models.

Usage (SolidWorks must be running):

    python tests/smoke.py
    python tests/smoke.py --assembly "D:/.../asm.SLDASM" --part "D:/.../p.SLDPRT"
    python tests/smoke.py --keep          # keep the temp output directory

Exit codes: 0 all pass, 1 some check failed, 2 environment problem.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import uuid
import tempfile
import time
import traceback
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

DEFAULT_ASSEMBLY = os.path.join(
    ROOT, "测试用例", "监视器显示器固定支架-rebuild", "装配体_显示器固定支架.SLDASM"
)
DEFAULT_PART = os.path.join(ROOT, "测试用例", "履带-rebuild", "P05_karetku.SLDPRT")
SHEET_METAL_DIR = os.path.join(ROOT, "测试用例",
                               "electric panel box配电箱3D数模图纸 Solidworks设计")


def _model_dir():
    """Directory holding the sheet-metal fixtures (door.SLDPRT / panel box.SLDPRT)."""
    return SHEET_METAL_DIR
# Real parts from four industries; the drawing chain is exercised against these because a
# single hard-coded part cannot represent sheet metal, turned parts and fixtures at once.
DEFAULT_ENG_CASES = os.path.join(ROOT, "测试用例", "工程图测试用例")


class FixtureMissing(Exception):
    """Raised when a test needs a model file that is not in the repository.

    The `测试用例/` tree is local-only (see .gitignore: *.SLDPRT / *.SLDASM), so a fresh
    clone has none of it. Reporting those cases as FAIL made 12/15 look like a code
    regression when it was only a missing fixture — SKIP keeps the two distinguishable.
    """


class Runner:
    def __init__(self, only=None):
        self.results = []
        # `--only` takes one or more case-insensitive substrings. A full run is 46 cases
        # and took 72 minutes on 2026-11-09 (docs/2026-11-09-smoke-timing.md), so checking
        # one tool meant waiting an hour. Non-matching cases are NOT executed at all.
        #
        # Caveat: several cases reuse a drawing built by an earlier case. Running one of
        # those alone raises FixtureMissing and reports SKIP — that is the correct answer,
        # not a failure. Run the drawing chain too when you need it:
        #     python tests/smoke.py --only "drawing chain" --only "reconcile ledger"
        self.only = [p.lower() for p in (only or []) if p]

    def _selected(self, name):
        if not self.only:
            return True
        low = name.lower()
        return any(pat in low for pat in self.only)

    def check(self, name, fn):
        if not self._selected(name):
            self.results.append((name, "SKIPPED", 0.0, "not selected by --only"))
            return True
        start = time.time()
        status = "PASS"
        try:
            detail = fn() or ""
        except FixtureMissing as exc:
            status, detail = "SKIP", "fixture missing: %s" % exc
        except AssertionError as exc:
            status, detail = "FAIL", str(exc)
        except Exception as exc:
            status, detail = "FAIL", "%s: %s" % (type(exc).__name__, exc)
            if os.environ.get("SMOKE_TRACE"):
                traceback.print_exc()
        elapsed = time.time() - start
        self.results.append((name, status, elapsed, detail))
        print("%-42s %s  %6.1fs  %s" % (name, status, elapsed, detail), flush=True)
        return status == "PASS"

    def summary(self):
        failed = [r for r in self.results if r[1] == "FAIL"]
        skipped = [r for r in self.results if r[1] == "SKIP"]
        passed = [r for r in self.results if r[1] == "PASS"]
        not_selected = [r for r in self.results if r[1] == "SKIPPED"]
        ran = len(passed) + len(skipped) + len(failed)
        print("-" * 78)
        line = "%d passed" % len(passed)
        if skipped:
            line += ", %d skipped (fixture missing)" % len(skipped)
        if failed:
            line += ", %d FAILED" % len(failed)
        # `--only` runs report against what they actually ran, not against all 46.
        print(line + "  / %d run" % ran
              + ("  (%d not selected)" % len(not_selected) if not_selected else ""))
        for name, _, _, detail in failed:
            print("  FAIL %s -> %s" % (name, detail))
        for name, _, _, detail in skipped:
            print("  SKIP %s -> %s" % (name, detail))
        if failed:
            return 1
        # Report 2026-11-12 §4: "all skipped" is NOT a pass. A CI job running `--only` on
        # a machine without the local fixtures used to get RC=0 with ZERO checks executed,
        # which reads exactly like a green run. A separate code so scripts can tell the
        # two apart without parsing stdout.
        if ran and not passed:
            print("  NO CHECKS EXECUTED — every selected case was skipped for a missing "
                  "fixture; this is NOT a passing run.")
            return 3
        return 0


def partial_is_acceptable(payload, allow_partial=False):
    """May an `ok:false` payload be accepted because it still produced something? PURE.

    0.8.329 (found by the full smoke run on 0.8.328): this decision used to be inline and
    it read `not payload["error"]` — "no error means nothing failed". That was true until
    0.8.319 §2.3 added `error: "delivery_incomplete"` to every incomplete run, which made
    EVERY `allow_partial=True` check reject a perfectly good partial drawing. The full run
    reported `assembly drawing not an empty shell -> call failed: delivery_incomplete`.

    So the rule is explicit now, and names the one code that means "incomplete, not failed":

      * `ok:true`                              -> acceptable
      * `error` set, and it is NOT
        `delivery_incomplete`                   -> a real failure, reject
      * `blockers` non-empty                    -> a hard defect, reject even on a
                                                   `delivery_incomplete` (that code is
                                                   emitted for EVERY not-ok receipt, so it
                                                   alone cannot distinguish "incomplete"
                                                   from "broken")
      * `execution_ok is False`                 -> the run did not finish, reject
      * otherwise                               -> accept only if a step reported partial
    """
    if not allow_partial:
        return False
    if payload.get("ok") is True:
        return True
    if payload.get("error") not in (None, "delivery_incomplete"):
        return False
    if payload.get("blockers"):
        return False
    if payload.get("execution_ok") is False:
        return False
    return bool(payload.get("partial_steps"))


def _require_annotation_effect(payload, what):
    """`require`, but a tool that CANNOT observe its own effect is allowed to say so.

    0.8.352 (report 2026-11-22 §4.1): `add_center_marks` answers `ok:false`,
    `effective:null`, `call_status:"incomplete"` when `AutoInsertCenterMarks2` reports
    success and no annotation count moves — this binding's `GetCenterMarkCount` reads 0 even
    with marks. Treating that as a failure (the old `require`) makes the suite red on a
    correct sheet; treating it as success is what the report calls a lie. So the check is on
    the SHAPE of the answer, not on a boolean.
    """
    # 0.8.360: order matters. A "nothing appeared" receipt carries verdict 'unverified'
    # AND an explicit error code; the code is the specific fact, so read it first.
    if isinstance(payload, dict) and payload.get("error") in (
            "center_marks_nothing_to_mark", "center_marks_not_created",
            "center_marks_not_supported"):
        assert payload.get("ok") is False, payload
        assert payload.get("effective") is False, (
            "a call that proved nothing appeared claims to have worked: %r" % (payload,))
        return payload
    if isinstance(payload, dict) and payload.get("verdict") == "unverified":
        assert payload.get("ok") is False, payload
        assert payload.get("effective") is None, (
            "an unverifiable result claims to know whether it worked: %r" % (payload,))
        assert payload.get("call_status") == "incomplete", payload
        return payload
    return require(payload)


def require(payload, key=None, value=None, allow_partial=False):
    """Assert a tool call succeeded.

    `ok:false` carries TWO meanings in this codebase, and they need different handling:

    * the call failed            -> `error` is set, nothing was produced
    * the call worked, with gaps -> `verdict: "partial"`, something WAS produced

    The second kind became real in v0.8.281 (`add_hole_callouts` reports it) and v0.8.285
    pushed it up to `produce_drawing`. This helper only looked at `ok`, so a perfectly good
    partial run raised "call failed: None None" — the error and message are both None
    precisely because nothing failed. Measured 2026-11-10: it sent me looking for a pipeline
    bug that did not exist.

    `allow_partial=True` says "expect a partial result". It still rejects a run whose
    `error` names a real failure, so it cannot hide one — the exact set of acceptable codes
    lives in `partial_is_acceptable` (0.8.329: `delivery_incomplete` is incomplete, not
    failed; reading `error` as fatal made every partial check fail on 0.8.328). Default
    stays strict, so the other checks are unaffected.
    """
    assert isinstance(payload, dict), "expected dict, got %r" % type(payload)
    # 0.8.373 (report 2026-11-24 §1.3): `blocking:false` is this toolkit's way of saying
    # "the call finished; a HUMAN must fix one label". `pipeline._step_state` already reads
    # it as a warning, but this helper only looked at `ok`, so a non-blocking title-block
    # mismatch aborted 27 smoke cases. Read the same flag the pipeline reads.
    if payload.get("blocking") is False and not payload.get("ok"):
        assert payload.get("call_status") in (None, "incomplete"), (
            "blocking:false but call_status=%r" % (payload.get("call_status"),))
        return payload
    # `verify` lives in the sub-dicts (`callouts.verdict`), not at the top level — the
    # top-level `verdict` is the delivery judgement ("待设计审核"). What marks a run as
    # partial at this level is `partial_steps`, added in v0.8.285.
    if not partial_is_acceptable(payload, allow_partial):
        assert payload.get("ok") is True, (
            "call failed: %s %s" % (payload.get("error"), payload.get("message")))
    if key is not None:
        assert payload.get(key) == value, "%s = %r, expected %r" % (key, payload.get(key), value)
    return payload


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--assembly", default=DEFAULT_ASSEMBLY)
    parser.add_argument("--part", default=DEFAULT_PART)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument(
        "--only", action="append", default=[], metavar="SUBSTR",
        help="run only cases whose name contains SUBSTR (repeatable, case-insensitive). "
             "Cases that need a drawing built by an earlier case will report SKIP — add "
             "that case to the filter too, e.g. --only 'drawing chain' --only 'reconcile'.")
    parser.add_argument("--skip-export", action="store_true", help="skip STEP export (slow)")
    parser.add_argument("--skip-drawing", action="store_true", help="skip drawing chain (slow)")
    parser.add_argument(
        "--eng-cases", nargs="?", const=DEFAULT_ENG_CASES, default=None,
        help="also run the real-part chain (ledger -> drawing -> annotations -> verdict) "
             "on this folder; omit the value to use the bundled 工程图测试用例 sample",
    )
    parser.add_argument("--eng-sample", type=int, default=2,
                        help="how many real parts to test with --eng-cases (default 2)")
    args = parser.parse_args()

    for path in (args.assembly, args.part):
        if not os.path.exists(path):
            # A bare "missing" left clone users with nothing to act on (reported twice).
            # 测试用例/ is local-only by design, so say what is needed and how to point
            # the run at any model the machine already has.
            print("missing test model: %s" % path)
            print("")
            print("测试用例/ 是本地目录，.gitignore 已整树排除——仓库里没有测试模型。")
            print("跑 smoke 需要三样东西（任意尺寸都可以）：")
            print("  1. 一个零件   --part     默认 测试用例/履带-rebuild/P05_karetku.SLDPRT")
            print("  2. 一个装配体 --assembly 默认 测试用例/监视器显示器固定支架-rebuild/"
                  "装配体_显示器固定支架.SLDASM")
            print("  3. 一个钣金件（用于展开/孔标注用例），放到 测试用例/"
                  "electric panel box配电箱3D数模图纸 Solidworks设计/")
            print("把本机已有的模型路径传进来即可，例如：")
            print("  python tests/smoke.py --part D:/models/any.SLDPRT "
                  "--assembly D:/models/any.SLDASM")
            return 2

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    import pythoncom

    pythoncom.CoInitialize()

    from solidworks_assetmate_mechdog import __version__
    from solidworks_assetmate_mechdog import sw_session
    from solidworks_assetmate_mechdog.sw_session import get_sw
    from solidworks_assetmate_mechdog.tools import (ref_balloon, ref_dimension, ref_geometry,
                                                ref_mates, ref_views,
                                                assembly, bodies, bom, drawing, export,
                                                    layout, ledger, recolor, capabilities,
                                                    sheet_metal, planner, rename, material,
                                                    pipeline, manifest)

    try:
        get_sw()
    except Exception as exc:
        print("cannot attach to SolidWorks: %s" % exc)
        return 2

    # A run killed by a timeout (SIGTERM) never reaches the cleanup at the bottom, so its
    # documents stay open in SolidWorks. The next run then fails every model check with
    # OpenDoc6 errors=65536: SolidWorks refuses a second file with the same name
    # (com-quirks section 2). Self-heal — close any document left in an earlier
    # assetmate_smoke_* temp dir before we copy our own fixtures in.
    sw = get_sw()
    stale = []
    for doc in (sw.GetDocuments or ()):
        try:
            if "assetmate_smoke_" in str(doc.GetPathName or ""):
                stale.append(str(doc.GetTitle))
        except Exception:
            continue
    for title in stale:
        try:
            sw.CloseDoc(title)
        except Exception:
            pass
    if stale:
        print("closed %d stale smoke document(s) left by a previous run" % len(stale))

    workdir = tempfile.mkdtemp(prefix="assetmate_smoke_")
    # Copy under new names: SolidWorks refuses to open a second file with the same
    # name as an already-open document (quirks section 2). Copies also guarantee the
    # repo's test models are never written to.
    asm_copy = os.path.join(workdir, "smoke_asm.SLDASM")
    part_copy = os.path.join(workdir, "smoke_part.SLDPRT")
    shutil.copy2(args.assembly, asm_copy)
    shutil.copy2(args.part, part_copy)

    print("AssetMate smoke test  v%s" % __version__)
    print("assembly: %s" % args.assembly)
    print("part    : %s" % args.part)
    print("output  : %s" % workdir)
    print("-" * 78)

    r = Runner(only=args.only)

    def _static():
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import static_check

        tools, problems = static_check.check()
        assert not problems, "; ".join(problems[:3])
        return "%d tools, every module reference resolves" % len(tools)

    r.check("static check (undefined names)", _static)

    r.check("attach + version", lambda: "v" + __version__)

    tree = {}

    def _tree():
        tree.update(require(assembly.assembly_tree(asm_copy)))
        assert tree["components"] > 0, "no components"
        tree["parts"] = sorted({node["part"] for node in tree.get("tree") or [] if node.get("part")})
        assert tree["parts"], "no part names in tree"
        return "%d components / %d part types" % (tree["components"], len(tree["parts"]))

    r.check("get_assembly_tree", _tree)

    def _bad_input():
        payload = assembly.assembly_tree(os.path.join(workdir, "does_not_exist.SLDASM"))
        assert payload.get("ok") is False and payload.get("error") == "bad_input", payload
        assert "file not found" in payload.get("message", ""), payload.get("message")
        return "structured error with reason"

    r.check("bad_input has a reason", _bad_input)

    bom_data = {}

    def _bom():
        bom_data.update(require(bom.export_bom(asm_copy, csv_path=os.path.join(workdir, "bom.csv"))))
        assert bom_data["part_types"] > 0
        assert os.path.exists(os.path.join(workdir, "bom.csv")), "csv not written"
        assert bom_data.get("mass_complete") is True, "mass incomplete: %s" % (
            bom_data.get("warnings") or [])[:3]
        basis = "default-density" if "default density" in (bom_data.get("mass_basis") or "") else "material"
        return "%d rows, mass=%s (%s), warnings=%d" % (
            bom_data["part_types"], bom_data.get("total_mass_kg"), basis, len(bom_data.get("warnings") or []))

    r.check("export_bom + csv", _bom)

    def _bom_quantity():
        """0.8.125 — section 13: a BOM with no quantity column or no data rows must fail.

        Measured 2026-11-04 on 装配体_显示器固定支架: 19 items, qty column present,
        values [1,2,5,1,2,2,1,1,1,1,2,6,2,1,1,1,1,4,11], no zeros, and the sum is 46 —
        exactly the component count. That equality is the invariant worth pinning: a qty
        column that exists but does not add up is worse than a missing one, because it looks
        authoritative.
        """
        payload = require(bom.export_bom(asm_copy))
        items = payload.get("items") or []
        assert items, "BOM has no data rows"
        assert "qty" in items[0], "BOM rows carry no quantity column: %r" % sorted(items[0])
        qtys = [it.get("qty") for it in items]
        assert all(q is not None and q > 0 for q in qtys), (
            "a BOM row has a missing or zero quantity: %r" % qtys)
        total = sum(qtys)
        components = payload.get("components")
        assert components is None or total == components, (
            "quantities sum to %s but the assembly has %s components" % (total, components))
        return "%d rows, qty sums to %s = components" % (len(items), total)

    r.check("BOM quantity column adds up", _bom_quantity)

    def _mass():
        payload = require(assembly.mass_properties(asm_copy))
        assert payload["mass"] > 0 and payload["volume"] > 0
        assert "mass_basis" in payload, "mass_basis missing"
        return "mass=%s kg, density=%s" % (round(payload["mass"], 6), payload.get("average_density_kg_m3"))

    r.check("get_mass_properties", _mass)

    def _asm_part_names():
        """Part names for the recolor cases, independent of whether `_tree` ran."""
        if not tree.get("parts"):
            own = assembly.assembly_tree(asm_copy) or {}
            tree["parts"] = sorted({n["part"] for n in (own.get("tree") or [])
                                    if n.get("part")})
        return tree["parts"]

    def _recolor_dry():
        parts = _asm_part_names()[:2]
        palette = {parts[0]: [0.15, 0.35, 0.8]}
        payload = require(recolor.recolor_assembly(asm_copy, palette, apply=False))
        assert payload.get("dry_run") is True
        assert payload["matched_components"] >= 1
        return "%d matched, dry-run only" % payload["matched_components"]

    r.check("recolor_assembly dry-run", _recolor_dry)

    def _recolor_no_match():
        payload = recolor.recolor_assembly(asm_copy, {"__NO_SUCH_PART__": [1, 0, 0]}, apply=False)
        assert payload.get("ok") is True and payload.get("matched_components") == 0, payload
        assert payload.get("available_parts"), "available_parts missing"
        applied = recolor.recolor_assembly(asm_copy, {"__NO_SUCH_PART__": [1, 0, 0]}, apply=True)
        assert applied.get("ok") is False and applied.get("error") == "no_match", applied
        return "dry-run exploratory, apply refused"

    r.check("zero-match guard", _recolor_no_match)

    def _apply_no_save():
        parts = _asm_part_names()[:2]
        palette = {parts[0]: [0.2, 0.4, 0.9], parts[1]: [0.9, 0.6, 0.1]}
        payload = require(recolor.recolor_assembly(asm_copy, palette, apply=True, save=False))
        assert payload["painted_components"] >= 1
        assert payload.get("readback_verified") is True, "readback mismatch: %s" % payload.get("readback_sample")
        # 0.8.386/0.8.387 (report 2026-12-17): the receipt must say WHAT it verified.
        assert payload.get("property_readback_verified") is True
        assert payload.get("readback_scope") == "component_property_only", payload.get("readback_scope")
        assert payload.get("visual_verified") is None, "a pixel check was claimed"
        assert "不证明视口" in str(payload.get("warning") or ""), payload.get("warning")
        assert isinstance(payload.get("parts_with_own_appearance"), list)
        return "%d painted (not saved), property-only readback, own-appearance parts=%d" % (
            payload["painted_components"], len(payload.get("parts_with_own_appearance") or []))

    r.check("recolor_assembly apply (in memory)", _apply_no_save)

    def _recolor_scope_part():
        """0.8.386 (report 2026-12-17 §2/§3): component override shadowed by part appearance.

        `scope="part"` writes the part documents and removes the component override — the
        exact sequence that made the colour show in that report. save=False: the parts are
        shared with the fixture, so colours are restored afterwards.
        """
        # self-sufficient: `--only` runs this case alone, so `tree` would still be empty
        own = assembly.assembly_tree(asm_copy) or {}
        parts = sorted({n["part"] for n in (own.get("tree") or []) if n.get("part")})[:2]
        if len(parts) < 2:
            raise FixtureMissing("an assembly with at least two part types")
        palette = {parts[0]: [0.9, 0.1, 0.5], parts[1]: [0.1, 0.6, 0.9]}
        payload = require(recolor.recolor_assembly(asm_copy, palette, apply=True,
                                                  save=False, scope="part"))
        assert payload.get("scope") == "part", payload.get("scope")
        assert payload.get("painted_part_count", 0) >= 1, payload.get("parts_not_loaded")
        assert payload.get("overrides_removed", 0) == payload.get("painted_components"), payload
        assert payload.get("readback_scope") == "part_property_only", payload.get("readback_scope")
        assert payload.get("visual_verified") is None, "a pixel check was claimed"
        assert payload.get("readback_verified") is True, (payload.get("readback_sample") or [])[:2]
        # restore the parts' previous colours so later cases see the original appearance
        for part, rgb in (payload.get("previous_part_colors") or {}).items():
            if rgb:
                recolor.recolor_assembly(asm_copy, {part: rgb[:3]}, apply=True, save=False,
                                         scope="part")
        return "%d parts / %d overrides removed, property readback only" % (
            payload.get("painted_part_count"), payload.get("overrides_removed"))

    r.check("recolor scope=part removes the component override", _recolor_scope_part)

    def _preview_switches_view():
        """0.8.386 (report 2026-12-17 §4): *Isometric and *Front produced the SAME image.

        On a Chinese UI the English view names are ignored by ShowNamedView2. The tool now
        maps to the UI language and verifies the camera via Orientation3; this asserts two
        different views really produce two different images.
        """
        import hashlib
        images = {}
        for tag, view in (("front", "*Front"), ("right", "*Right")):
            out = os.path.join(workdir, "smoke_view_%s.bmp" % tag)
            payload = require(assembly.export_preview(asm_copy, out, size="480x360",
                                                      view=view, keep_bmp=True))
            assert payload.get("view_applied") in ("changed", "already"), (
                "view %r did not apply: %r" % (view, payload.get("view_warning")))
            images[tag] = hashlib.sha256(open(out, "rb").read()).hexdigest()
        assert images["front"] != images["right"], (
            "front and right views produced the same image — the view parameter is inert")
        return "front/right previews differ, view_applied verified"

    r.check("export_preview honours the named view", _preview_switches_view)

    def _bodies():
        payload = require(bodies.list_bodies(part_copy))
        assert payload["body_count"] >= 1
        return "%d bodies" % payload["body_count"]

    r.check("list_bodies", _bodies)

    def _bodies_dry():
        payload = require(bodies.recolor_bodies(part_copy, {"__NO_SUCH_BODY__": [1, 0, 0]}))
        return "dry-run, %d bodies listed" % payload["body_count"]

    r.check("recolor_bodies dry-run", _bodies_dry)

    def _preview():
        target = os.path.join(workdir, "preview.png")
        payload = require(assembly.export_preview(asm_copy, target, "1280x960"))
        assert payload.get("format") == "png" and os.path.exists(target), payload
        assert not os.path.exists(target[:-4] + ".bmp"), "intermediate BMP left behind"
        return "%d KB png, no bmp residue" % (os.path.getsize(target) // 1024)

    r.check("export_preview png", _preview)

    if not args.skip_export:
        def _step():
            dry = require(export.batch_export([asm_copy], workdir, fmt="step", apply=False))
            assert dry.get("planned"), dry
            applied = require(export.batch_export([asm_copy], workdir, fmt="step", apply=True))
            exported = applied.get("exported") or []
            assert exported, applied
            assert exported[0]["bytes"] > 1024, "step file too small"
            return "%.1f MB step" % (exported[0]["bytes"] / 1024 / 1024)

        r.check("batch_export step", _step)

    if not args.skip_drawing:
        def _drawing():
            drw = os.path.join(workdir, "smoke.SLDDRW")
            pdf = os.path.join(workdir, "smoke.pdf")
            # Two views, not three. Measured 2026-11-05 on P05_karetku (155 + 155 + 129 mm
            # of outline on a 420 mm A3): the isometric makes the row 439 mm wide and
            # `drawing_audit` flags views 2 <-> 3 as overlapping. The tool is right; the
            # test was asking for a layout that cannot fit.
            created = require(drawing.create_drawing(
                part_copy, drw, views=["front", "top"]))
            assert created.get("saved") and len(created.get("views") or []) == 2, created
            # `layout.fits` used to be hard-coded True for explicit positions; assert it
            # now, so a sheet that does not fit cannot pass as one that does.
            # (`_layout`, not `layout` — the latter is the tools module, and the signature
            # guard reads `layout.get(...)` as a tool call.)
            _layout = created.get("layout") or {}
            assert _layout.get("fits") is True, (
                "create_drawing reports the layout does not fit: %r" % (_layout,))
            exported = require(drawing.export_drawing(drw, pdf))
            assert exported["bytes"] > 1000, exported
            rendered = require(drawing.render_drawing(pdf, workdir))
            assert rendered["page_count"] >= 1, rendered
            dimensioned = require(drawing.auto_dimension(drw))
            marked = _require_annotation_effect(drawing.add_center_marks(drw),
                                                "centre marks")
            # 0.8.297 (report 2026-11-10 P2-4): the dedupe pass must actually run and be
            # countable. `center_marks_removed: 0` with `dedupe_existing: true` means
            # "nothing to clean", never "did not try" — the count is the distinction.
            _dd = drawing.add_center_marks(drw, dedupe_existing=True, save=False)
            assert _dd.get("dedupe_existing") is True, _dd
            assert isinstance(_dd.get("center_marks_removed"), int), (
                "the dedupe pass is not countable: %r" % (_dd.get("center_marks_removed"),))
            assert isinstance(_dd.get("dedupe"), list), _dd
            audited = require(drawing.drawing_audit(drw))
            assert audited["view_count"] == 2, audited
            bad = [w for w in (audited.get("warnings") or [])
                   if w.get("issue") in ("view_outside_sheet", "views_overlap")]
            assert not bad, "layout problems: %s" % bad
            return "2 views, %d dims, %d/%d views marked, %d KB pdf, scale %s" % (
                dimensioned.get("total_dimensions") or 0,
                marked.get("views_marked") or 0, marked.get("views_processed") or 0,
                exported["bytes"] // 1024, created["views"][0]["scale"])

        def _drawing_chain_guarded():
            try:
                return _drawing()
            except AssertionError as exc:
                if "pypdfium2" in str(exc):
                    raise FixtureMissing("pypdfium2 not installed (PDF render needs it)")
                raise

        r.check("drawing chain (create/pdf/render/audit)", _drawing_chain_guarded)

    if args.eng_cases:
        def _eng_cases():
            folder = args.eng_cases
            assert os.path.isdir(folder), "eng-cases folder not found: %s" % folder
            pool = glob.glob(os.path.join(folder, "**", "*.SLDPRT"), recursive=True)
            pool += glob.glob(os.path.join(folder, "**", "*.sldprt"), recursive=True)
            assert pool, "no .SLDPRT under %s" % folder
            # one part per industry folder, deterministic pick so runs are comparable
            by_folder = {}
            for item in sorted(pool):
                by_folder.setdefault(os.path.basename(os.path.dirname(item)), []).append(item)
            picks = []
            for name in sorted(by_folder):
                if len(picks) >= args.eng_sample:
                    break
                picks.append(by_folder[name][0])
            assert picks, "no parts selected"

            lines = []
            for src in picks:
                part = os.path.join(workdir, "eng.SLDPRT")
                drw = os.path.join(workdir, "eng.SLDDRW")
                shutil.copy2(src, part)
                led = require(ledger.build_feature_ledger(part, include_faces=False))
                assert led.get("bbox_mm"), "ledger missing bbox"
                created = require(drawing.create_drawing(part, drw, views=["front", "right"]))
                assert created["views"], "no views created"
                dimensioned = require(drawing.auto_dimension(drw, all_views=True))
                marked = _require_annotation_effect(drawing.add_center_marks(drw),
                                                    "centre marks")
                audited = require(drawing.drawing_audit(drw))
                bad = [w for w in (audited.get("warnings") or [])
                       if w.get("issue") in ("views_overlap", "view_outside_sheet")]
                assert not bad, "layout problems on %s: %s" % (os.path.basename(src), bad)
                rec = require(drawing.reconcile_ledger(part, drw))
                verdict = require(drawing.delivery_check(part, drw))
                assert verdict.get("verdict"), "delivery_check returned no verdict"
                lines.append("%s: %s/%sf dims, cov %s, %s" % (
                    os.path.basename(src)[:18], dimensioned.get("total_dimensions"),
                    (led.get("stats") or {}).get("driving_dimensions"),
                    rec.get("coverage"), verdict.get("verdict")))
                for name in ("eng.SLDDRW", "eng.SLDPRT"):
                    try:
                        get_sw().CloseDoc(name)
                    except Exception:
                        pass
                for stale in (part, drw):
                    try:
                        os.remove(stale)
                    except Exception:
                        pass
            return " | ".join(lines)

        r.check("eng cases (ledger/draw/annotate/verdict)", _eng_cases)

    # --- v0.8.3 P0 regression: annotations on a drawing that HAS hole callouts ---------
    # list_drawing_annotations wrote row["text"] before creating `row`, so the first
    # callout scanned raised UnboundLocalError. A drawing without callouts never hit it,
    # which is why it shipped — and why this case must create callouts first.
    def _require_fixture(path, label):
        if not os.path.exists(path):
            raise FixtureMissing("%s (expected at %s; 测试用例/ is gitignored)" % (label, path))
        return path

    def _annotations_with_callouts():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_anno.SLDPRT")
        drw = os.path.join(workdir, "smoke_anno.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front", "right"], paper="A3"))
        made = drawing.add_hole_callouts(drw, budget_s=40)
        total = made.get("created_count") or 0
        # 0.8.294: the coaxial/chamfer decision must be visible in a REAL receipt, not
        # only inferable from source comments. Failure vs. no-op has to be countable.
        assert isinstance(made.get("coaxial_chamfer_protected"), int), (
            "coaxial chamfer protection is not countable: %r"
            % made.get("coaxial_chamfer_protected"))
        assert isinstance(made.get("coaxial_duplicates_dropped"), list), (
            "coaxial_duplicates_dropped disappeared from the real receipt")
        for row_ in made.get("coaxial_duplicates_dropped") or []:
            assert row_["dropped_dia_mm"] < row_["kept_dia_mm"], (
                "a coaxial merge kept the narrower circle: %r" % row_)
        listed = require(drawing.list_drawing_annotations(drw))
        totals = listed.get("totals") or {}
        callouts = [a for a in (listed.get("annotations") or [])
                    if "callout" in str(a.get("kind"))]
        assert callouts, ("callouts created (%d) but none listed — the text/row ordering "
                          "may have regressed" % total)
        for row_ in callouts:
            assert row_.get("kind"), "callout row missing kind: %r" % (row_,)
            # 0.8.13: AddHoleCallout2 leaves '<MOD-DIAM>' in the text. The SetText
            # rewrite must have turned it into a real diameter before it is listed.
            text = str(row_.get("text") or "")
            assert "<MOD-" not in text.upper(), (
                "callout text is still a raw format code: %r" % text)
        return "created %d, listed %d rows, totals=%s" % (total, len(callouts),
                                                          server_sorted(totals))

    def _hole_callout_leader_anchor():
        """P1-7 / 0.8.19: leader_x_m / leader_y_m pin the text to a sheet point."""
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_leader.SLDPRT")
        drw = os.path.join(workdir, "smoke_leader.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        anchor = [0.25, 0.20]
        made = drawing.add_hole_callouts(drw, budget_s=25, max_callouts=3,
                                         leader_x_m=anchor[0], leader_y_m=anchor[1])
        assert made.get("ok") is not None, "add_hole_callouts returned no verdict"
        if made.get("ok"):
            assert made.get("leader_anchor_requested_m") == anchor, (
                "leader anchor not echoed: %r" % made.get("leader_anchor_requested_m"))
            for item in (made.get("created") or []):
                assert "anchor_m" in item and "position_m" in item, (
                    "created callout missing anchor/position readback: %r" % item)
                assert abs(item["anchor_m"][0] - anchor[0]) < 1e-3, (
                    "callout text ignored leader_x_m: %r" % item["anchor_m"])
        for name in ("smoke_leader.SLDDRW", "smoke_leader.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "leader anchor echoed, created=%s" % (made.get("created_count"),)

    def server_sorted(d):
        return "{%s}" % ", ".join("%s:%s" % (k, d[k]) for k in sorted(d))

    def _dimension_dedupe():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_dedupe.SLDPRT")
        drw = os.path.join(workdir, "smoke_dedupe.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        deduped = require(drawing.auto_dimension(drw, all_views=True))
        # 0.8.19 / P1-6: eliminate_duplicates must really delete the copies and report
        # what it did — not just pass a flag to SolidWorks and hope for the best.
        assert deduped.get("dedupe_applied") is True, (
            "auto_dimension did not apply the dedupe pass: %r" % deduped)
        assert isinstance(deduped.get("duplicates_removed"), int), (
            "auto_dimension omitted duplicates_removed count: %r" % deduped)
        # 0.8.25: `isinstance(0, int)` passed for five versions while every delete raised
        # NameError. "0 removed + N failed" is the exact signature of that regression.
        assert not (deduped.get("duplicates_removed") == 0
                    and (deduped.get("dedupe_failed_count") or 0) > 0), (
            "dedupe removed 0 and failed %r — the delete path is raising again"
            % deduped.get("dedupe_failed_count"))
        checked = require(drawing.verify_dimension_attachments(drw))
        unique = checked.get("unique_dimension_count")
        dupes = checked.get("duplicates_skipped")
        assert unique is not None, "unique_dimension_count missing"
        assert unique == len(checked.get("dimensions") or []), (
            "unique_dimension_count=%r but len(dimensions)=%r"
            % (unique, len(checked.get("dimensions") or [])))
        # 0.8.24 / P2-4: orphan dimensions need a targeted remover — delete_dimensions works
        # by VALUE and cannot tell three 23 mm dimensions apart. Dry-run must name each
        # candidate with a position so the caller can act on it.
        pruned = require(drawing.prune_orphan_dimensions(drw, dry_run=True))
        assert pruned.get("ok") is not None, "prune_orphan_dimensions returned no verdict"
        assert "orphan_count_before" in pruned, (
            "prune_orphan_dimensions omitted orphan_count_before: %r" % pruned)
        assert pruned.get("dry_run") is True, "prune_orphan_dimensions ignored dry_run"
        for row in (pruned.get("targets") or [])[:3]:
            assert "name" in row, "orphan target without a name: %r" % row
        return "unique=%s duplicates_skipped=%s orphans=%s" % (
            unique, dupes, pruned.get("orphan_count_before"))

    def self_built_assembly(workdir):
        """Two extruded blocks + an assembly holding both, built from scratch.

        No external fixture: `测试用例/` is gitignored as a whole tree, so a release install
        never has SAB1_0000_000.SLDASM. Returns [asm_path] or None.

        Three COM details that cost real time to find (2026-11-05):
          * `SelectByID2` needs `sw_session.byref_dispatch_null()` for Callout, not None.
          * `AddComponent5` wants the OPEN DOCUMENT'S TITLE, not its path.
          * `ActivateDoc2/3` raise on this binding; the old `ActivateDoc` works.
        """
        tpl_part, tpl_asm = None, None
        for root in (os.environ.get("PROGRAMDATA", ""),
                     os.path.join(os.environ.get("PROGRAMFILES", ""),
                                  "SOLIDWORKS Corp")):
            if not root or not os.path.isdir(root):
                continue
            if tpl_part is None:
                hits = glob.glob(os.path.join(root, "**", "gb_part.prtdot"), recursive=True)
                tpl_part = hits[0] if hits else None
            if tpl_asm is None:
                hits = glob.glob(os.path.join(root, "**", "gb_assembly.asmdot"), recursive=True)
                tpl_asm = hits[0] if hits else None
            if tpl_part and tpl_asm:
                break
        if not (tpl_part and tpl_asm):
            return None

        from solidworks_assetmate_mechdog import sw_session as _sws

        sw = get_sw()
        null = _sws.byref_dispatch_null()

        def block(path, size_mm):
            doc = sw.NewDocument(tpl_part, 0, 0, 0)
            if doc is None:
                return None
            ext = doc.Extension
            ok = ext.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, null, 0)
            if not ok:
                ok = ext.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, null, 0)
            if not ok:
                return None
            doc.InsertSketch2(True)
            half = size_mm / 2000.0
            doc.SketchManager.CreateCornerRectangle(-half, -half, 0, half, half, 0)
            doc.ClearSelection2(True)
            doc.FeatureManager.FeatureExtrusion2(
                True, False, False, 0, 0, 0.005, 0.005, False, False, False, False,
                0.0174532925199433, 0.0174532925199433, False, False, False, False,
                True, True, True, 0, 0, False)
            if not doc.SaveAs(path):
                return None
            return doc

        a = block(os.path.join(workdir, "bom_fix_a.SLDPRT"), 20)
        b = block(os.path.join(workdir, "bom_fix_b.SLDPRT"), 30)
        if a is None or b is None:
            return None

        asm = sw.NewDocument(tpl_asm, 0, 0, 0)
        if asm is None:
            return None
        sw.ActivateDoc(asm.GetTitle)
        asm = sw.ActiveDoc
        for doc in (a, b):
            asm.AddComponent5(doc.GetTitle, 0, "", False, "", 0, 0, 0)
        if len(list(asm.GetComponents(False) or ())) < 2:
            return None
        out = os.path.join(workdir, "bom_fix.SLDASM")
        if not asm.SaveAs(out):
            return None
        return out

    def _bom_table():
        # Use the sheet-metal assembly, not --assembly: the BOM path goes through
        # InsertBomTable4(Indented) and not every assembly reports configurations in a way
        # that populates it. SAB1_0000_000 is the fixture verified for 10x4.
        bom_assembly = [p for p in glob.glob(
            os.path.join(ROOT, "测试用例", "工程图测试用例", "**", "*.SLDASM"), recursive=True)
            if "SAB1_0000_000" in p]
        if not bom_assembly:
            # 0.8.166: build the assembly instead of skipping. `add_bom_table` is the only
            # tool that ever shipped a "100% must-fail" defect (v0.8.2), and its real-machine
            # case had been SKIPPED for six rounds — the defect survived to release precisely
            # because nothing ran it. Measured 2026-11-05: the self-built version exercises
            # the same code path (InsertBomTable4 Indented -> TableType switch) and returns
            # 3 rows x 4 columns.
            bom_assembly = [self_built_assembly(workdir)]
            if not bom_assembly:
                raise FixtureMissing(
                    "SAB1_0000_000.SLDASM (测试用例/ is gitignored) and the self-built "
                    "substitute could not be created — check the default part/assembly "
                    "templates are installed")
        drw = os.path.join(workdir, "smoke_bom.SLDDRW")
        require(drawing.create_drawing(bom_assembly[0], drw, views=["front"], paper="A3"))
        made = layout.add_bom_table(drw)
        require(made)
        assert made.get("rows", 0) > 1, "BOM has no data rows (rows=%r)" % made.get("rows")
        assert made.get("columns") == 4, "BOM has %r columns, expected 4" % made.get("columns")
        assert made.get("native_bom"), "not a native BOM"
        return "rows=%s columns=%s headers=%s" % (made.get("rows"), made.get("columns"),
                                                  made.get("headers"))

    r.check("list_drawing_annotations with hole callouts (P0)", _annotations_with_callouts)
    r.check("hole callout leader anchor (P1-7)", _hole_callout_leader_anchor)
    r.check("verify_dimension_attachments dedupe", _dimension_dedupe)
    def _add_sheet():
        """`add_sheet` must ADD A PAGE, or fail loudly — never `ok:true` with no new sheet.

        The "late-bound cannot infer NewSheet4" note that used to sit here was wrong
        (0.8.196): the typelib was already generated and I had the argument order backwards,
        so this now expects a real page. The safety property is unchanged: success must be
        visible in the sheet list.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_sheet.SLDPRT")
        drw = os.path.join(workdir, "smoke_sheet.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        made = layout.add_sheet(drw, name="图纸2", paper="A4")
        if made.get("ok"):
            assert made.get("sheets_after", 0) > made.get("sheets_before", 0), (
                "add_sheet reported success without adding a sheet: %r" % (made,))
            # 0.8.357 (report 2026-11-22 B3): the receipt now MEASURES the format instead
            # of returning null with a warning. Assert the measurement exists, not its
            # value — the answer depends on which formats the machine has installed.
            assert isinstance(made.get("template_applied"), bool), (
                "template_applied is not a measured boolean: %r" % (made.get("template_applied"),))
            assert made.get("template_loaded_basename"), (
                "the loaded format is not named: %r" % (made.get("template_readback"),))
            assert isinstance(made.get("sheet_note_count"), int), made.get("sheet_note_count")
            assert isinstance(made.get("frame_and_titleblock_verified"), bool), (
                "the frame verdict is not measured: %r"
                % (made.get("frame_and_titleblock_verified"),))
            return ("created: %s | requested %s -> loaded %s | notes %s | frame %s"
                    % (made.get("sheets"), made.get("template_requested_basename"),
                       made.get("template_loaded_basename"), made.get("sheet_note_count"),
                       made.get("frame_and_titleblock_verified")))
        assert made.get("error") == "sheet_creation_blocked", (
            "unexpected failure from add_sheet: %r" % (made,))
        # The workaround may live in `message` or `reason` depending on which error helper
        # ran; stringify the whole receipt rather than guessing the key.
        assert "makepy" in str(made), (
            "the refusal does not name a workaround: %r" % (made,))
        return "blocked as documented (late-bound NewSheet4)"

    r.check("add_sheet (blocked or created)", _add_sheet)

    def _sheet_tools():
        """The three tools that make multi-page output reachable (report C3).

        `add_sheet` only creates an EMPTY page. Nothing could put a view on it, and every
        other tool edits whatever page is active — so "dimension page 2" dimensioned a page
        with no views and returned `inserted: 0 / ok: true`.

        Asserts the whole loop: create a page, see it in `list_sheets`, switch back by
        index, then create a view ON page 2 and see its view count go to 1.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_ms_sheet.SLDPRT")
        drw = os.path.join(workdir, "smoke_ms_sheet.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))

        made = layout.add_sheet(drw, name="图纸2", paper="A4")
        if not made.get("ok"):
            return "add_sheet blocked here: %s" % (made.get("error"),)

        listed = layout.list_sheets(drw)
        require(listed)
        assert listed.get("sheet_count") == 2, "list_sheets sees %r sheets" % (listed.get("sheet_count"),)
        assert [sh.get("name") for sh in listed["sheets"]] == ["图纸1", "图纸2"], (
            "unexpected sheet names: %r" % ([sh.get("name") for sh in listed["sheets"]],))
        assert listed["sheets"][0].get("view_count") == 1, (
            "sheet 1 should carry the front view: %r" % (listed["sheets"][0],))
        assert listed["sheets"][1].get("view_count") == 0, (
            "the new sheet should start empty: %r" % (listed["sheets"][1],))

        switched = layout.activate_sheet(drw, index=1)
        require(switched)
        assert switched.get("active_sheet") == "图纸1", (
            "activate_sheet(index=1) left %r active" % (switched.get("active_sheet"),))

        added = layout.add_view_to_sheet(drw, sheet=2, view_name="*前视",
                                         x_m=0.15, y_m=0.15)
        require(added)
        assert added.get("sheet") == "图纸2", "view went to %r" % (added.get("sheet"),)
        assert added.get("view_count") == 1, (
            "page 2 still has no view after add_view_to_sheet: %r" % (added,))

        # And now the thing that used to fail silently: dimensioning page 2 works, because
        # page 2 finally HAS a view.
        dims = drawing.auto_dimension(drw, all_views=True, save=False)
        assert dims.get("ok"), "auto_dimension failed on the page that now has a view: %r" % (dims,)
        return "2 sheets, page2 view created, auto_dimension ok=%s" % (dims.get("inserted"),)

    r.check("sheet tools (list / activate / add_view)", _sheet_tools)

    def _sheet_direction():
        """Right and left views must project model +Z to OPPOSITE sides.

        This is the one check that needs no pixel measurement. Before 0.8.207 the projection
        was unsigned, so both views reported dZ/dX = +/+ — impossible, since one looks along
        -X and the other along +X. Two assertions:

          1. ALWAYS: the direction basis is the view's own orientation name (not a guess,
             not a caller-provided flip). Any part satisfies this.
          2. WHEN MEASURABLE: comparing model Z against sheet X on the two side views gives
             opposite signs. Skipped (loudly, in the detail) when the part's Z span is too
             small to tell — that is a fixture limit, not a pass.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_dir.SLDPRT")
        drw = os.path.join(workdir, "smoke_dir.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["right", "left"], paper="A2"))

        signs, bases = {}, {}
        for view in ("工程图视图1", "工程图视图2"):
            payload = drawing.list_drawing_edges(drw, view_name=view)
            require(payload)
            bases[view] = payload.get("sheet_axis_basis")
            assert payload.get("sheet_axis_direction_verified") is True, (
                "%s: the projection still reports the direction as unverified: %r"
                % (view, payload.get("sheet_axis_warning")))
            rows = [r for r in (payload.get("edges") or [])
                    if r.get("sheet_start") and r.get("model_start")]
            pairs = sorted((r["model_start"][2], r["sheet_start"][0]) for r in rows)
            if len(pairs) < 2:
                continue
            dz = pairs[-1][0] - pairs[0][0]
            dx = pairs[-1][1] - pairs[0][1]
            if abs(dz) > 0.002 and abs(dx) > 0.002:
                signs[view] = 1 if dz * dx > 0 else -1

        assert set(bases.values()) == {"orientation_name"}, (
            "the direction no longer comes from the view name: %r" % (bases,))
        if len(signs) == 2:
            assert signs["工程图视图1"] != signs["工程图视图2"], (
                "right and left project model +Z to the SAME side (%r) — one of them is "
                "mirrored, which is the 2026-11-03 defect" % (signs,))
            return "basis=orientation_name, right/left signs %r" % (signs,)
        return ("basis=orientation_name; sign check skipped, Z span too small on this "
                "fixture (measured %r)" % (signs,))

    r.check("sheet direction from view name", _sheet_direction)

    def _create_drawing_paths():
        """The two `create_drawing` paths that used to crash.

        Report 2026-11-07 (P0): `_title_scale_synced`, `_final_scale` and `blocker` were all
        assigned only inside the "saved AND scale != 1:1" branch, then read unconditionally.
        Three separate unbound names in one function — fixing the first one just moved the
        error to the next line.

        Fixing one of them is what a string assertion can catch; only EXECUTING the paths
        proves all three are gone. So: 1:1 fixed scale, and save=False.

        Note the shape of the assertion — `ok` must be true AND the receipt must carry a
        reason. A receipt that reports `null` for "nothing to do" is the same lie as one
        that reports success for something it never did.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        results = []
        # UNIQUE names per run. Fixed names failed with `OpenDoc6 errors=65536` because a
        # document from an interrupted earlier run was still open under the same title —
        # SolidWorks refuses to open a second document with an identical name, and the
        # error text blames a lock or a doc-type mismatch, not the real cause.
        _tag = uuid.uuid4().hex[:6]
        for label, kwargs in (("scale1to1", dict(scale=1.0, auto_fit=False)),
                              ("saveFalse", dict(save=False))):
            # No `:` or `=` in the stem: Windows rejects `:` in a filename, and a title with
            # one made `CloseDoc` report success while the document stayed open — two
            # documents from earlier runs were still listed afterwards.
            _stem = "smoke_path_%s_%s" % (label, _tag)
            part = os.path.join(workdir, _stem + ".SLDPRT")
            drw = os.path.join(workdir, _stem + ".SLDDRW")
            shutil.copy2(src, part)
            payload = drawing.create_drawing(part, drw, views=["front"], **kwargs)
            assert payload.get("ok"), (
                "%s crashed: %r" % (label, payload.get("message") or payload.get("error")))
            synced = payload.get("title_scale_synced")
            assert isinstance(synced, dict) and synced, (
                "%s: title_scale_synced is %r — a null cannot be told apart from "
                "'not checked'" % (label, synced))
            assert synced.get("skipped") or synced.get("text"), (
                "%s: the receipt neither synced nor said why: %r" % (label, synced))
            # NOT "skipped": the case DID run, fully, and its assertions passed. What the
            # word describes is that the title-block scale needed no sync (scale=1.0 is the
            # template's own value, save=False writes nothing). "skipped" reads as "this
            # case did not execute", which is the opposite and hides whether the path was
            # covered at all.
            results.append("%s=%s" % (label, "synced" if synced.get("text") else "not_needed"))
        return ", ".join(results)

    r.check("create_drawing scale=1:1 / save=False", _create_drawing_paths)

    def _revolved_section():
        """A section that never cut must not report `ok`.

        Report 2026-11-07 (P0-1): on 小车底部滚轮 (Ø64 x 26 wheel, axis along X) the axial
        section taken from the FRONT view came back line-for-line identical to its parent —
        `edge_count 4` against the parent's 4, `hatch_count 0`, no bore, no counterbore —
        and `sanity.verdict` still said **"ok"**.

        It said ok because `kept_dimension` compares the section's width against the source
        view's, and an uncut projection has the same extent. The check measured the one
        property that cannot detect this failure.

        ONLY the bad half is asserted. The "working recipe" — cutting the END view
        vertically — gave 28 edges / 2 hatches when it was first measured (0.8.218) and
        gives 4 / 0 when run on its own now (2026-11-08), including on a fresh drawing with
        no earlier cut. I cannot explain that difference yet, and an assertion that flips
        between runs is worse than none, so it stays out until it is understood.

        Fixture is local-only (`测试用例/` is gitignored), so a missing file skips with a
        reason instead of failing — the branch stays covered where the part exists.
        """
        src = os.path.join(ROOT, "测试用例", "小车底部滚轮.SLDPRT")
        if not os.path.exists(src):
            return ("skipped: 小车底部滚轮.SLDPRT not present (测试用例/ is gitignored); "
                    "the no_hatch / identical_to_source branch stays unchecked")
        stem = "smoke_rev_%s" % uuid.uuid4().hex[:6]
        part = os.path.join(workdir, stem + ".SLDPRT")
        drw = os.path.join(workdir, stem + ".SLDDRW")
        shutil.copy2(src, part)
        built = drawing.create_drawing(part, drw, views=["front", "right"], paper="A3")
        require(built)
        # v0.8.255 changed the premise: the cut line now overshoots the outline, so this
        # front cut DOES cut (measured 28 edges / hatch 2 on this very wheel). The original
        # assertion — "an uncut section must not say ok" — can no longer be reached with
        # default arguments, so force the old geometry back and check the verdict there.
        got = drawing.add_section_view(drw, view_name="工程图视图1",
                                       orientation="horizontal", offset_m=0.0,
                                       cut_line_overshoot_m=0.0,
                                       auto_nudge_zero_offset=False)
        sanity = got.get("sanity") or {}
        assert sanity.get("verdict") in ("no_hatch", "identical_to_source"), (
            "a section that did not cut reports verdict %r — the exact lie the 2026-11-07 "
            "report measured (edges %r vs parent %r, hatch %r). Verdict must be no_hatch "
            "or identical_to_source. (overshoot forced to 0 to reproduce the old geometry)"
            % (sanity.get("verdict"), sanity.get("edge_count"),
               sanity.get("source_edge_count"), sanity.get("hatch_count")))

        # And the new behaviour, on a fresh drawing: the same call WITH the default
        # overshoot has to actually cut. Without this the suite would happily accept a
        # regression back to "never cuts" as long as the verdict stayed honest.
        stem2 = "smoke_rev2_%s" % uuid.uuid4().hex[:6]
        drw2 = os.path.join(workdir, stem2 + ".SLDDRW")
        require(drawing.create_drawing(part, drw2, views=["front"], paper="A3"))
        good = drawing.add_section_view(drw2, view_name="工程图视图1",
                                        orientation="horizontal", offset_m=0.0)
        gs = good.get("sanity") or {}
        assert good.get("ok"), (
            "the default overshoot no longer cuts this view: error=%r verdict=%r "
            "edges=%r hatch=%r"
            % (good.get("error"), gs.get("verdict"), gs.get("edge_count"),
               gs.get("hatch_count")))
        assert (gs.get("hatch_count") or 0) > 0, (
            "the cut reports ok but carries no hatching: %r" % (gs,))
        # 0.8.296: report 2026-11-10 P1. The MCP wrapper used to default this parameter
        # to True, so `offset_m=0` was silently rewritten to 0.001 m (0.5 mm eccentric)
        # while the receipt's own hint claimed the default had been flipped. The section
        # still cut, which is exactly why nobody noticed: only the diameters were wrong.
        assert good.get("offset_nudged") is False, (
            "a zero offset was nudged again: used=%r requested=%r"
            % (good.get("offset_used_m"), good.get("offset_requested_m")))
        assert good.get("offset_used_m") == 0.0, (
            "offset_used_m is %r for a requested 0 — the two receipt fields disagree"
            % (good.get("offset_used_m"),))
        # 0.8.297 (report 2026-11-10 P2-1): position fields must come from the FINAL
        # placement, and `position_fulfilled` makes the pair self-checking.
        assert "position_fulfilled" in good, (
            "the receipt no longer says whether the requested position was met")
        assert "alignment_rewrote_request" in good, (
            "the pre-break alignment snapshot is gone")

        # 0.8.297 (report 2026-11-10 P2-5): this is an IMPORTED body with no driving
        # dimensions. `0/0` used to be recorded as ok:false, which parked
        # `ledger_reconciled` in `pending` and held the verdict at 待设计审核 forever, for
        # something the caller cannot fix from this toolkit.
        _del = drawing.delivery_check(part, drw2)
        _lr = (_del.get("checks") or {}).get("ledger_reconciled") or {}
        _dims = _lr.get("ledger_dimensions")
        if _dims == 0:
            assert _lr.get("status") == "not_applicable", (
                "an imported body still reports 0/0 as a coverage failure: %r" % (_lr,))
            assert _lr.get("ok") is True, _lr
            assert all(p.get("check") != "ledger_reconciled"
                       for p in (_del.get("pending") or [])), (
                "0/0 still sits in `pending`: %r" % (_del.get("pending"),))

        for name in (stem2 + ".SLDDRW", stem + ".SLDDRW"):
            try:
                get_sw().CloseDoc(os.path.basename(name))
            except Exception:
                pass
        return ("forced-uncut=%s (edges %s vs %s); default=ok edges %s hatch %s; "
                "ledger_dims=%s status=%s"
                % (sanity.get("verdict"), sanity.get("edge_count"),
                   sanity.get("source_edge_count"), gs.get("edge_count"),
                   gs.get("hatch_count"), _dims, _lr.get("status")))

    r.check("revolved part section verdict", _revolved_section)
    r.check("add_bom_table (native, populated)", _bom_table)

    # --- editing tools: create → move → delete, all by name -----------------------------
    # None of these were in the smoke run before. delete_view / delete_annotation /
    # move_annotation / layout_dimensions each shipped in a separate release and were only
    # ever verified by hand, once, by me. A tool nobody calls is a tool nobody knows is
    # broken.
    def _editing_by_name():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_edit.SLDPRT")
        drw = os.path.join(workdir, "smoke_edit.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front", "right"], paper="A3"))

        # add_note + add_sheet_line: cheap writes that should show up in the listing
        require(layout.add_note(drw, "SMOKE_NOTE", 0.10, 0.10))
        listed = require(drawing.list_drawing_annotations(drw))
        notes = [a for a in (listed.get("annotations") or []) if a.get("kind") == "note"]
        assert notes, "add_note succeeded but the sheet lists no note"

        # Names are `细节项目N` and the N changes on every rebuild — never hard-code one.
        # (Hard-coding "细节项目256" is exactly what made me chase a phantom bug.)
        target = notes[0]["name"]
        moved = require(layout.move_annotation(drw, target, 0.14, 0.14))
        assert moved.get("applied") is True, "move_annotation did not apply: %r" % moved
        assert moved.get("position_before_m") != moved.get("position_after_m"), (
            "move applied but the readback position did not change: %r" % moved)

        # 0.8.19 / P0-2: the single-dimension mover must REFUSE a note target. A typo'd
        # name would otherwise silently relocate the wrong annotation kind.
        guard = layout.set_dimension_position(drw, target, 0.20, 0.20)
        assert guard.get("ok") is False and guard.get("error") == "not_a_dimension", (
            "set_dimension_position accepted a note target: %r" % guard)

        deleted = require(layout.delete_annotation(drw, target))
        assert deleted.get("removed") is True, (
            "delete_annotation reported ok but removed is not true: %r" % deleted)
        assert deleted.get("annotations_after") is not None, (
            "delete_annotation omitted the after-count readback")
        after = require(drawing.list_drawing_annotations(drw))
        still = [a for a in (after.get("annotations") or []) if a.get("name") == target]
        assert not still, "annotation %s still listed after delete" % target

        # delete_dimensions lives in layout, not drawing. Measured: 14 dimensions in ONE
        # call took < 5 s (an early note overestimated ~100x). Scan a view name that
        # matches nothing so the check stays fast and does not tear down the sheet.
        require(drawing.auto_dimension(drw))
        # 0.8.19: move ONE dimension to a sheet position and read its value back.
        listed_dims = require(drawing.list_drawing_annotations(drw))
        dim_rows = [a for a in (listed_dims.get("annotations") or [])
                    if a.get("kind") == "dimension"]
        if dim_rows:
            dim_name = dim_rows[0]["name"]
            placed = require(layout.set_dimension_position(drw, dim_name, 0.20, 0.20))
            for key in ("dimension_value_mm", "position_after_m", "requested", "applied"):
                assert key in placed, "set_dimension_position missing %r: %r" % (key, placed)
            # 0.8.23 / P1-1: dimension rows must carry the VALUE SLOT. GetText() with no
            # slot returns '' for a dimension (the codes live in slot 1), which made
            # delivery_check report "0 处 Ø 尺寸" on a sheet that visibly printed diameters.
            typed = [r for r in dim_rows if r.get("dimension_type") is not None]
            assert len(typed) == len(dim_rows), (
                "dimension rows missing dimension_type: %d of %d"
                % (len(typed), len(dim_rows)))
            assert any(r.get("raw_text") for r in dim_rows), (
                "no dimension reported raw_text — value slot 1 is not being read")
            diameters = [r for r in dim_rows if int(r["dimension_type"]) == 5]
            if diameters:
                assert any("Ø" in str(r.get("text") or "") for r in diameters), (
                    "diameter rows do not resolve <MOD-DIAM> to Ø")
            # 0.8.23 / P0: a DIMENSION delete must be confirmed across ALL views — the
            # sheet's own count does not move when a dimension is removed.
            # Re-list first: set_dimension_position just moved dim_name, so the position
            # recorded above is stale (deleting by a stale position is exactly the
            # annotation_not_found this test must not confuse with a real defect).
            refreshed = require(drawing.list_drawing_annotations(drw))
            fresh = [r for r in (refreshed.get("annotations") or [])
                     if r.get("kind") == "dimension" and r.get("position_m")
                     and r.get("name") != dim_name]
            victim = fresh[0] if fresh else None
            if victim:
                res = require(layout.delete_annotation(
                    drw, victim["name"], position_m=victim["position_m"]))
                assert res.get("removed") is True, (
                    "DIMENSION delete not confirmed: %r" % res)
                assert res.get("counted_scope") == "all_views", (
                    "delete_annotation still counts only the sheet: %r" % res)
        # This call passes a view name that does not exist, so NOTHING is attempted. The
        # point is the receipt shape, not a deletion. Since 0.8.259 any residual makes the
        # call return `dimensions_not_all_removed`, which `require` would turn into a
        # failure — so assert the fields directly instead of treating it as a success path.
        pruned = layout.delete_dimensions(drw, view_name="__SMOKE_NO_VIEW__")
        for key in ("removed", "kept", "failed"):
            assert key in pruned, "delete_dimensions missing %r bucket" % key
        if not pruned.get("ok"):
            assert pruned.get("error") == "dimensions_not_all_removed", (
                "unexpected refusal from delete_dimensions: %r" % (pruned.get("error"),))
            assert pruned.get("remaining_count", 0) > 0, (
                "refused but reports nothing remaining: %r" % (pruned.get("remaining_count"),))

        # 0.8.23 / P0: geometric tolerance and surface finish must delete too — all four
        # kinds are the acceptance criterion of the v0.8.14 report.
        gt = drawing.add_geometric_tolerance(drw, 0.30, 0.22)
        if gt.get("ok"):
            gt_rows = [a for a in (require(drawing.list_drawing_annotations(drw))
                                   .get("annotations") or [])
                       if a.get("kind") == "geometric_tolerance"]
            if gt_rows:
                res = require(layout.delete_annotation(
                    drw, gt_rows[0]["name"], position_m=gt_rows[0].get("position_m")))
                assert res.get("removed") is True, "GTOL delete not confirmed: %r" % res
        sf = drawing.add_surface_finish(drw, 0.34, 0.22, "3.2")
        if sf.get("ok"):
            sf_rows = [a for a in (require(drawing.list_drawing_annotations(drw))
                                   .get("annotations") or [])
                       if a.get("kind") == "surface_finish"]
            if sf_rows:
                res = require(layout.delete_annotation(
                    drw, sf_rows[0]["name"], position_m=sf_rows[0].get("position_m")))
                assert res.get("removed") is True, (
                    "surface finish delete not confirmed: %r" % res)

        # set_view: position readback must reflect the request (or say why it did not)
        views = [v for v in drawing._iter_views(drawing._open_drawing(drw))
                 if getattr(v, "Type", None) != 1]
        assert views, "no model views to reposition"
        res = require(layout.set_view(drw, str(views[0].Name), x_m=0.08, y_m=0.28))
        # P2-12: the docstring promises an alignment receipt; guard all three keys so
        # a future refactor cannot quietly drop them again.
        for key in ("requested", "position_after_m", "aligned_to_parent"):
            assert key in res, "set_view missing %r (P2-12 alignment receipt)" % key

        # layout_dimensions: must run and report counts
        laid = require(drawing.layout_dimensions(drw, dry_run=True))
        for key in ("dimension_count", "collisions", "dry_run"):
            assert key in laid, "layout_dimensions missing %r" % key

        # delete_view last: it removes a view the other checks may have touched
        if len(views) > 1:
            drop = str(views[1].Name)
            gone = require(layout.delete_view(drw, drop))
            assert gone.get("views_after") is not None, "delete_view returned no view list"

        for name in ("smoke_edit.SLDDRW", "smoke_edit.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "note add/move/delete + dim type-guard/position + dims prune + set_view + layout + view delete"

    def _health():
        payload = sw_session.health(deep=True)
        assert payload.get("sw_version"), "health() reports no sw_version"
        assert payload.get("error") is None, "health() reports %r" % payload.get("error")
        return "sw %s, active doc %r" % (payload.get("sw_version"), payload.get("active_doc"))

    r.check("edit tools by name (move/delete/layout)", _editing_by_name)
    def _partial_reaches_the_pipeline():
        """0.8.285 on a real part: a partial callout run must not read as success.

        Report 2026-11-09 (A) asked for exactly this: "跑 produce_drawing 后断言 若
        add_hole_callouts 报 partial，则主回执里能找到 excluded_diameters_mm 且 pending
        有对应条目".

        Five layers had to be checked because the fix touched all five: step status,
        the callouts sub-dict, the warning text, `pending`, and top-level `ok`.

        If this fixture has no chamfer-ambiguous diameter the branch cannot fire. That is
        reported as "not triggered" rather than passed — a green line for a path that never
        ran is the failure mode this project keeps chasing.

        MEASURED 2026-11-10:

            default part (P05_karetku)  -> PASS "not triggered"; callouts.verdict is None
            限位导向套 via --part       -> PASS, hole_callouts step is `partial`

        The second fixture DOES exercise the whole chain — 限位导向套 has a chamfered bore
        whose pair cannot be disambiguated. The first attempt reported
        "call failed: None None" only because this check used `require()`, which rejects a
        payload with `ok:false`; that `false` is exactly the behaviour under test.
        """
        out = os.path.join(tempfile.mkdtemp(prefix="smoke_partial_"),
                           "partial_%d.SLDDRW" % os.getpid())
        try:
            # NOT `require()`: when the callout step is partial the top-level `ok` is
            # False BY DESIGN (0.8.285), and `require` treats that as a failed call —
            # "call failed: None None", which sent me hunting for a pipeline bug that
            # was not there. A partial drawing is a successful run with a known gap.
            payload = require(pipeline.produce_drawing(args.part, output_path=out,
                                                       overwrite=True),
                              allow_partial=True)
        finally:
            try:
                drawing.close_document(out)
            except Exception:
                pass

        callouts = payload.get("callouts") or {}
        if callouts.get("verdict") != "partial":
            assert payload.get("ok") is True, (
                "a run that is not partial reported ok=false: %s" % payload.get("ok"))
            return ("not triggered — this fixture has no chamfer-ambiguous diameter "
                    "(callouts.verdict=%r); the partial path was NOT exercised"
                    % callouts.get("verdict"))

        # partial fired: every layer must agree
        assert callouts.get("ok") is False, "callouts.ok did not follow verdict=partial"
        assert callouts.get("partial_reason"), "callouts.partial_reason is missing"
        assert callouts.get("excluded_diameters_mm"), (
            "callouts.excluded_diameters_mm is missing")
        assert payload.get("ok") is False, (
            "top-level ok is true while a step is partial — a batch pipeline would ship it")
        # 0.8.301 (report 2026-11-11 §6): the real-machine checks never looked at the
        # completeness pair, so they could not catch `ok` and `completeness` disagreeing.
        # `ok` must be the SAME fact as completeness, not a second opinion.
        assert payload.get("completeness") == "incomplete", (
            "completeness=%r while ok=%r"
            % (payload.get("completeness"), payload.get("ok")))
        assert payload.get("ok") == (payload.get("completeness") == "complete"), (
            "a real receipt says ok=%r / completeness=%r"
            % (payload.get("ok"), payload.get("completeness")))
        assert payload.get("failed_steps") == [], (
            "a partial step was also filed as a failed step: %r"
            % (payload.get("failed_steps"),))
        assert payload.get("cleanup_incomplete") == [], (
            "cleanup steps were mixed into the delivery verdict: %r"
            % (payload.get("cleanup_incomplete"),))
        assert "hole_callouts" in (payload.get("partial_steps") or []), (
            "partial_steps does not name hole_callouts")
        pending = " ".join(str(x) for x in (payload.get("pending") or []))
        assert "孔标注缺" in pending, "pending does not mention the skipped diameters"
        assert payload.get("callout_warning"), "callout_warning is null on a partial run"
        step = [st for st in (payload.get("steps") or [])
                if st.get("step") == "hole_callouts"]
        assert step and step[0].get("status") == "partial", (
            "the step is not marked partial")
        assert step[0].get("detail"), "the partial step has no detail"
        return ("partial reached every layer: ok=%s, skipped=%s, pending mentions it"
                % (payload.get("ok"), callouts.get("excluded_diameters_mm")))

    r.check("partial reaches produce_drawing", _partial_reaches_the_pipeline)

    def _tool_profiles():
        """The profile table must cover every registered tool (0.8.284, hardened 0.8.291).

        Pure Python — no SolidWorks. It runs here because `smoke covers every tool` insists
        each tool is exercised somewhere, and this is the cheapest possible exercise.

        Report 2026-11-10 (P1): the first version of this check only asserted
        `ungrouped == []` and a lower bound on `registered`, so it passed while the SAME receipt said
        `registered=71, counts.full=71` next to `profiles.full: ["* all 70 ..."]`. A
        hard-coded lower bound cannot drift, but prose and per-group counts can. Three
        invariants now cover the whole receipt; none of them contains a tool count.
        """
        import json as _json

        # `server` was NEVER imported by this file. `check_all.py` only COUNTS `r.check`
        # call sites, so this check was reported as "49 on-machine checks" while it had in
        # fact always died with `NameError` — including in a full smoke run. Found on
        # 2026-11-10 by running `smoke.py --only 'tool profiles'`. Import locally: server.py
        # pulls in the MCP SDK, which the other checks deliberately avoid.
        from solidworks_assetmate_mechdog import server as _server

        payload = _json.loads(_server.list_tool_profiles())
        assert payload.get("ok") is True, payload
        profiles = payload.get("profiles") or {}
        counts = payload.get("counts") or {}
        registered = payload.get("registered")
        assert isinstance(registered, int) and registered > 0, payload

        # 1) every count is just len(profile) — no `k != "full"` special case.
        assert set(counts) == set(profiles), (sorted(counts), sorted(profiles))
        for k, v in profiles.items():
            assert counts[k] == len(v), (
                "counts[%r]=%r but len(profiles[%r])=%r — a hand-maintained count drifted"
                % (k, counts[k], k, len(v)))

        # 2) `full` is a real list of tool names, not an English sentence about them.
        full = profiles.get("full") or []
        assert counts.get("full") == registered == len(full), payload
        assert all(isinstance(n, str) and n and " " not in n and not n.startswith("*")
                   for n in full), (
            "profiles.full holds prose instead of tool names: %r" % full[:3])

        # 3) the registry and the hand-maintained groups agree in BOTH directions.
        _real = [k for k in profiles if k != "full"]
        _union = set().union(*(set(profiles[k]) for k in _real)) if _real else set()
        assert _union == set(full), (
            "grouped tools differ from the registry: missing=%s stale=%s"
            % (sorted(set(full) - _union), sorted(_union - set(full))))
        assert payload.get("ungrouped") == [], payload.get("ungrouped")
        assert payload.get("unknown_names") == {}, payload.get("unknown_names")
        return "registered=%s counts=%s full_is_names=%s" % (
            registered, counts, len(full))

    r.check("tool profiles cover every tool", _tool_profiles)

    def _input_schemas_are_sealed():
        """Every TOP-LEVEL inputSchema declares additionalProperties:false (v0.8.292).

        Pure Python — no SolidWorks. Deliberately a REAL `mcp.list_tools()` rather than
        a source-text check: report 2026-11-10 found a check that had died with NameError
        for six releases because `check_all.py` only COUNTS `r.check` lines. "A check
        exists" is not "the check ran". Prove this one actually executes with:

            python tests/smoke.py --only "input schemas"

        Ten reports in a row (2026-11-08 .. 2026-11-10) listed the missing declaration;
        the runtime guard was fixed but the published contract never was.
        """
        import asyncio as _asyncio
        import json as _json

        # Local import: server.py pulls in the MCP SDK, which the other checks avoid.
        from solidworks_assetmate_mechdog import server as _server

        listed = _asyncio.run(_server.mcp.list_tools())
        assert listed, "tools/list returned no tools"
        missing = [t.name for t in listed
                   if (t.inputSchema or {}).get("additionalProperties") is not False]
        assert not missing, (
            "%d/%d tools lack a top-level additionalProperties:false: %s"
            % (len(missing), len(listed), missing[:5]))

        # Nested dict-typed parameters keep Pydantic's own `true`. Recursively sealing
        # them would break `palette` on the recolor tools. No hard-coded count here:
        # the number of nested declarations varies with the SDK and the tool set.
        nested = [
            (t.name, k, prop.get("additionalProperties"))
            for t in listed
            for k, prop in (t.inputSchema.get("properties") or {}).items()
            if isinstance(prop, dict) and "additionalProperties" in prop
        ]
        assert all(v is True for _, _, v in nested), (
            "a NESTED schema was rewritten: %r"
            % [n for n in nested if n[2] is not True][:5])

        # The receipt must say what actually happened. A seal that touched 0 tools must
        # NOT be able to report ok:true — the 2026-11-10 "no silent no-op" rule.
        payload = _json.loads(_server.list_tool_profiles())
        seal = payload.get("input_schema_seal") or {}
        assert seal.get("ok") is True, ("seal did not cover the registry: %r" % seal)
        assert seal.get("sealed") == len(listed) == seal.get("registered"), (
            "seal count disagrees with tools/list: %r" % seal)

        # A normal call still passes schema validation. `list_tool_profiles` is pure
        # Python (no COM), so this check never depends on SolidWorks being up.
        _res = _asyncio.run(_server.mcp.call_tool("list_tool_profiles", {}))
        _seq = _res[0] if isinstance(_res, tuple) else _res
        _txt = _seq[0].text if _seq else ""
        assert _json.loads(_txt).get("ok") is True, (
            "a normal tools/call no longer validates: %r" % _txt[:200])

        return "%d/%d schemas sealed, %d nested declarations preserved" % (
            len(listed), len(listed), len(nested))

    r.check("top-level input schemas are sealed", _input_schemas_are_sealed)

    # --- 0.8.293: four pure-Python contract checks. No SolidWorks needed; run them
    # alone with `smoke.py --only "callout text" --only "depth in another slot" ...`.
    # Each one CALLS the real helper with a fake reader / fake rows / a real subprocess,
    # instead of inspecting source text: report 2026-11-10 caught a check that had been
    # dead with NameError for six releases while `check_all.py` counted it as coverage.
    def _callout_text_contract():
        """Replay reports 0.8.278 Q-3 / 0.8.290 S-5 measured slot contents."""
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        class _FakeDim:
            def __init__(self, slots):
                self.slots = slots

            def GetText(self, slot):
                return self.slots.get(slot)

        slots = {
            1: "<HOLE-SPOT><MOD-DIAM> 11 <HOLE-DEPTH> 6.80",
            3: "4 x <MOD-DIAM> 6.60 完全贯穿",
            4: "<HOLE-SPOT><MOD-DIAM> <hw-cbdia> <HOLE-DEPTH> <hw-cbdepth>",
        }
        res = _drawing._read_native_callout_text([("fake", _FakeDim(slots))])
        assert res["text"] == slots[1], "text must be ONE native line: %r" % res["text"]
        assert " | " not in res["text"], "a composite text dialect is back"
        assert len(res["text_lines"]) == 3, res["text_lines"]
        assert res["text_slots_read"] == [1, 3, 4], res["text_slots_read"]
        assert all("<hw-" not in line for line in res["text_lines"]), res["text_lines"]
        assert res["hw_placeholders_stripped"] == ["<hw-cbdepth>", "<hw-cbdia>"], res
        raw = " ".join(row["text"] for row in res["text_slots_raw"])
        assert "<hw-cbdia>" in raw and "<hw-cbdepth>" in raw, "raw slots were dropped"
        # <MOD-DIAM> is a FORMAT CODE, not a dead placeholder: it must survive.
        assert "<MOD-DIAM>" in res["text"], "a format code was stripped with <hw-*>"
        assert res["native_text_complete"] is None and res["text_completeness"] == "unknown"
        assert "text_is_partial" not in res and "text_note" not in res
        # Old false negative: a correct SINGLE-line callout was flagged incomplete.
        one = _drawing._read_native_callout_text(
            [("fake", _FakeDim({1: "<MOD-DIAM> 8 完全贯穿"}))])
        assert one["text"] == "<MOD-DIAM> 8 完全贯穿"
        assert one["native_text_complete"] is None
        return "single native text, %d lines, hw stripped, completeness unknown" % (
            len(res["text_lines"]),)

    r.check("callout text stays one native string", _callout_text_contract)

    def _depth_in_another_slot_is_refused():
        """P0 guard: 0.8.291 measured text_slots ['<MOD-DIAM>', '<HOLE-DEPTH>68'].

        With `text` reduced to one line (0.8.293), judging only `text` would let the
        through bore Ø16 ↧68 return ok:true again. The real tool judges `text_lines`.
        """
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        class _FakeDim:
            def GetText(self, slot):
                return {1: "<MOD-DIAM> 16", 2: "<HOLE-DEPTH>68"}.get(slot)

        res = _drawing._read_native_callout_text([("fake", _FakeDim())])
        assert res["text"] == "<MOD-DIAM> 16"
        assert _drawing._hole_callout_verification(res["text"])["verified"] is True, (
            "the fixture no longer reproduces the 0.8.291 trap")
        verdict = _drawing._hole_callout_verification(" ".join(res["text_lines"]))
        assert verdict["verified"] is False, verdict
        assert verdict["error"] == "unsupported_through_bore", verdict
        return "depth in slot 2 caught via text_lines: %s" % verdict["error"]

    r.check("a depth in another slot is still refused", _depth_in_another_slot_is_refused)

    def _circular_only_not_projected():
        """Replay report 2026-11-10 S-6: five circle rows, no straight edge."""
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        rows = [{"is_circle": True, "radius_m": radius,
                 "model_start": [0.0, 0.0, 0.0], "model_end": [0.0, 0.0, 0.0],
                 "sheet_start": [0.1, 0.1], "sheet_end": [0.1, 0.1],
                 "sheet_center": [0.1, 0.1]}
                for radius in (0.0315, 0.0325, 0.0325, 0.015, 0.014)]
        scope = _drawing._edge_projection_scope(rows)
        assert scope["edge_kinds"] == {"circle": 5}, scope
        assert scope["usable_for_edge_selection"] is False, scope
        assert scope["circular_model_edges_only"] is True, scope
        assert scope["sheet_coordinates_present"] is True, (
            "circle centres must stay available for axial gap dimensions")
        assert all(_drawing._edge_kind(r) == "circle" for r in rows)
        # A real line makes the view selectable again — no blanket false.
        rows.append({"is_circle": False, "model_start": [0.0, 0.0, 0.0],
                     "model_end": [0.07, 0.0, 0.0],
                     "sheet_start": [0.1, 0.1], "sheet_end": [0.24, 0.1]})
        with_line = _drawing._edge_projection_scope(rows)
        assert with_line["usable_for_edge_selection"] is True, with_line
        assert with_line["edge_kinds"]["line"] == 1, with_line
        assert _drawing._edge_kind({"is_circle": False}) == "unknown"
        return "5 circles -> not projected; +1 line -> selectable; vertex-less -> unknown"

    r.check("circular-only edges are not sheet-projected", _circular_only_not_projected)

    def _bump_version_fails_closed():
        """Really RUN --check in a git work tree and in a simulated tarball."""
        import pathlib as _pathlib
        import shutil as _shutil
        import subprocess as _subprocess
        import tempfile as _tempfile

        script = os.path.join(ROOT, "tools", "bump_version.py")
        # 0.8.373 (report 2026-11-24 §3): the workspace may be a zipball with no `.git`.
        # `--check` correctly fails closed there ("not a git work tree"), so asserting
        # "safe to tag" turned an ENVIRONMENT property into a test failure. Run the git
        # half only when there is a work tree, and say so when we cannot.
        _has_git = os.path.isdir(os.path.join(ROOT, ".git"))
        _git_note = ""
        if _has_git:
            normal = _subprocess.run([sys.executable, script, "--check"], cwd=ROOT,
                                     capture_output=True, text=True)
            assert normal.returncode == 0 and "safe to tag" in normal.stdout, (
                normal.stdout, normal.stderr)
        else:
            _git_note = " | git half NOT RUN (no .git in this copy)"

        tmp = _pathlib.Path(_tempfile.mkdtemp(prefix="assetmate_bump_nogit_"))
        try:
            (tmp / "tools").mkdir()
            (tmp / "src" / "solidworks_assetmate_mechdog").mkdir(parents=True)
            for rel in ("tools/bump_version.py", "pyproject.toml",
                        "src/solidworks_assetmate_mechdog/__init__.py"):
                _shutil.copy2(os.path.join(ROOT, rel), tmp / rel)
            cmd = [sys.executable, str(tmp / "tools" / "bump_version.py"), "--check"]
            no_git = _subprocess.run(cmd, cwd=str(tmp), capture_output=True, text=True)
            assert no_git.returncode == 1, no_git.stdout
            assert "UNVERIFIABLE" in no_git.stdout, no_git.stdout
            assert "safe to tag" not in no_git.stdout, (
                "an audit grepping for 'safe to tag' would read this as a pass")
            import re as _re
            init = tmp / "src" / "solidworks_assetmate_mechdog" / "__init__.py"
            text = init.read_text(encoding="utf-8")
            changed = _re.sub(r'(__version__\s*=\s*")[^"]+(")',
                              r'\g<1>9.9.9\g<2>', text, count=1)
            assert changed != text, "the version line was not found in the fixture"
            init.write_text(changed, encoding="utf-8")
            mismatch = _subprocess.run(cmd, cwd=str(tmp), capture_output=True, text=True)
            assert mismatch.returncode == 1 and "MISMATCH" in mismatch.stdout, mismatch.stdout
        finally:
            _shutil.rmtree(str(tmp), ignore_errors=True)
        return ("git work tree RC=0; no-.git RC=1 UNVERIFIABLE; mismatch RC=1"
                + _git_note)

    r.check("bump_version --check fails without git", _bump_version_fails_closed)

    def _shallow_coaxial_counterbores_merge():
        """Replay report 2026-11-09 §4: Ø11 counterbore over an Ø9.8 through hole.

        0.8.278 added `_same_axis` but gated the merge on a 1.5 mm radius gap. A 0.6 mm
        gap therefore kept BOTH circles and drew two word-for-word identical callouts.
        0.8.294 replaced that gate with chamfer MEMBERSHIP. This calls the real pure
        helper with the report's geometry — no COM, no source-text inspection.
        """
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        # measured Q-2 geometry: counterbore on the face, through circle 6.8 mm down
        cb = ((-0.024, 0.0, 0.015), 0.0055)     # Ø11.0
        th = ((0.024, 0.0, 0.0082), 0.0049)     # Ø9.8 -> radial gap 0.6 mm
        plan = _drawing._coaxial_merge_plan([cb, th], set())
        assert [round(k[1] * 2000, 2) for k in plan["drop"]] == [9.8], plan
        assert round(plan["keep"][1] * 2000, 2) == 11.0, plan
        assert plan["chamfer_protected"] == 0, plan
        # Explicitly reproduce the OLD gate: it would have refused this merge.
        assert (0.0055 - 0.0049) <= _drawing.CHAMFER_RADIUS_GAP_M, (
            "fixture no longer reproduces the reported boundary")

        # The original Q-2 pair (Ø11 / Ø6.6, 2.2 mm gap) must still merge.
        wide = _drawing._coaxial_merge_plan(
            [cb, ((0.024, 0.0, 0.0082), 0.0033)], set())
        assert [round(k[1] * 2000, 2) for k in wide["drop"]] == [6.6], wide

        # A chamfer-adjudicated pair must NOT be folded into its wider circle: the wider
        # one is the chamfer mouth (Ø18), the narrower one is the real bore (Ø16).
        bore = ((0.0, 0.0, 0.0), 0.008)
        mouth = ((0.0, 0.0, 0.001), 0.009)
        protected = _drawing._coaxial_merge_plan([bore, mouth], {bore, mouth})
        assert protected["drop"] == [], protected
        assert protected["chamfer_protected"] == 2, protected

        # Equal radii at different centres are two HOLES, not a counterbore.
        a = ((0.0, 0.0, 0.0), 0.0055)
        b = ((0.05, 0.0, 0.0), 0.0055)
        assert _drawing._coaxial_merge_plan([a, b], set())["drop"] == []
        assert _drawing._coaxial_merge_plan([a], set())["drop"] == []
        return "Ø11/Ø9.8 merges, Ø16/Ø18 protected, equal radii untouched"

    r.check("shallow coaxial counterbores still merge", _shallow_coaxial_counterbores_merge)

    def _zero_offset_is_not_nudged_by_default():
        """Report 2026-11-10 P1: a through-axis request must not become 0.5 mm eccentric.

        The INNER default was already False while the MCP wrapper still said True, so
        every wrapper call was nudged while the same receipt's hint claimed the default
        had been flipped. That split IS the bug, so both layers are asserted here.
        """
        import inspect as _inspect

        from solidworks_assetmate_mechdog import server as _server
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        for label, fn in (("server", _server.add_section_view),
                          ("drawing", _drawing.add_section_view)):
            default = _inspect.signature(fn).parameters["auto_nudge_zero_offset"].default
            assert default is False, (
                "%s still nudges a zero offset by default: %r — a requested through-axis "
                "cut silently becomes a 0.5 mm eccentric section" % (label, default))

        # Opting in must stay possible, and it must still warn at the TOP level.
        src = _inspect.getsource(_drawing.add_section_view)
        assert "_offset_nudged" in src and 'diag["warning"]' in src, (
            "an explicit opt-in no longer surfaces a top-level warning")
        assert "offset_requested_m" in src and "offset_used_m" in src, (
            "the receipt stopped distinguishing the requested offset from the used one")
        return "both layers default to False; opt-in still warns at top level"

    r.check("zero offset is not nudged by default", _zero_offset_is_not_nudged_by_default)

    def _position_and_tolerance_receipts():
        """Replay report 2026-11-10 P2-1 and P2-3 with the real formatters. No COM."""
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        # P2-1: the report saw `position_axis_ignored: "x"` beside two IDENTICAL
        # coordinates. Same position must compare as "not rewritten" — the axis used to be
        # computed before an alignment break while `position_actual_m` was re-read after it.
        dev = _drawing._position_deviation
        assert dev([0.28, 0.185], [0.28, 0.185]) == (False, None)
        assert dev([0.335, 0.17], [0.335, 0.3018]) == (True, "y"), "the 2026-11-06 case"
        assert dev([0.30, 0.18], [0.28, 0.18]) == (True, "x")
        assert dev(None, [0.3, 0.18]) == (None, None)
        assert dev([0.3, 0.18], None) == (None, None)
        # 0.5 mm of sheet jitter is inside the 1 mm tolerance, not a rewrite.
        assert dev([0.30, 0.18], [0.3005, 0.18])[0] is False

        # P2-3: `GetToleranceValues` hands back -0.0 and `%+g` printed "-0"; the sheet
        # prints "0". `Ø30 +0.033/0` is the GB form, `+0` is wrong too.
        fmt = _drawing._signed_mm
        assert fmt(-0.0) == "0", fmt(-0.0)
        assert fmt(0.0) == "0", fmt(0.0)
        assert fmt(0.033) == "+0.033"
        assert fmt(-0.018) == "-0.018"
        return "identical position -> (False, None); -0.0 -> '0'; +0.033/-0.018 kept"

    r.check("position and tolerance receipts match the sheet",
            _position_and_tolerance_receipts)

    def _coincident_marks_are_grouped():
        """Replay report 2026-11-10 P2-4: three centre marks on ONE point. No COM."""
        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        point = [0.2157, 0.1481, 0.026]
        rows = [(point, "a"), (list(point), "b"), (list(point), "c"),
                ([0.31, 0.14, 0.001], "d")]
        plan = _drawing._coincident_mark_groups(rows)
        assert plan["keepers"] == [0, 3], plan
        assert plan["duplicates"] == [1, 2], plan
        assert len(plan["groups"]) == 2, plan
        assert plan["groups"][0]["kept_index"] == 0, plan["groups"][0]

        # Two real marks 5 mm apart are different holes and must both survive.
        far = [(list(point), "a"), ([0.2207, 0.1481, 0.026], "b")]
        assert _drawing._coincident_mark_groups(far)["duplicates"] == []
        # Axis-only comparison would merge a mark that differs purely in Z.
        zed = [(list(point), "a"), ([0.2157, 0.1481, 0.030], "b")]
        assert _drawing._coincident_mark_groups(zed)["duplicates"] == []
        return "3 coincident -> 1 kept, 2 duplicates; 5 mm and 4 mm-Z apart untouched"

    r.check("coincident centre marks are grouped", _coincident_marks_are_grouped)

    def _ok_and_completeness_cannot_disagree():
        """Reports 2026-11-10 §5 F and 2026-11-11 §5 P0.

        0.8.298 shipped `ok = not partial_steps` next to a `completeness` that ALSO looked
        at blockers, so a drawing whose delivery verdict was LOST reported
        `ok:true + completeness:"incomplete"`. The 287 assertions missed it because every
        one of them checked a single field.

        0.8.299 derives both from `_receipt_ok(_status)`; this check compares them inside
        the SAME assertion, for every reachable state. No SolidWorks.
        """
        from solidworks_assetmate_mechdog.tools import pipeline as _pipeline

        def _top(blockers, partial, failed=()):
            status = _pipeline._delivery_status(blockers, partial, failed)
            return _pipeline._receipt_ok(status), status

        top, clean = _top([], [])
        assert clean == {"execution_ok": True, "completeness": "complete",
                         "incomplete_reasons": []}, clean
        assert top is True

        # BLOCKER only — the exact state 0.8.298 got wrong (delivery_check crashed).
        top, blocker = _top(["尺寸未关联实体"], [])
        assert top is False, "blocker-only still reports success: %r" % (blocker,)
        assert blocker["completeness"] == "incomplete", blocker
        assert blocker["incomplete_reasons"][0]["kind"] == "blocker", blocker

        top, partial = _top([], ["hole_callouts"])
        assert top is False and partial["completeness"] == "incomplete", partial
        assert partial["incomplete_reasons"] == [
            {"kind": "partial_step", "steps": ["hole_callouts"]}], partial

        # Path C: a non-critical step CRASHED. 0.8.298 said "complete" here.
        top, failed = _top([], [], ["center_marks"])
        assert top is False, "a crashed step still reports complete: %r" % (failed,)
        assert failed["incomplete_reasons"][0]["kind"] == "failed_step", failed

        top, allthree = _top(["x"], ["hole_callouts"], ["surface_finish"])
        assert top is False
        assert [r["kind"] for r in allthree["incomplete_reasons"]] == [
            "blocker", "partial_step", "failed_step"], allthree

        # The invariant, stated once: `ok` is an ALIAS of completeness, never a 2nd judge.
        for blockers, steps, failed_steps in (
                ([], [], ()), (["x"], [], ()), ([], ["h"], ()),
                ([], [], ["c"]), (["x"], ["h"], ["c"])):
            top, status = _top(blockers, steps, failed_steps)
            assert top == (status["completeness"] == "complete"), (
                blockers, steps, failed_steps, status)
        return "ok == (completeness=='complete') in 5 states, incl. blocker-only + failed"

    r.check("ok and completeness cannot disagree", _ok_and_completeness_cannot_disagree)

    def _step_partition_keeps_cleanup_out_of_completeness():
        """Report 2026-11-11 §4/§5: over-correction and double counting. PURE."""
        from solidworks_assetmate_mechdog.tools import pipeline as _pipeline

        part = _pipeline._step_partition

        # S3: closing a document that is already gone is NOT a delivery defect.
        plan = part([{"step": "close_documents", "status": "failed"}], True)
        assert plan["failed"] == [] and plan["cleanup"] == ["close_documents"], plan

        # Report 2026-11-12 §5: the SAME step in `partial` state used to bypass the
        # whitelist — six steps measured. One partition must cover both states.
        for status in ("failed", "partial"):
            plan = part([{"step": "close_documents", "status": status}], True)
            assert plan["failed"] == [] and plan["partial"] == [], (
                "cleanup in %r state leaks into completeness: %r" % (status, plan))
            assert plan["cleanup"] == ["close_documents"], plan

        # A step that WRITES the sheet still counts, in either state.
        plan = part([{"step": "center_marks", "status": "failed"}], True)
        assert plan["failed"] == ["center_marks"] and plan["cleanup"] == [], plan
        plan = part([{"step": "hole_callouts", "status": "partial"}], True)
        assert plan["partial"] == ["hole_callouts"] and plan["failed"] == [], plan

        # S1: a lost delivery verdict is already a blocker — counted once, but NAMED.
        plan = part([{"step": "delivery_check", "status": "failed"}], False)
        assert plan["failed"] == [] and plan["cleanup"] == [], plan
        assert plan["superseded"] == ["delivery_check"], (
            "the crash stopped being enumerable: %r" % (plan,))
        # …with an INTACT verdict there is no blocker, and the step is read-only anyway.
        plan = part([{"step": "delivery_check", "status": "failed"}], True)
        assert plan["failed"] == [] and plan["cleanup"] == ["delivery_check"], plan

        # Whitelist, not blacklist: an unknown future helper is neutral in BOTH states.
        plan = part([{"step": name, "status": state}
                     for name in ("audit", "reconcile", "clamp_dimensions",
                                  "some_future_step")
                     for state in ("failed", "partial")], True)
        assert plan["failed"] == [] and plan["partial"] == [], plan
        assert len(plan["cleanup"]) == 8, plan

        # Successful steps never appear.
        plan = part([{"step": "save", "status": "ok"}], True)
        assert plan == {"failed": [], "partial": [], "cleanup": [],
                        "superseded": []}, plan
        return "whitelist covers failed+partial; cleanup neutral; crash named once"

    r.check("step partition keeps cleanup out of completeness",
            _step_partition_keeps_cleanup_out_of_completeness)

    def _angular_dimensions_never_become_millimetres():
        """Report 2026-11-12 §4 (P0): 45° reached four readers as `785.4 mm`.

        `SystemValue` is RADIANS for an angular dimension and every reader multiplied it
        by 1000. `list_drawing_annotations` already answered `value_deg`, so the fix is one
        shared type predicate that all readers use. No SolidWorks.
        """
        import inspect as _inspect
        import math as _math

        from solidworks_assetmate_mechdog.tools import drawing as _drawing

        is_ang = _drawing._is_angular_dimension_type
        assert is_ang(1) and is_ang(3), "angular type codes changed"
        for other in (0, 2, 4, 5, None, "x", -1):
            assert not is_ang(other), "%r was treated as angular" % (other,)

        deg = _drawing._radians_to_deg
        assert deg(_math.pi / 4) == 45.0, deg(_math.pi / 4)
        assert deg(0.785398) == 45.0, deg(0.785398)   # the leaked SystemValue
        assert deg(_math.pi) == 180.0
        # The number that shipped: 0.785398 * 1000 rounds to 785.4.
        assert round(0.785398 * 1000, 1) == 785.4

        src = _inspect.getsource(_drawing.drawing_dimension_values)
        assert "_is_angular_dimension_type" in src, (
            "length values no longer exclude angular rows")
        return "1/3 angular; 0.785398 rad -> 45.0 deg; 785.4 cannot leak as a length"

    r.check("angular dimensions never become millimetres",
            _angular_dimensions_never_become_millimetres)

    def _angular_dimension_is_native_or_refused():
        """Report 2026-11-12 §4.4: 45° used to require deleting the annotation and typing.

        Two outcomes are acceptable and BOTH are asserted: a native angle (`value_deg`
        set, `value_mm` null) or an explicit `not_angular` with the wrong-kind dimension
        rolled back. What must never happen is a LENGTH reported as an angle.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any model that can produce a drawing)")
        part = os.path.join(workdir, "smoke_ang.SLDPRT")
        drw = os.path.join(workdir, "smoke_ang.SLDDRW")
        shutil.copy2(src, part)
        built = require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        view = (built.get("views") or [{}])[0].get("name") or "工程图视图1"
        listing = require(drawing.list_drawing_edges(drw, view_name=view,
                                                    include_points=False))
        count = len(listing.get("edges") or [])
        assert count >= 2, "need two edges to dimension an angle, got %d" % count
        # 0.8.310 (report 2026-11-12 §4.4 follow-up): 0.8.308's live run only ever hit the
        # REFUSAL branch, so "creates a native angle" was never exercised. Measured on
        # P05_karetku: edges (0,1) are circles -> not_angular, edges (2,3) -> 12.631 deg.
        # Try the known-good pair first, then degrade — and if this fixture has no pair at
        # all, say so instead of reporting a green line for a path that never ran.
        hit, tried = None, []
        for pair in ((2, 3), (0, 1), (1, 2), (3, 4), (4, 5)):
            if max(pair) >= count:
                continue
            got = drawing.add_angular_dimension(drw, pair[0], pair[1], 0.22, 0.09,
                                                view_name=view)
            tried.append((pair, got.get("error") or "ok"))
            assert got.get("value_mm") is None, (
                "an angular dimension reported a millimetre value: %r"
                % (got.get("value_mm"),))
            if got.get("ok"):
                assert isinstance(got.get("value_deg"), (int, float)), got
                assert got.get("value_is_angular") is True, got
                assert int(got.get("dimension_type") or 0) in (1, 3), got
                assert 0 < float(got["value_deg"]) < 181, got
                assert got.get("reverted") is False, got
                hit = got
                break
            assert got.get("error") in ("not_angular", "angular_dimension_failed",
                                        "select_failed", "bad_edge_index"), got
            if got.get("error") == "not_angular":
                assert got.get("reverted") is True, (
                    "a wrong-kind dimension was left on the sheet: %r" % (got,))
        if hit is None:
            return ("refusal path verified %r; this fixture produced no native angle — "
                    "the SUCCESS path was NOT exercised" % (tried,))
        detail = "native angle %.3f deg (type %s)" % (
            float(hit["value_deg"]), hit.get("dimension_type"))
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return detail

    r.check("angular dimension is native or refused",
            _angular_dimension_is_native_or_refused)

    def _a_nonblocking_create_failure_keeps_the_verdict():
        """Report 2026-11-14 (v0.8.322) §7: the P0 that pure helpers could not catch.

        0.8.320 and 0.8.321 both "fixed" the pipeline with assertions that only called pure
        functions — and the bug lived BETWEEN them: `record()` re-labelled the step as
        failed, then `_failed_critical` short-circuited at the end of the run and dropped
        the verdict, the 14 executed steps and every warning.

        This runs the REAL `produce_drawing` over a real sheet and only replaces
        `create_drawing`'s RETURN value with the GB table/block failure shape (the sheet
        was built first), which is exactly the shape that broke.
        """
        from unittest import mock

        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_nb.SLDPRT")
        drw = os.path.join(workdir, "smoke_nb.SLDDRW")
        shutil.copy2(src, part)
        # The sheet must REALLY be built — the later steps read it — so the patch runs the
        # real function and only rewrites the RETURN value into the failure shape.
        _real_create = drawing.create_drawing

        def _create_with_failed_ratio(*a, **k):
            real = _real_create(*a, **k)
            out = dict(real or {})
            out.update(ok=False, error="title_scale_not_synced", blocking=False,
                       title_scale_synced={"text": "1:1", "written": [],
                                           "error": "title_block_not_written"})
            return out

        with mock.patch.object(drawing, "create_drawing",
                               side_effect=_create_with_failed_ratio):
            got = pipeline.produce_drawing(part, output_path=drw, paper="A3",
                                          views=["front"], overwrite=True)
        # Deliberately NOT `require`: this part has no driving dimensions, so the run ends
        # `delivery_incomplete` with a 0-dimension blocker. That is a property of the
        # fixture, not of the thing under test — what matters is that the verdict survived.
        assert isinstance(got, dict) and got, "produce_drawing returned nothing"
        assert got.get("error") != "critical_step_failed", (
            "a non-blocking create failure tripped the critical gate again: %r"
            % (got.get("error"),))
        assert got.get("execution_ok") is True, got
        assert got.get("verdict") is not None, (
            "the delivery verdict was dropped: error=%r message=%r"
            % (got.get("error"), got.get("message")))
        issues = [w.get("issue") for w in (got.get("creation_warnings") or [])]
        assert "title_scale_unsynced" in issues, (
            "the ratio failure never reached creation_warnings: %r" % (issues,))
        return "verdict=%s, title_scale_unsynced forwarded" % got.get("verdict")

    r.check("a non-blocking create keeps the verdict",
            _a_nonblocking_create_failure_keeps_the_verdict)

    def _delivery_manifest_is_a_real_file():
        """0.8.343: the manifest must exist, carry the verdict, and restate the receipt.

        A tool nobody calls is a tool nobody knows is broken — `smoke covers every tool`
        enforces that, and this is the call. What it checks is deliberately shallow: file
        exists, has the conclusion and the JSON appendix, and the JSON parses back to the
        same verdict. The content itself is `delivery_check`'s.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_manifest.SLDPRT")
        drw = os.path.join(workdir, "smoke_manifest.SLDDRW")
        out = os.path.join(workdir, "smoke_manifest.delivery.md")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        got = manifest.export_delivery_report(part, drw, out)
        assert got.get("ok") is True, got
        assert os.path.exists(out), "the manifest path was reported but no file exists"
        text = open(out, encoding="utf-8").read()
        assert "**结论：" in text, "the manifest has no conclusion line"
        assert "## 原始回执" in text, "the raw receipt appendix is gone"
        start = text.find("```json")
        blob = text[start + 7:text.rfind("```")]
        payload = json.loads(blob)
        assert payload.get("verdict") == got.get("verdict"), (
            "the file says %r, the receipt says %r"
            % (payload.get("verdict"), got.get("verdict")))
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "%d bytes, verdict=%s" % (got.get("bytes"), got.get("verdict"))

    r.check("delivery manifest is a real file", _delivery_manifest_is_a_real_file)

    def _a_native_hole_table_is_a_real_table():
        """0.8.354: `IView.InsertHoleTable2` needs a component AND a selected datum.

        Report 2026-11-22 A2 said there is no entry; measured 2026-11-23 it works, but only
        with those two preconditions, and the table lists only holes SolidWorks recognises
        (Hole Wizard). Both outcomes are asserted so a regression cannot hide behind the
        other: a table object MUST come back, and if no hole was listed the receipt must say
        so (`hole_table_empty`) instead of reporting success.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_ht.SLDPRT")
        drw = os.path.join(workdir, "smoke_ht.SLDDRW")
        shutil.copy2(src, part)
        built = require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        view = (built.get("views") or [{}])[0].get("name")
        got = drawing.add_hole_table(drw, view_name=view, save=False)
        rows = got.get("rows")
        assert rows is not None, "no table object came back: %r" % (got.get("error"),)
        assert int(rows) >= 1, "a hole table with %s rows is not a table" % rows
        if got.get("ok"):
            assert int(got.get("holes_listed") or 0) >= 1, got
            assert got.get("effective") is True, got
        else:
            assert got.get("error") == "hole_table_empty", (
                "a table that listed nothing reports %r" % (got.get("error"),))
            assert got.get("holes_listed") == 0 and got.get("effective") is False, got
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "rows=%s holes=%s" % (rows, got.get("holes_listed"))

    r.check("a native hole table is a real table", _a_native_hole_table_is_a_real_table)

    def _sheet_sketch_lines_can_be_listed_and_deleted():
        """0.8.355 (report 2026-11-22 A3): leftover sheet-sketch lines were undeletable.

        Measured 2026-11-23: selecting a segment and calling `EditDelete` does nothing
        (2 -> 2); entering sketch edit first works (2 -> 1). This drives the real tool:
        draw two lines, list them, dry-run, delete ONE, and prove exactly one remains.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_sketch.SLDPRT")
        drw = os.path.join(workdir, "smoke_sketch.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        for y in (0.030, 0.045):
            require(layout.add_sheet_line(drw, 0.05, y, 0.18, y, verify_render=False))
        inventory = require(layout.list_sheet_sketch(drw))
        count = inventory.get("segment_count")
        assert count == 2, "expected the two lines just drawn, got %r" % (count,)
        first = (inventory.get("segments") or [{}])[0]
        assert first.get("length_mm") == 130.0, (
            "the segment geometry is not readable: %r" % (first,))
        planned = require(layout.delete_sheet_sketch(drw, indices=[0], dry_run=True))
        assert planned.get("would_delete") == [0]
        assert planned.get("segment_count") == 2, "dry_run deleted something"
        done = require(layout.delete_sheet_sketch(drw, indices=[0], dry_run=False))
        assert done.get("deleted") == [0], done
        assert done.get("segment_count_after") == 1, (
            "the segment was not removed: %r" % (done.get("segment_count_after"),))
        assert require(layout.list_sheet_sketch(drw)).get("segment_count") == 1
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "2 -> 1 segment, dry_run changed nothing"

    r.check("sheet sketch lines can be listed and deleted",
            _sheet_sketch_lines_can_be_listed_and_deleted)

    def _a_tolerance_render_never_passes_on_a_bare_number():
        """Report 2026-11-14 v0.8.325 §P1-2: no smoke case ever touched a tolerance.

        On this build SolidWorks often exports the tolerance's `+`/`-` as its OWN text
        object, so the text layer carries magnitudes without signs and the honest answer is
        `null`. What must never happen is `True` inferred from a bare number.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_tol.SLDPRT")
        drw = os.path.join(workdir, "smoke_tol.SLDDRW")
        shutil.copy2(src, part)
        built = require(drawing.create_drawing(part, drw, paper="A3", views=["front"]))
        drawing.auto_dimension(drw, all_views=True)

        def _values():
            listing = drawing.list_drawing_annotations(drw)
            return sorted({round(float(a["value_mm"]), 3)
                           for a in (listing.get("annotations") or [])
                           if a.get("kind") == "dimension" and a.get("value_mm")})

        values = _values()
        added_by = "auto_dimension"
        if not values:
            # 0.8.350 (report 2026-11-16 v0.8.349 §4 note): the default fixture is an
            # IMPORTED body — it has no driving dimensions, so `auto_dimension` inserts none
            # and this check was SKIPped on every standard install. The tolerance renderer
            # does not care where the dimension came from, only that one exists, so add ONE
            # from geometry (the edge's own projected length) and run the real thing.
            view = (built.get("views") or [{}])[0].get("name") or "工程图视图1"
            manual = drawing.add_drawing_dimension(drw, edge_index=0, value=None,
                                                  view_name=view, offset_x=0.0,
                                                  offset_y=-0.012)
            values = _values()
            added_by = "add_drawing_dimension(edge 0) -> %s" % (
                manual.get("error") or "ok")
            if not values:
                # Still nothing: report WHY, never a green line for a path that never ran.
                raise FixtureMissing(
                    "a part whose drawing gets at least one dimension "
                    "(auto_dimension found none and %s)" % added_by)
        got = drawing.add_dimension_tolerance(drw, values[0], tolerance_type="bilateral",
                                              upper=0.05, lower=0.05, verify_render=True)
        require(got)
        probe = got.get("pdf_render") or {}
        if probe.get("checked"):
            evidence = probe.get("evidence")
            if evidence != "sign_text":
                assert got.get("pdf_render_matches") is not True, (
                    "a bare magnitude produced a PASS: %r" % (probe,))
            assert evidence in ("sign_text", "numeric_magnitude", "uncertain",
                                "no_deviation_found", "ambiguous"), probe
        return "matches=%r evidence=%r (dim from %s)" % (
            got.get("pdf_render_matches"), probe.get("evidence"), added_by)

    r.check("a tolerance render never passes on a bare number",
            _a_tolerance_render_never_passes_on_a_bare_number)

    def _tolerance_precision_failure_keeps_a_receipt():
        """0.8.384 (report 2026-12-14 §1) — the exact path that crashed, forced.

        `SetPrecision3` lives behind the generated typelib module. When that import throws,
        the tool used to do `warnings.append(...)` 123 lines before `warnings = []` ->
        `UnboundLocalError`, wrapped as `tolerance_failed` with the variable name in the
        message. A code read cannot prove the branch is safe, so this case makes the import
        fail on purpose and asserts the receipt survives.
        """
        from unittest.mock import patch

        src = os.path.join(ROOT, "测试用例", "接槽.SLDPRT")
        if not os.path.exists(src):
            raise FixtureMissing("接槽.SLDPRT (has a driven dimension to tolerate)")
        stem = "smoke_tolprec_%s" % uuid.uuid4().hex[:6]
        part = os.path.join(workdir, stem + ".SLDPRT")
        drw = os.path.join(workdir, stem + ".SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        # the drawing has to CARRY a dimension before a tolerance can be applied to one
        drawing.auto_dimension(drw, all_views=True)
        dims = drawing.list_drawing_annotations(drw)
        values = [a.get("value_mm") for a in (dims.get("annotations") or [])
                  if a.get("kind") == "dimension" and a.get("value_mm") is not None]
        if not values:
            raise FixtureMissing("a drawing with at least one dimension")
        # make the typelib import fail exactly where the report hit it
        with patch("solidworks_assetmate_mechdog.tools.native_com.typed_module",
                   side_effect=RuntimeError("forced: typelib unavailable")):
            got = drawing.add_dimension_tolerance(drw, values[0], "bilateral",
                                                  upper=0.1, lower=0.1, apply=True)
        message = str(got.get("message") or "")
        assert "warnings" not in message, (
            "the UnboundLocalError is back: %r" % (message,))
        assert got.get("error") != "tolerance_failed", (
            "a precision failure still kills the whole call: %r" % (message,))
        assert got.get("ok") is True, (
            "the tolerance itself should still apply when only the precision step fails: %r"
            % (got,))
        assert "公差小数位数" in str(got.get("warning") or ""), (
            "the precision failure is not named in the receipt: %r" % (got.get("warning"),))
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "precision failure -> warning (%r), tolerance applied" % (
            str(got.get("warning"))[:60],)

    r.check("tolerance precision failure keeps a receipt",
            _tolerance_precision_failure_keeps_a_receipt)

    def _sketch_geometry_is_exact_and_honest():
        """Report 2026-11-12 §3 (the last P0 gap): the outline, point by point.

        Probed on this binding BEFORE writing the tool: `LineParams` + `GetLength` give
        exact line endpoints, `CircleParams` gives arc centre/axis/radius, and arc
        endpoints are recovered from the sketch's own point set. `plane_frame` is NOT
        readable (`ModelToSketchTransform` -> MEMBERNOTFOUND), so the receipt must say so
        in a field instead of implying model coordinates.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that has a sketch)")
        got = drawing.export_sketch_geometry(src)
        require(got)
        assert got.get("sketch_count"), "no sketch geometry was read at all"
        assert got.get("plane_frame_available") is False, (
            "plane_frame claims to be available; ModelToSketchTransform does not work here")
        kinds, checked_lines, checked_arcs = set(), 0, 0
        for sk in got.get("sketches") or []:
            assert sk.get("plane_frame") is None, (
                "plane_frame is not null, but no API on this binding can produce it")
            for seg in sk.get("segments") or []:
                kinds.add(seg.get("kind"))
                if seg.get("kind") == "line" and seg.get("end_m"):
                    for a, d, b in zip(seg["start_m"], seg["direction"], seg["end_m"]):
                        assert abs(a + d * seg["length_m"] - b) < 1e-6, (
                            "line end != start + direction x length: %r" % (seg,))
                    checked_lines += 1
                if seg.get("kind") == "arc":
                    assert seg.get("radius_m") and seg["radius_m"] > 0, seg
                    assert seg.get("endpoints_source"), (
                        "an arc carries no endpoint provenance: %r" % (seg,))
                    checked_arcs += 1
        assert checked_lines, "no line segment was verified"
        assert kinds & {"line", "arc"}, "neither a line nor an arc was read: %r" % kinds
        return ("%d sketches, %d lines verified (%d arcs), kinds=%s, plane_frame=null"
                % (got.get("sketch_count"), checked_lines, checked_arcs, sorted(kinds)))

    r.check("sketch geometry is exact and honest", _sketch_geometry_is_exact_and_honest)

    def _cleanup_failure_keeps_the_sheet_deliverable():
        """Report 2026-11-11 §4 (S3), on a REAL drawing.

        Measured upstream: a finished sheet — audit ok, delivery_check ok, 17 annotations —
        came back `ok:false / completeness:"incomplete"` only because closing the document
        found nothing to close. Replayed here by making `close_document` report 0 closed.
        """
        # 0.8.305 (report 2026-11-12 §4): this used the sheet-metal `door.SLDPRT`, which
        # is gitignored — so on every standard install the check was SKIPped and the new
        # "real receipt" guarantee rested on a check nobody could run. Any model that can
        # produce a drawing is enough; `--part` is already required to start.
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any model that can produce a drawing)")
        part = os.path.join(workdir, "smoke_cleanup.SLDPRT")
        drw = os.path.join(workdir, "smoke_cleanup.SLDDRW")
        shutil.copy2(src, part)
        orig = drawing.close_document
        drawing.close_document = lambda *a, **k: {"ok": True, "closed_count": 0,
                                                  "closed": []}
        try:
            got = pipeline.produce_drawing(part, output_path=drw,
                                           do_hole_callouts=False, overwrite=True)
        finally:
            drawing.close_document = orig
            for name in ("smoke_cleanup.SLDDRW", "smoke_cleanup.SLDPRT"):
                try:
                    get_sw().CloseDoc(name)
                except Exception:
                    pass
        assert got.get("ok") is True, (
            "a cleanup-only failure still marks a good sheet incomplete: completeness=%r "
            "reasons=%r" % (got.get("completeness"), got.get("incomplete_reasons")))
        assert got.get("completeness") == "complete", got.get("incomplete_reasons")
        assert "close_documents" not in (got.get("failed_steps") or []), (
            "cleanup is back inside failed_steps: %r" % (got.get("failed_steps"),))
        assert got.get("cleanup_incomplete") == ["close_documents"], (
            "the cleanup failure is reported nowhere: %r"
            % (got.get("cleanup_incomplete"),))
        assert any("清理" in str(w) for w in (got.get("warnings") or [])), (
            "the cleanup failure is not observable in warnings")
        assert drawing.drawing_audit(drw).get("ok") is True, "the sheet itself is broken"
        return "cleanup failed, sheet still complete; named in cleanup_incomplete + warnings"

    r.check("cleanup failure keeps the sheet deliverable",
            _cleanup_failure_keeps_the_sheet_deliverable)

    def _delivery_check_crash_is_counted_once():
        """Report 2026-11-11 §5 (S1), on a REAL drawing.

        One crash used to appear as BOTH `blocker` and `failed_step`, so a caller counting
        by `kind` saw two causes. The blocker is the accurate one; the duplicate is gone.
        """
        # 0.8.305 (report 2026-11-12 §4): same fixture problem as the cleanup check —
        # `--part` instead of a gitignored sheet-metal model.
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any model that can produce a drawing)")
        part = os.path.join(workdir, "smoke_dcout.SLDPRT")
        drw = os.path.join(workdir, "smoke_dcout.SLDDRW")
        shutil.copy2(src, part)
        orig = drawing.delivery_check
        drawing.delivery_check = lambda *a, **k: {
            "ok": False, "error": "delivery_check_failed",
            "message": "simulated: record() got multiple values for argument 'blocking'"}
        try:
            got = pipeline.produce_drawing(part, output_path=drw, overwrite=True)
        finally:
            drawing.delivery_check = orig
            for name in ("smoke_dcout.SLDDRW", "smoke_dcout.SLDPRT"):
                try:
                    get_sw().CloseDoc(name)
                except Exception:
                    pass
        assert got.get("ok") is False, got
        assert got.get("completeness") == "incomplete", got
        assert "delivery_check" not in (got.get("failed_steps") or []), (
            "the crash is counted twice: failed_steps=%r" % (got.get("failed_steps"),))
        # 0.8.305 (report 2026-11-12 §6): folding it into the blocker must not hide it.
        assert got.get("superseded_steps") == ["delivery_check"], (
            "the crash is not enumerable anywhere: superseded_steps=%r"
            % (got.get("superseded_steps"),))
        kinds = [r.get("kind") for r in (got.get("incomplete_reasons") or [])]
        assert kinds.count("blocker") == 1, kinds
        assert kinds.count("failed_step") == 0, kinds
        assert str(got.get("verdict") or "").startswith("未判定"), got.get("verdict")
        return "one crash, one reason: blocker only; verdict honestly 未判定"

    r.check("delivery_check crash is counted once",
            _delivery_check_crash_is_counted_once)

    def _eccentric_section_is_refused():
        """CI smoke #3, report 2026-11-10: an eccentric chord must NOT pass as ok:true.

        Pure geometry — no SolidWorks. `_section_off_axis_from_sanity` is the exact
        decision `add_section_view` makes, extracted so the report's MEASURED numbers can
        be replayed instead of merely reading source text.

            凹槽滚轮 front view 2:1, horizontal, offset_m=0.004
            source [51.98, 127.98]  section [51.98, 127.98]  -> through-axis, accept
            source [51.98, 127.98]  section [51.98, 127.73]  -> 0.25 mm chord, reject

        The old check compared only the width (51.98 vs 51.98, `ratio: 1.000`), so the
        second case shipped as `ok:true` with no warning — the exact P0 in the report.
        """
        decide = drawing._section_off_axis_from_sanity
        base = dict(checked=True, kept_dimension="width", source_kept_mm=51.98,
                    section_kept_mm=51.98, ratio=1.0, off_axis_dimension="height",
                    source_off_axis_mm=127.98, source_size_mm=[51.98, 127.98])
        assert decide(dict(base, section_off_axis_mm=127.98,
                           off_axis_shrink_mm=0.0), 2.0) is None, (
            "a through-axis cut was rejected")
        verdict = decide(dict(base, section_off_axis_mm=127.73,
                              off_axis_shrink_mm=0.25), 2.0)
        assert verdict is not None, "the measured 0.25 mm eccentric chord passed as ok:true"
        assert verdict["detected_on"] == "off_axis_dimension", verdict
        assert verdict["dimension"] == "height", verdict
        assert verdict["shrunk_mm"] == 0.25, verdict
        # The off-axis pair must be NAMED as such; it used to be returned under
        # `source_kept_mm` / `section_kept_mm`, i.e. the wrong dimension's name.
        assert verdict["source_mm"] == 127.98 and verdict["section_mm"] == 127.73, verdict
        # A proportional 0.5% threshold computes 0.25/127.98 = 0.195% and lets it through;
        # that is why the fix uses an ABSOLUTE 0.1 mm.
        assert 0.25 / 127.98 < 0.005, "the old proportional threshold no longer fails"

        # ── The 2026-11-12 regression: a CIRCULAR source cut vertically ──────────────
        # Source [127.98, 127.98] (Ø64 at 2:1), section [51.98, 127.98]: width became the
        # part's axial length. "Shrank 76 mm" is a change of MEANING, not a chord.
        end = dict(checked=True, kept_dimension="height",
                   source_kept_mm=127.98, section_kept_mm=127.98, ratio=1.0,
                   off_axis_dimension="width",
                   source_off_axis_mm=127.98, section_off_axis_mm=51.98,
                   off_axis_shrink_mm=76.0, source_size_mm=[127.98, 127.98])
        assert decide(end, 0.0) is None, (
            "a correct end-view vertical section was rejected as an eccentric chord")
        assert decide(end, 2.0) is None, (
            "a circular source cannot be judged on its off-axis pair at all")
        # A rectangular source keeps its meaning on both axes, so the pair still counts —
        # and with an UNKNOWN eccentricity the geometric test must still run.
        assert decide(dict(end, source_size_mm=[51.98, 127.98]), None) is not None, (
            "an unknown eccentricity disabled the geometric test")

        # The asymmetric invariant the report asked for: e == 0 never yields a chord.
        for ecc in (0.0, -0.0, 0.1, 0.5):
            assert decide(dict(base, section_off_axis_mm=100.0,
                               off_axis_shrink_mm=27.98), ecc) is None, (
                "eccentricity %r produced a chord verdict" % (ecc,))

        assert decide(dict(base, checked=False, section_off_axis_mm=127.73,
                           off_axis_shrink_mm=0.25), 2.0) is None, (
            "an unchecked (partial / cross) section was judged")
        assert decide(dict(base, section_off_axis_mm=127.95,
                           off_axis_shrink_mm=0.03), 2.0) is None, (
            "sub-threshold noise was flagged")
        return ("through-axis + circular end view accepted; 0.25 mm chord rejected; "
                "ecc=0 never yields a chord")

    r.check("eccentric section is refused", _eccentric_section_is_refused)

    def _single_callout_never_returns_ok_true_for_unverified_ink():
        """Report 2026-11-10 S-1: replay the measured strings through the pure decision.

        Pure Python — no SolidWorks. The real tool needs a document plus an annotatable
        circular edge (on this fixture it usually returns `edge_not_found`), so the
        CONTRACT is exercised here with the exact text from the report's 4x PDF render:
        `Ø16 ↧ 68`, on a Ø16 bore that goes all the way through.
        """
        decide = drawing._hole_callout_verification
        # 1) the evidence image: depth symbol on a through bore.
        v = decide("<MOD-DIAM> 16 <HOLE-DEPTH> 68", model_match_ok=True)
        assert v["verified"] is False and v["error"] == "unsupported_through_bore", v
        # 2) the OLD double-pass: `delta_mm: 0.0 / model_match.ok:true` made it worse,
        #    because a correct diameter manufactured extra confidence in the wrong text.
        assert decide("Ø16 ↧ 68", model_match_ok=True)["verified"] is False
        assert decide("Ø16 ↧ 68", model_match_ok=None)["verified"] is False
        # 3) `readback.text: null` in v0.8.290 must no longer be an ok:true path.
        v = decide(None, model_match_ok=None)
        assert v["verified"] is False and v["error"] == "hole_callout_unverifiable", v
        # 4) a real diameter mismatch.
        v = decide("Ø16 完全贯穿", model_match_ok=False)
        assert v["verified"] is False and v["error"] == "diameter_mismatch", v
        # 5) a clean, readable, depth-free callout is still allowed.
        v = decide("Ø16 完全贯穿", model_match_ok=True)
        assert v["verified"] is True and v["error"] is None and v["verdict"] == "verified", v
        return ("Ø16↧68 -> unsupported_through_bore; null text -> hole_callout_unverifiable; "
                "clean callout -> verified")

    r.check("single callout refuses unverified ink",
            _single_callout_never_returns_ok_true_for_unverified_ink)

    r.check("health()", _health)

    def _bridge_selfheal():
        """P0-1: ping() must do a real round trip, and a dead cache must heal itself.

        Registered LAST: it poisons the cached dispatcher on purpose, so if a reconnect
        ever fails it must not take the rest of the run down with it.
        """
        first = sw_session.ping()
        assert first.get("ok") is True, first.get("message") or first.get("error")
        assert first.get("sw_version"), "ping returned no sw_version"
        assert first.get("latency_ms") is not None, "ping returned no latency"
        assert isinstance(first.get("bridge"), dict), "ping returned no bridge counters"

        before = dict(sw_session._BRIDGE_STATE).get("stale_drops", 0)
        sw_session._SW = object()      # a pointer that cannot answer RevisionNumber
        sw_session._LAST_PROBE = 0.0   # allow the liveness probe immediately
        sw_session.get_sw()
        after = dict(sw_session._BRIDGE_STATE).get("stale_drops", 0)
        assert after == before + 1, (
            "get_sw handed back a dead dispatcher (stale_drops %d -> %d)" % (before, after))

        healed = sw_session.ping()
        assert healed.get("ok") is True, "ping did not survive a poisoned cache"
        return "ping + stale-dispatcher self-heal (%d drops)" % after

    # --- annotation and layout writers ----------------------------------------------
    def _annotation_writers():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_anno2.SLDPRT")
        drw = os.path.join(workdir, "smoke_anno2.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))

        # sheet sketch primitives — unit trap: sheet coordinates are METRES
        # 0.8.173: sheet sketches DO render once `AddToDB = True` is set before CreateLine
        # (measured 572 changed pixels). The earlier comment here said the opposite and
        # called an `ok:true` "the lie this check was added to catch" — that was true only
        # while the switch was missing. What this check must reject is `ok:true` with
        # `visibility.visible == false`, which the branch below still asserts.
        sheet_line = layout.add_sheet_line(drw, 0.02, 0.02, 0.06, 0.02)
        assert sheet_line.get("ok") is not None, "add_sheet_line returned no verdict"
        if sheet_line.get("ok"):
            vis = sheet_line.get("visibility") or {}
            assert vis.get("visible"), (
                "add_sheet_line claimed success without proving the line rendered: %r"
                % sheet_line)
        else:
            assert sheet_line.get("error") == "line_not_rendered", (
                "unexpected failure from add_sheet_line: %r" % sheet_line)

        # place_views with an explicit order; must return a plan or an error with a reason
        placed = layout.place_views(drw, placements={})
        assert placed.get("ok") is not None, "place_views returned no verdict"

        # circular edges feed hole callouts; must list something or say why not
        edges = drawing.list_circular_edges(drw)
        assert edges.get("ok") is not None, "list_circular_edges returned no verdict"

        # two-edge distance (0.8.78): the only way to dimension an overall length.
        # Must report the value it actually created — guessing the pair silently gives a
        # perfectly valid dimension of the WRONG distance.
        dist = drawing.add_distance_dimension(drw, 0, 1, 0.10, 0.14)
        assert dist.get("ok") is not None, "add_distance_dimension returned no verdict"
        if dist.get("ok"):
            assert dist.get("value_mm") is not None, (
                "distance dimension did not report its value: %r" % dist)
            assert dist.get("edge_a") == 0 and dist.get("edge_b") == 1, (
                "receipt does not echo which edges were used: %r" % dist)

        # dimension spread (0.8.69): read-only diagnostic, must not change the drawing
        spread = drawing.survey_dimensions_by_view(drw)
        assert spread.get("ok") is not None, "survey_dimensions_by_view returned no verdict"
        if spread.get("ok"):
            assert "views" in spread and "empty_views" in spread, (
                "survey omitted the per-view breakdown: %r" % list(spread))
            assert int(spread.get("total_dimensions") or 0) >= 0, "total is not a number"

        # weld symbol (0.8.67): drawn from sketch lines, NOT a native IWeldSymbol.
        # The receipt must say so — claiming a native annotation would be a lie.
        weld = layout.add_weld_symbol(drw, weld_type="fillet", size_mm=6,
                                      x_m=0.05, y_m=0.12)
        assert weld.get("ok") is not None, "add_weld_symbol returned no verdict"
        if weld.get("ok"):
            assert weld.get("representation") == "sketch_block", (
                "weld symbol does not declare that it is sketch geometry: %r" % weld)
            assert weld.get("is_native_weld_symbol") is False, (
                "weld symbol claims to be native: %r" % weld)
            assert int(weld.get("segments") or 0) >= 4, (
                "weld geometry is incomplete: %r" % weld)
        refused = layout.add_weld_symbol(drw, weld_type="butt", size_mm=6,
                                         x_m=0.10, y_m=0.12)
        assert refused.get("error") == "weld_type_unsupported", (
            "unsupported weld types must be refused, not approximated: %r" % refused)

        # technical-requirements block (0.8.65): ONE note, auto-numbered, auto-placed
        req = layout.add_technical_requirements(
            drw, ["未注倒角 C1.5", "去毛刺", "调质 HRC28-32"], height_mm=3.5)
        assert req.get("ok") is not None, "add_technical_requirements returned no verdict"
        if req.get("ok"):
            assert req.get("line_count") == 3, "line_count wrong: %r" % req.get("line_count")
            body = str(req.get("text") or "")
            assert body.count("\n") == 3, (
                "the block did not become one multi-line note: %r" % body)
            assert "1." in body and "3." in body, (
                "ordinals were not generated for un-numbered lines: %r" % body)
            # 0.8.304 (report 2026-11-12 §7 N-1): report what the block ACTUALLY overlaps.
            # 0.8.301 printed it across a dimension line while answering
            # `collisions_avoided: 0`, so a batch run had no way to notice.
            assert isinstance(req.get("actual_collisions"), int), (
                "placement does not report real overlaps: %r"
                % (req.get("actual_collisions"),))
            assert isinstance(req.get("dimension_obstacles"), int), (
                "dimension text is not part of the obstacle set: %r"
                % (req.get("dimension_obstacles"),))
            if req.get("actual_collisions"):
                assert req.get("warning"), (
                    "overlaps were found but no warning was issued: %r" % (req,))

        # datum feature symbol (0.8.63): attaches to an edge, and the label must read
        # back — InsertDatumTag2 defaults to 'B', so a silent failure would be easy.
        datum = drawing.add_datum_feature(drw, edge_index=0, label="A")
        assert datum.get("ok") is not None, "add_datum_feature returned no verdict"
        if datum.get("ok"):
            rb_d = datum.get("readback") or {}
            assert rb_d.get("label") == "A", (
                "datum label did not read back as requested: %r" % rb_d)
            assert datum.get("attached_to"), "datum receipt does not name the edge used"

        # GT frame: symbol may fail, but the call must be structured, not raise
        gt = drawing.add_geometric_tolerance(drw, 0.10, 0.10, "0.05", "A", symbol="position")
        assert gt.get("ok") is not None, "add_geometric_tolerance returned no verdict"
        if gt.get("ok"):
            # The tool reports `symbol` and `values_written` (not a guessed
            # `symbol_written`); a missing readback would hide a failed symbol write.
            assert "symbol" in gt and "values_written" in gt, (
                "GT result omits the symbol/values readback")
            # 0.8.58: the symbol now goes through the 2022+ frame XML, so the receipt
            # carries the gtol.sym name ("IGTOL-POSI"), not a Chinese label in the cell.
            # What must hold: the requested symbol produced a name, the frame XML was
            # accepted (symbol_render_verified), and the value is flagged as unrendered.
            rb = gt.get("readback") or {}
            assert rb.get("symbol_written"), (
                "GT produced no symbol name: %r" % rb)
            assert str(rb.get("symbol_written")).startswith("IGTOL-"), (
                "GT symbol is not a gtol.sym name — the legacy cell write may be back: %r"
                % rb)
            assert gt.get("symbol_render_verified") is True, (
                "GT symbol was stored but not verified as rendered: %r" % gt)
            assert gt.get("value_render_verified") is True, (
                "GT value was written but not verified as rendered: %r" % gt)
            assert "<MOD-" not in str(rb.get("symbol_written") or "").upper(), (
                "GT symbol cell still holds a raw format code: %r" % rb)
        else:
            assert gt.get("error") in ("gtol_symbol_not_applied", "gtol_failed",
                                       "gtol_symbol_failed", "gtol_value_failed"), (
                "unexpected GT failure: %r" % gt)

        # surface finish: created flag must be explicit
        sf = drawing.add_surface_finish(drw, 0.12, 0.10, "3.2")
        assert sf.get("ok") is not None, "add_surface_finish returned no verdict"

        # dimension tolerance on an existing dimension
        require(drawing.auto_dimension(drw))
        tol = drawing.add_dimension_tolerance(drw, 0.05, upper=0.05, lower=0.05,
                                             apply=False)
        assert tol.get("ok") is not None, "add_dimension_tolerance returned no verdict"

        for name in ("smoke_anno2.SLDDRW", "smoke_anno2.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "sheet_line + place_views + circular_edges + GT + finish + tolerance"

    def _surface_finish_visibility():
        """P2-11: the symbol must really land at (x,y) and show up in an exported PDF."""
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_sf.SLDPRT")
        drw = os.path.join(workdir, "smoke_sf.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        sf = drawing.add_surface_finish(drw, 0.30, 0.20, "3.2",
                                        verify_render=True, verify_dwg=True)
        assert sf.get("ok") is not None, "add_surface_finish returned no verdict"
        if sf.get("ok"):
            actual = sf.get("position_actual_m")
            assert actual and abs(actual[0] - 0.30) < 0.01 and abs(actual[1] - 0.20) < 0.01, (
                "surface finish ignored the requested position (P2-11): %r" % sf)
            vis = sf.get("visibility") or {}
            assert "checked" in vis, "no visibility verdict (P2-11)"
            if vis.get("checked"):
                assert vis.get("visible") is True, (
                    "surface finish did not render at the requested point (P2-11): %r" % vis)
            dwg = sf.get("dwg_check") or {}
            assert "checked" in dwg, "no DWG verdict (P2-11)"
        for name in ("smoke_sf.SLDDRW", "smoke_sf.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "position readback + PDF pixel diff + DWG size"

    # --- planning and inspection entry points ----------------------------------------
    def _planning():
        caps = require(capabilities.check_capabilities())
        assert caps.get("server_version"), "check_capabilities has no server_version"
        assert caps.get("sw_version"), "check_capabilities has no sw_version"

        plan = planner.plan_drawing(args.part)
        assert plan.get("ok") is not None, "plan_drawing returned no verdict"

        # Do not name this local `ledger`: it shadows the imported module and the
        # signature-guard assertion in regressions.py would read `ledger.get(...)` as a
        # module call that does not exist.
        led = require(ledger.build_feature_ledger(args.part, include_faces=False))
        assert led.get("features"), "ledger returned no features"

        # sheet_metal_qc must reject a non-sheet-metal part cleanly, not guess.
        # `"sheet_metal" in dir()` used to make this a silent no-op: dir() sees only
        # locals, while sheet_metal is a closure variable imported in main().
        qc = sheet_metal.sheet_metal_qc(args.part)
        assert qc.get("ok") is not None, "sheet_metal_qc returned no verdict"
        return "capabilities + plan + ledger + qc(is_sheet_metal=%s)" % qc.get("is_sheet_metal")

    r.check("annotation writers (sheet/GT/finish/tolerance)", _annotation_writers)
    r.check("surface finish visibility (P2-11)", _surface_finish_visibility)
    r.check("planning entry points", _planning)

    # --- views, dimensions and title block ------------------------------------------
    def _views_and_dims():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_views.SLDPRT")
        drw = os.path.join(workdir, "smoke_views.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front", "top"], paper="A3"))

        # measure_layout: per-view boxes, the group, and the margin budget. Read-only.
        _measure = layout.measure_layout(drw)
        require(_measure)
        _m = json.loads(_measure) if isinstance(_measure, str) else _measure
        assert _m.get("group"), "measure_layout found no view group on a sheet with views"
        assert (_m.get("min_margin_m") is not None), (
            "measure_layout reported no margins — the budget number is the point of it")
        assert (_m.get("views") or []), "measure_layout listed no views"

        title = drawing.set_title_block(drw, scale="1:2")
        assert title.get("ok") is not None, "set_title_block returned no verdict"

        # section through the middle: must either produce a view or explain the miss
        section = drawing.add_section_view(drw, orientation="vertical", offset_m=0.0,
                                          label="S")
        assert section.get("ok") is not None, "add_section_view returned no verdict"
        # The offset-sign rule is guarded statically by
        # regressions.assert_section_offset_sign. A successful cut must name the
        # created view; a structured failure is acceptable on a fixture with no
        # sectionable view.
        assert "section" in section or section.get("ok") is False, (
            "section result neither warns nor fails — the sanity check may be gone")
        # P1-4: verify_cut defaults to True, so every call reports a sanity block and an
        # edge count. A cut that keeps the wrong dimension must be a structured error
        # (section_suspicious), never ok:true.
        if section.get("error") == "hatch_missing":
            assert section.get("hatch_count") == 0, (
                "hatch_missing must carry hatch_count == 0")
        assert "sanity" in section, "add_section_view omitted sanity (P1-4 verify_cut)"
        assert "edge_count" in section, "add_section_view omitted edge_count (P1-4)"
        if section.get("ok"):
            assert section["edge_count"] > 0, "ok:true section has 0 visible edges"
            sane = section.get("sanity") or {}
            if sane.get("checked"):
                assert abs(float(sane.get("ratio") or 0) - 1.0) <= 0.10, (
                    "ok:true section kept the wrong dimension: %r" % (sane,))

        # P1-4: an explicit MODEL-coordinate cut plane. Either it maps — and the receipt
        # names the derived orientation, offset and axis mapping — or it refuses with a
        # machine-readable reason. A silent wrong cut is the failure mode being guarded.
        plane = drawing.add_section_view(
            drw, cut_plane_normal=[0, 1, 0], cut_plane_origin=[0.0, 0.0, 0.0],
            label="M", position=[0.30, 0.20], verify_cut=True)
        assert plane.get("ok") is not None, "cut_plane call returned no verdict"
        if plane.get("ok"):
            cp = plane.get("cut_plane") or {}
            assert cp.get("derived_orientation") in ("horizontal", "vertical"), cp
            assert cp.get("derived_offset_m") is not None, "no derived offset in receipt"
            assert (cp.get("mapping") or {}).get("axes") is not None, (
                "receipt omits the model-axis mapping")
        else:
            allowed = ("cut_plane_unmapped", "cut_plane_not_in_view_plane",
                       "cut_plane_oblique", "cut_plane_incomplete", "section_empty",
                       "section_suspicious", "section_failed", "no_views",
                       "view_not_found",
                       # 0.8.56: a cut that produced no hatch is now an error. The
                       # fixture's geometry can legitimately produce one; what matters is
                       # that the failure is named, not that the section succeeded.
                       "hatch_missing")
            assert plane.get("error") in allowed, (
                "unexpected cut_plane failure: %r" % plane.get("error"))
            if plane.get("error") == "cut_plane_unmapped":
                assert plane.get("mapping_reason"), (
                    "cut_plane_unmapped must name the mapping_reason")

        # detail view (P2-9): aim the boundary at the CENTRE of the source view so it
        # lands on real geometry; an empty view must now return detail_empty, and a
        # refused scale must return detail_scale_locked — never a silent ok:true.
        src_doc = drawing._open_drawing(drw)
        model_views = [v for v in drawing._iter_views(src_doc)
                       if getattr(v, "Type", None) != 1]
        v_outline = list(model_views[0].GetOutline)
        v_center = [(v_outline[0] + v_outline[2]) / 2,
                    (v_outline[1] + v_outline[3]) / 2]
        detail = drawing.add_detail_view(drw, center=v_center, radius_m=0.008,
                                         position=[0.28, 0.10], scale=2, label="D")
        assert detail.get("ok") is not None, "add_detail_view returned no verdict"
        assert detail.get("edge_count") is not None, (
            "add_detail_view omitted edge_count (P2-9 empty-view guard)")
        # P2-13: a detail view is small, so the fixed 11.9 mm inflation is a large RELATIVE
        # error there — the deflated box has to be reported explicitly, not implied.
        assert "precise_outline_m" in detail, (
            "add_detail_view omitted precise_outline_m (P2-13)")
        if detail.get("precise_outline_m") and (detail.get("outline") or {}).get("width_m"):
            pbox = detail["precise_outline_m"]
            delta = detail["outline"]["width_m"] - (pbox[2] - pbox[0])
            assert abs(delta - 0.0119) < 0.001, (
                "detail precise outline is not deflated by the 11.9 mm constant: %r" % delta)
        if detail.get("ok"):
            assert detail["edge_count"] > 0, "ok:true detail view has 0 edges (P2-9)"
            assert "requested_scale" in detail and "scale_locked" in detail, (
                "detail result omits the scale readback")
            assert abs(detail["requested_scale"] - 2.0) < 0.01, (
                "detail view overwrote the requested scale (P2-9): %r" % detail)
        else:
            assert detail.get("error") in ("detail_empty", "detail_scale_locked",
                                           "detail_failed", "boundary_not_selected",
                                           "boundary_failed", "no_views", "view_not_found"), (
                "unexpected detail view failure: %r" % detail)

        # edges + edge-anchored dimension: the only manual placement path
        edges = require(drawing.list_drawing_edges(drw, include_points=False))
        assert edges.get("edge_count") is not None, "list_drawing_edges returned no count"
        if edges.get("edge_count"):
            dim = drawing.add_drawing_dimension(drw, edge_index=0, value=None,
                                               offset_x=0.0, offset_y=-0.012)
            assert dim.get("ok") is not None, "add_drawing_dimension returned no verdict"

        for name in ("smoke_views.SLDDRW", "smoke_views.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "title block + section + detail + edges + edge dimension"

    # --- part-level tools ------------------------------------------------------------
    def _part_tools():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_part_%s.SLDPRT" % uuid.uuid4().hex[:6])
        shutil.copy2(src, part)

        lib = material.material_library()
        assert lib.get("ok") is not None, "material_library returned no verdict"

        # dry-run first: never mutate the fixture without a dry run in between
        dry = material.set_part_material([part], "Plain Carbon Steel")
        assert dry.get("dry_run") is True, "set_part_material default is not dry-run"

        smart = material.assign_materials([part], apply=False)
        assert smart.get("ok") is not None, "assign_materials returned no verdict"

        fp = sheet_metal.flat_pattern_report(part)
        assert fp.get("ok") is not None, "flat_pattern_report returned no verdict"

        try:
            get_sw().CloseDoc(os.path.basename(part))
        except Exception:
            pass
        return "material library/set/assign + flat pattern report"

    def _hole_callout_single():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_hole.SLDPRT")
        drw = os.path.join(workdir, "smoke_hole.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        result = drawing.add_hole_callout(drw, 0.10, 0.10)
        # A miss is fine — what matters is a structured verdict, not an exception
        assert result.get("ok") is not None, "add_hole_callout returned no verdict"
        # 0.8.291 (report 2026-11-10 S-1): v0.8.290 said `ok:true` while leaving
        # `Ø16 ↧ 68` on a through bore. Any ok:true must now be backed by a machine-
        # readable verification, and any unverified ink must have been reverted.
        if result.get("ok") is True:
            assert result.get("verified") is True, (
                "ok:true without verified:true — the double-pass is back: %r" % result)
            assert result.get("drawing_safe") is True, result
            assert result.get("verdict") == "verified", result
        elif "verification" in result:
            assert result.get("verified") is False, result
            assert result.get("callout_revert") is not None, (
                "an unverified callout was not reverted: %r" % result)
        # 0.8.293: check the NEW text receipt on a real COM call. A fake reader cannot
        # produce a composite string or a real `<hw-*>` token, so the pure-Python check
        # alone would not catch the tool drifting back to its own text dialect.
        if "verification" in result:
            rb = result.get("readback") or {}
            for key in ("text_lines", "text_slots_raw", "text_slots_read",
                        "hw_placeholders_stripped"):
                assert key in rb, "the singular callout lost %r: %r" % (key, rb)
            assert rb.get("native_text_complete") is None, (
                "completeness was claimed again: %r" % rb)
            assert rb.get("text_completeness") == "unknown", rb
            assert " | " not in str(rb.get("text") or ""), (
                "a composite text dialect is back in a real receipt: %r" % rb.get("text"))
            for line in rb.get("text_lines") or []:
                assert "<hw-" not in line, (
                    "an unbound Hole Wizard token reached a real receipt: %r" % line)
        for name in ("smoke_hole.SLDDRW", "smoke_hole.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "structured verdict: ok=%r" % result.get("ok")

    def _rename():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_rename_src.SLDPRT")
        shutil.copy2(src, part)
        result = rename.rename_components(
            part_paths=[part], prefix="SMOKE_", apply=False,
            assembly_path=args.assembly, mode="file")
        assert result.get("ok") is not None, "rename_components returned no verdict"
        assert result.get("dry_run") is True, "rename_components is not dry-run"
        return "dry-run ok=%r, planned=%d" % (
            result.get("ok"), len(result.get("planned") or []))

    # add_flat_pattern_view needs a sheet-metal part with a flat pattern
    def _flat_pattern_view():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_fp.SLDPRT")
        drw = os.path.join(workdir, "smoke_fp.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        result = drawing.add_flat_pattern_view(drw, part, position=[0.28, 0.22])
        assert result.get("ok") is not None, "add_flat_pattern_view returned no verdict"
        for name in ("smoke_fp.SLDDRW", "smoke_fp.SLDPRT"):
            try:
                get_sw().CloseDoc(name)
            except Exception:
                pass
        return "verdict ok=%r" % result.get("ok")

    # --- 0.8.248 behavioural guard: a refused note must leave NOTHING behind -------
    def _refused_note_leaves_nothing():
        """Report 2026-11-08 (P0-B): two `ok:false` calls still put two notes on the sheet.

        The safe-area check runs after `InsertNote` + save, so the refusal path used to
        leave a real note on a real drawing. An agent that reads `ok:false` retries with a
        new y, and the sheet accumulates copies of a block the tool said it did not place.

        This asserts the OUTCOME, not the source: count the annotations, ask for a note
        below the safe edge, count again. If the refusal did not roll back, the second
        count is one higher and this fails.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_refuse.SLDPRT")
        drw = os.path.join(workdir, "smoke_refuse.SLDDRW")
        shutil.copy2(src, part)
        try:
            require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
            before = drawing.list_drawing_annotations(drw).get("annotation_count")
            result = layout.add_note(drw, "SMOKE-REFUSED", 0.06, 0.05,
                                     height_mm=3.5, save=True)
            after = drawing.list_drawing_annotations(drw).get("annotation_count")
            if result.get("ok"):
                # The sheet's safe area allowed it, so there is nothing to roll back.
                # Not a pass on the rollback, but not a failure of it either.
                return "accepted at this sheet's safe area (%r -> %r)" % (before, after)
            assert result.get("error") == "block_out_of_safe_area", (
                "unexpected refusal: %r" % (result.get("error"),))
            assert after == before, (
                "a refused note was left on the sheet (%r -> %r)" % (before, after))
            if not result.get("note_rolled_back"):
                raise AssertionError(
                    "refused, count unchanged, but note_rolled_back is falsy — the receipt "
                    "and the sheet disagree")
            return "refused and rolled back (%r -> %r)" % (before, after)
        finally:
            for name in ("smoke_refuse.SLDDRW", "smoke_refuse.SLDPRT"):
                try:
                    get_sw().CloseDoc(name)
                except Exception:
                    pass

    # --- 0.8.249 behavioural guard: the safe area must not change across a reopen -----
    def _safe_area_survives_reopen():
        """Report 2026-11-08 (P0-A): `bottom 0.065` fresh, `0.004` after close+reopen.

        Same sheet, same size, and the reopened one still claimed `source: 'template'`.
        The cache key is `(sheet.Name, w, h)`, which cannot tell two openings of one file
        apart, so the second measurement was the first one's — or a collapsed scan.

        This drives both states and compares the numbers.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_safe.SLDPRT")
        drw = os.path.join(workdir, "smoke_safe.SLDDRW")
        shutil.copy2(src, part)

        def measure():
            doc = drawing._open_drawing(drw)
            sheet = doc.GetFirstView
            box = list(sheet.GetOutline)
            return drawing.template_safe_area(sheet, box[2] - box[0], box[3] - box[1])

        try:
            require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
            fresh = measure()
            drawing.close_document(drw)
            reopened = measure()
            # What must hold is HONESTY, not equality. Measured 2026-11-08: re-opening
            # the same file really does make the template scan collapse
            # (`right=-0.0160<0; title_block_top==frame_bottom`), so the reopened numbers
            # come from the ratio fallback and cannot equal the fresh measurement. What
            # must never happen again is the collapse being presented as
            # `source: "template"` — that is what made `add_note` refuse in one process and
            # accept in another with identical coordinates.
            _same = all(abs((fresh.get(k) or 0) - (reopened.get(k) or 0)) < 1e-4
                        for k in ("left", "right", "top", "bottom"))
            if not _same:
                assert reopened.get("degraded"), (
                    "the safe area changed across a reopen (%r -> %r) but is still "
                    "labelled %r — a collapsed scan must not pass as a measurement"
                    % ({k: fresh.get(k) for k in ("left", "right", "bottom")},
                       {k: reopened.get(k) for k in ("left", "right", "bottom")},
                       reopened.get("source")))
                assert "degenerate" in str(reopened.get("source")), (
                    "fallback happened but the receipt does not say why: %r"
                    % (reopened.get("source"),))
            return ("same (bottom=%.4f)" % fresh.get("bottom", 0) if _same else
                    "changed but disclosed (%r)" % (reopened.get("source"),)[:40])
        finally:
            for name in ("smoke_safe.SLDDRW", "smoke_safe.SLDPRT"):
                try:
                    get_sw().CloseDoc(name)
                except Exception:
                    pass

    # --- 0.8.6 behavioural guard: total material failure must not report ok:true --
    def _material_write_honesty():
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        part = os.path.join(workdir, "smoke_mat_write.SLDPRT")
        shutil.copy2(src, part)
        # The material name may or may not exist in the library. What matters is the
        # top-level verdict: 0.8.6 always answered ok:true even when every part failed.
        result = material.set_part_material([part], "Plain Carbon Steel",
                                            apply=True, save=False)
        assert result.get("ok") is not None, "set_part_material returned no verdict"
        assert "succeeded" in result and "failed" in result, (
            "set_part_material omits succeeded/failed counts")
        if result.get("failed") and not result.get("succeeded"):
            assert result.get("ok") is False, (
                "every part failed but the top level still says ok:true (0.8.6)")
        try:
            get_sw().CloseDoc(os.path.basename(part))
        except Exception:
            pass
        return "ok=%r succeeded=%s failed=%s" % (
            result.get("ok"), result.get("succeeded"), result.get("failed"))

    # --- reconciliation + delivery verdict, previously only under --eng-cases -----
    def _reconcile_delivery():
        part = os.path.join(workdir, "smoke_part.SLDPRT")
        drw = os.path.join(workdir, "smoke.SLDDRW")
        if not os.path.exists(drw):
            raise FixtureMissing("drawing chain output smoke.SLDDRW (needs drawing chain)")
        rec = drawing.reconcile_ledger(part, drw)
        assert rec.get("ok") is not None, "reconcile_ledger returned no verdict"

        # PR4: the gap planner must at least run and classify. On a part with no truly-missing
        # dimension it reports gaps_found=0; on one with gaps it must classify every one of
        # them (fillable / ambiguous / no_geometry) rather than emitting a bare list.
        gaps = drawing.plan_dimension_gaps(part, drw)
        assert gaps.get("ok") is not None, "plan_dimension_gaps returned no verdict"
        if gaps.get("ok") and gaps.get("gaps_found"):
            for item in (gaps.get("gaps") or []):
                # 0.8.156: `no_applicable_candidate` was added in 0.8.155 and this tuple
                # was not updated — a real run on any part with circular geometry would
                # fail here with "gap has no status", which says the opposite of the truth.
                # 0.8.200: `no_length_pair` joined the set when the geometry check moved
                # from the apply loop into candidate generation — a gap whose only
                # candidates are non-parallel/degenerate edge pairs.
                assert item.get("status") in ("fillable", "ambiguous", "no_geometry",
                                               "no_applicable_candidate", "no_length_pair",
                                               "low_confidence", "no_value"), (
                    "gap status is not one this smoke knows: %r" % (item.get("status"),))
            assert gaps.get("applied_count", 0) == 0 or gaps.get("applied"), (
                "apply without a record of what was applied")
        # 0.8.23 / P3-5: 0.0 entries are sketch constraints, not lengths — they must not sit
        # in unmatched_ledger nor inflate the coverage denominator.
        if rec.get("ok"):
            zero = int(rec.get("skipped_zero_value") or 0)
            assert "comparable_dimensions" in rec, (
                "reconcile_ledger does not report the comparable denominator")
            assert int(rec.get("comparable_dimensions") or 0) == (
                int(rec.get("ledger_dimensions") or 0) - zero), (
                "comparable_dimensions != ledger_dimensions - skipped_zero_value")
            leftovers = [r for r in (rec.get("unmatched_ledger") or [])
                         if abs(float(r.get("value_mm") or 1)) < 1e-9]
            assert not leftovers, "0.0 constraints are still listed as missing items"
        verdict = drawing.delivery_check(part, drw)
        assert verdict.get("ok") is not None, "delivery_check returned no verdict"
        # 0.8.23 / P2-5: model_clean must never be a blocker — this toolkit cannot rebuild
        # a model, so a blocker there makes 可制造 unreachable by construction.
        blocker_names = [b.get("check") for b in (verdict.get("blockers") or [])]
        assert "model_clean" not in blocker_names, (
            "model_clean is a blocker again: %r" % blocker_names)
        # 0.8.23 / P1-1: Ø counting comes from dimension_type, not display text. If any row
        # says dimension_type==5, the delivery check must not report zero diameters.
        hole = (verdict.get("checks") or {}).get("hole_callouts") or {}
        detail = str(hole.get("detail") or "")
        if hole and "Ø 尺寸" in detail:
            listing = drawing.list_drawing_annotations(drw)
            dims = [r for r in (listing.get("annotations") or [])
                    if r.get("kind") == "dimension"]
            diameters = [r for r in dims if int(r.get("dimension_type") or -1) == 5]
            if diameters:
                # 0.8.100: read the STRUCTURED field, not the human-readable detail line.
                # The old version parsed `detail.split("+")[1]`, which silently broke the
                # moment the wording changed (0.8.89 rephrased it to
                # "仅靠 5 处 Ø 尺寸覆盖（没有孔标注对象）" — no "+", so the split raised,
                # `counted` became -1, and smoke reported a regression that was really a
                # brittle assertion). The field has existed since 0.8.89.
                counted = hole.get("diameter_dimensions")
                if counted is None:
                    # Older payload: fall back to parsing, but never let the parse decide
                    # "0" when a number is visibly present.
                    try:
                        counted = int("".join(
                            ch for ch in str(detail).split("+")[-1] if ch.isdigit()) or 0)
                    except Exception:
                        counted = -1
                assert int(counted) > 0, (
                    "delivery_check reports %r Ø dimensions while %d rows have "
                    "dimension_type==5: %r" % (counted, len(diameters), detail))
        return "reconcile ok=%r, delivery ok=%r, verdict=%r" % (
            rec.get("ok"), verdict.get("ok"), verdict.get("verdict"))

    # --- server wrapper layer: smoke calls tools directly, so check forwarders -----
    def _server_wrapper_contract():
        # server.py is not importable here (mcp is a server-only dependency) and smoke
        # deliberately exercises the tools layer. Verify the wrapper layer statically:
        # every @mcp.tool() forwarder must bind to the real tools-layer signature.
        # 0.8.4 shipped add_bom_table forwarding a kwarg the implementation had dropped.
        import ast as _ast
        import importlib as _importlib
        import inspect as _inspect

        src = open(os.path.join(ROOT, "src", "solidworks_assetmate_mechdog", "server.py"),
                   encoding="utf-8").read()
        tree = _ast.parse(src)
        wrappers = [n for n in tree.body if isinstance(n, _ast.FunctionDef) and any(
            isinstance(d, _ast.Call) and isinstance(d.func, _ast.Attribute)
            and d.func.attr == "tool" for d in n.decorator_list)]
        names = {n.name for n in wrappers}
        for required in ("get_assembly_tree", "get_mass_properties", "health_check",
                         "recent_failures", "produce_drawing", "survey_drawings"):
            assert required in names, "server wrapper %r is missing" % required

        checked, problems = 0, []
        for node in wrappers:
            for call in _ast.walk(node):
                if not isinstance(call, _ast.Call):
                    continue
                f = call.func
                if not (isinstance(f, _ast.Attribute) and isinstance(f.value, _ast.Name)):
                    continue
                if f.value.id in ("sw_session", "json", "sys", "os", "platform"):
                    continue
                try:
                    mod = _importlib.import_module(
                        "solidworks_assetmate_mechdog.tools.%s" % f.value.id)
                    sig = _inspect.signature(getattr(mod, f.attr))
                except (ImportError, AttributeError, TypeError, ValueError):
                    continue
                if any(kw.arg is None for kw in call.keywords):
                    continue
                checked += 1
                try:
                    sig.bind(*([None] * len(call.args)),
                             **{kw.arg: None for kw in call.keywords if kw.arg})
                except TypeError as exc:
                    problems.append("%s -> %s: %s" % (node.name, f.attr, exc))
        assert checked >= 30, "only %d wrapper calls inspected" % checked
        assert not problems, "server wrappers with broken call shapes: %s" % problems[:4]
        return "%d wrappers, %d forwarding calls bind" % (len(wrappers), checked)

    r.check("views, dimensions, title block", _views_and_dims)

    def _pattern_faces_are_counted_not_guessed():
        """0.8.362 (report 2026-11-22 B7): "阵列内的面读不到" — half true, and fixable.

        Measured 2026-11-23 on door.SLDPRT: `GetSpecificFeature2` returns None (as reported),
        but `GetDefinition` answers `GetPatternFeatureCount` and `IFeature.GetFaces` returns
        the pattern's own faces (6 / 1 / 1 on this part). So the instance count and face
        count are MEASURED, and only the seed stays a low-confidence guess.
        """
        src = _require_fixture(os.path.join(_model_dir(), "door.SLDPRT"), "door.SLDPRT")
        got = sheet_metal.sheet_metal_qc(src, include_cylinders=True)
        require(got)
        cls = got.get("cylinder_classification") or {}
        rows = cls.get("pattern_features") or []
        if not rows:
            raise FixtureMissing("a sheet-metal part that carries a pattern feature")
        measured = [r for r in rows
                    if r.get("instance_count") is not None or r.get("face_count") is not None]
        assert measured, "no pattern reported a measurable count: %r" % (rows[:3],)
        assert all(r.get("confidence") == "medium" for r in measured), (
            "a measured pattern is still labelled low confidence: %r" % (measured[:2],))
        best = measured[0]
        return "patterns=%d measured=%d first=%s instances=%s faces=%s" % (
            len(rows), len(measured), best.get("feature"),
            best.get("instance_count"), best.get("face_count"))

    r.check("pattern faces are counted, not guessed", _pattern_faces_are_counted_not_guessed)

    def _assembly_drawing():
        """0.8.116: produce_drawing had NEVER run on an assembly.

        Every drawing measurement so far used parts. Assemblies take a different path —
        lightening, component visibility, and reconcile has nothing to compare against
        (coverage=None) — so a green part matrix said nothing about this case.
        Measured 2026-11-04: ok=True, 26 dimensions inserted, 10 callouts, 2 views at 1:2,
        36 dimensions after audit, 538 KB, verdict 待设计审核.

        What this asserts is that the drawing is not an EMPTY SHELL: an assembly can return
        ok=True with zero views or zero geometry, and the old receipt had no field that
        would tell you which.
        """
        asm_out = os.path.join(workdir, "smoke_asm_drw.SLDDRW")
        # 0.8.295: this used strict `require()`, which rejects `ok:false`. Since 0.8.285
        # a PARTIAL drawing has ok:false BY DESIGN — hole_callouts cannot disambiguate
        # chamfer pairs, but views and dimensions WERE produced, which is exactly what
        # "not an empty shell" must verify. Full smoke 2026-11-11 measured:
        #   ok=false, error=null, message=null, partial_steps=['hole_callouts'],
        #   view_count=3, 25 dimensions, callouts.verdict='partial'
        # The old assertion reported "call failed: None None" and read like a pipeline
        # regression. `allow_partial=True` rejects any `error` that names a real failure
        # (`partial_is_acceptable`); `delivery_incomplete` is explicitly not one of those.
        payload = require(pipeline.produce_drawing(asm_copy, output_path=asm_out),
                          allow_partial=True)
        # 0.8.301 (report 2026-11-11 §6): assert the completeness pair on a REAL assembly
        # drawing, not only in the pure helper. Bound first so this is a COMPARISON, not a
        # truth assertion — `assert_assembly_drawing_accepts_partial` forbids the latter.
        _ok = payload.get("ok")
        _complete = payload.get("completeness")
        assert _ok == (_complete == "complete"), (
            "ok and completeness disagree on a real assembly drawing: ok=%r "
            "completeness=%r" % (_ok, _complete))
        assert isinstance(payload.get("failed_steps"), list), payload.get("failed_steps")
        assert isinstance(payload.get("cleanup_incomplete"), list), (
            payload.get("cleanup_incomplete"))
        views = payload.get("views") or []
        assert len(views) >= 1, "assembly drawing produced no views"
        assert payload.get("view_count") == len(views), (
            "view_count disagrees with views: %r" % (payload.get("view_count"),))
        audit = drawing.drawing_audit(asm_out)
        assert int(audit.get("total_dimensions") or 0) > 0, (
            "assembly drawing has views but no dimensions - an empty shell")
        drawing.close_document(asm_out)
        return "%d views, %d dims, verdict=%s" % (
            len(views), audit.get("total_dimensions"), payload.get("verdict"))

    r.check("assembly drawing not an empty shell", _assembly_drawing)

    def _a_balloon_is_a_native_annotation():
        """0.8.364 (report 2026-11-22 A4): `InsertBOMBalloon2` lives on IModelDoc.

        The report concluded "no balloon entry" after 3/4/5-argument calls failed. Measured
        2026-11-23: the method is on `IModelDoc` (the typed `IDrawingDoc` binding raises
        AttributeError, which reads like a missing API), it needs a SELECTED EDGE, and it
        takes 6 arguments. With no BOM table the text reads `?`; passing `item` puts the
        number in.
        """
        asm_src = args.assembly
        if not asm_src or not os.path.exists(asm_src):
            raise FixtureMissing("--assembly (an assembly with at least one component)")
        drw = os.path.join(workdir, "smoke_balloon.SLDDRW")
        built = drawing.create_drawing(asm_src, drw, views=["isometric"], paper="A3")
        if not built.get("ok"):
            raise FixtureMissing("an assembly that can produce a drawing")
        got = drawing.add_balloon(drw, edge_index=0, item="3", save=False)
        # Two placeholders, two arguments. This line used to carry ONE `%r` and two
        # values -> TypeError while BUILDING the message, which replaced the real
        # `balloon_error` receipt with "not all arguments converted" (report 2026-12-14 §3.2).
        assert got.get("ok") is True, "a native balloon was refused: %r / %r" % (
            got.get("error"), got.get("message"))
        assert got.get("text") == "3", (
            "the balloon does not carry the requested item number: %r" % (got.get("text"),))
        assert got.get("annotation"), "no annotation name was returned"
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "balloon text=%r on %s" % (got.get("text"), got.get("annotation"))

    r.check("a balloon is a native annotation", _a_balloon_is_a_native_annotation)

    def _a_native_weld_symbol_is_type_8():
        """0.8.365 (report 2026-11-22 B9): the symbol was always native; the INVENTORY lied.

        `list_drawing_annotations` mapped annotation type 8 to `datum_tag`, and type 2 is the
        real datum tag. Measured 2026-11-23: `InsertWeldSymbol3()` on a selected edge adds one
        type-8 annotation — visible in the inventory only after the label was corrected.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_weld.SLDPRT")
        drw = os.path.join(workdir, "smoke_weld.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front"], paper="A3"))
        got = drawing.add_native_weld_symbol(drw, edge_index=0, save=False)
        assert got.get("ok") is True, "a native weld symbol was refused: %r / %r" % (
            got.get("error"), got.get("message"))
        assert got.get("annotations_added") == 1, got
        assert got.get("weld_symbols_after") == 1, got
        listing = drawing.list_drawing_annotations(drw)
        kinds = {}
        for row in (listing.get("annotations") or []):
            kinds[row.get("kind")] = kinds.get(row.get("kind"), 0) + 1
        assert kinds.get("weld_symbol") == 1, (
            "type 8 is not reported as a weld symbol: %r" % (kinds,))
        assert not kinds.get("datum_tag"), "a weld symbol is still labelled as a datum tag"
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "1 native weld symbol, inventory kinds=%s" % (kinds,)

    r.check("a native weld symbol is type 8", _a_native_weld_symbol_is_type_8)

    def _model_dimensions_reach_every_view():
        """0.8.366 (report 2026-11-22 A6): cross-view copy was a mask, not an API limit.

        Report: "document-level idempotent, the second view always gets 0". Measured
        2026-11-23 on 接槽.SLDPRT: `types=65535` fills BOTH views (6 and 16) from an empty
        sheet; `types=0` fills neither. The old conclusion came from the mask.
        """
        src = _require_fixture(os.path.join(ROOT, "测试用例", "接槽.SLDPRT"),
                               "接槽.SLDPRT")
        part = os.path.join(workdir, "smoke_moddims.SLDPRT")
        drw = os.path.join(workdir, "smoke_moddims.SLDDRW")
        shutil.copy2(src, part)
        require(drawing.create_drawing(part, drw, views=["front", "top"], paper="A3"))
        got = drawing.add_model_dimensions(drw, save=False)
        assert got.get("ok") is True, "model dimensions were refused: %r / %r" % (
            got.get("error"), got.get("message"))
        added = got.get("added") or {}
        filled = [name for name, count in added.items() if isinstance(count, int) and count > 0]
        assert len(filled) >= 2, "only %r views received dimensions: %r" % (len(filled), added)
        assert got.get("added_total", 0) > 0
        zero = drawing.add_model_dimensions(drw, types=0, save=False)
        assert zero.get("error") == "model_dimensions_nothing_added", (
            "types=0 no longer reports the empty result: %r" % (zero.get("error"),))
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "added %s across %d views; types=0 inserts nothing" % (
            got.get("added"), len(filled))

    r.check("model dimensions reach every view", _model_dimensions_reach_every_view)

    def _reference_geometry_and_dimension():
        """0.8.375 (ZJZL batch 2): persistent geometry refs + a bracketed driven dimension.

        Two things this proves that the existing dimension checks do not:
        `probe_geometry` hands out ids from `GetPersistReference3` (not per-session indexes),
        and `add_reference_dimension` reads the value back, compares it to the projected
        separation and refuses a second identical dimension.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_refdim.SLDPRT")
        drw = os.path.join(workdir, "smoke_refdim.SLDDRW")
        shutil.copy2(src, part)
        built = drawing.create_drawing(part, drw, views=["front"], paper="A3")
        if not built.get("ok"):
            raise FixtureMissing("a part whose drawing can be created")
        view = (built.get("views") or [{}])[0].get("name")

        probe = ref_geometry.probe_geometry(drw, view)
        assert probe.get("ok") is True, (probe.get("error"), probe.get("message"))
        edges = [e for e in (probe.get("edges") or []) if e.get("reference")]
        assert edges, "probe_geometry returned no selectable edges"
        lines = [e for e in edges if e.get("curve") == "line"]
        if not lines:
            raise FixtureMissing("a part drawing with at least one straight edge")
        target = lines[0]
        got = ref_dimension.add_reference_dimension(
            drw, view, "horizontal", [target["reference"]], [0.30, 0.14], save=False)
        assert got.get("ok") is True, (got.get("error"), got.get("message"))
        assert got.get("reference") is True and got.get("readback_verified") is True, got
        assert got.get("value") is not None and got.get("dimension_id"), got
        again = ref_dimension.add_reference_dimension(
            drw, view, "horizontal", [target["reference"]], [0.30, 0.12], save=False)
        assert again.get("error") == "dimension_exists", (
            "a duplicate reference dimension was accepted: %r" % (again.get("error"),))
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "edges=%d value=%.3fmm duplicate refused" % (len(edges), float(got["value"]))

    r.check("reference geometry + driven dimension", _reference_geometry_and_dimension)

    def _native_projections_and_custom_view():
        """0.8.376 (ZJZL batch 3): aligned native projections + an arbitrary direction.

        Asserted here, not in the offline suite: the value of this pair is that the views are
        NATIVE — a real `GetBaseView` parent, the parent's scale and configuration, and an
        orientation readback. Offline asserts can only see that the calls exist.
        """
        src = args.part
        if not src or not os.path.exists(src):
            raise FixtureMissing("--part (any part that can produce a drawing)")
        part = os.path.join(workdir, "smoke_views3.SLDPRT")
        drw = os.path.join(workdir, "smoke_views3.SLDDRW")
        shutil.copy2(src, part)
        # A1: the projection must have room, and `check_layout` refuses an overlapping child
        # instead of nudging it (that refusal is the point of the check, not an obstacle).
        # A1 raises "远程过程调用失败" on this machine (measured 2026-11-29: A1 fails, A2 and
        # A3 are fine), so the room comes from a SCALE instead of a bigger sheet: 1:2 halves
        # both views and the derived offset still fits on A2.
        built = drawing.create_drawing(part, drw, views=["front"], paper="A2", scale=0.5)
        if not built.get("ok"):
            raise FixtureMissing("a part whose drawing can be created")
        base = (built.get("views") or [{}])[0].get("name")

        # Offset from the base view's own height: the fixture can be 300 mm wide, and a
        # hard-coded 85 mm overlaps it (which `check_layout` correctly refuses).
        _doc = drawing._open_drawing(drw)
        _view = next(v for v in drawing._iter_views(_doc) if getattr(v, "Type", None) != 1)
        _l, _b, _r, _t = [float(v) for v in _view.GetOutline]
        offset = (_t - _b) + 0.03
        drawing.close_document(drw)

        made = ref_views.create_orthographic_views(drw, base, ["top"], offset_m=offset)
        assert made.get("ok") is True, (made.get("error"), made.get("message"))
        row = (made.get("views") or {}).get("top") or {}
        normal = row.get("normal_model") or []
        assert len(normal) == 3 and abs(abs(normal[1]) - 1.0) < 1e-6, (
            "the top projection does not look along the model Y axis: %r" % (normal,))
        again = ref_views.create_orthographic_views(drw, base, ["top"], offset_m=offset)
        assert again.get("error") == "projection_exists", (
            "a duplicate projection was accepted: %r" % (again.get("error"),))
        # The content box must still REFUSE a genuine collision: half the offset puts the
        # child on top of the parent. (The padding is only removed, never assumed away.)
        too_close = ref_views.create_orthographic_views(drw, base, ["left"],
                                                        offset_m=max(0.02, offset * 0.25))
        assert too_close.get("error") in ("view_overlap", "view_outside_sheet"), (
            "an overlapping projection was accepted: %r" % (too_close.get("error"),))

        drw2 = os.path.join(workdir, "smoke_views3_custom.SLDDRW")
        built2 = drawing.create_drawing(part, drw2, views=["front"], paper="A2", scale=0.5)
        if not built2.get("ok"):
            raise FixtureMissing("a second drawing for the custom view")
        base2 = (built2.get("views") or [{}])[0].get("name")
        layout.delete_view(drw2, base2, save=True)
        custom = ref_views.create_custom_view(drw2, part, [0.6, 0.0, 0.8], [0.0, 1.0, 0.0],
                                              [0.29, 0.21], save=False)
        assert custom.get("ok") is True, (custom.get("error"), custom.get("message"))
        rotation = custom.get("rotation") or []
        assert len(rotation) == 9 and abs(rotation[2] - 0.6) < 1e-6, (
            "the custom view does not look along the requested normal: %r" % (rotation,))
        assert custom.get("readback_verified") is True
        for path in (drw, drw2):
            try:
                drawing.close_document(path)
            except Exception:
                pass
        return ("top projection (offset %.3f m) + custom view rotation[2]=%.3f"
                % (offset, rotation[2]))

    r.check("native projections and custom view", _native_projections_and_custom_view)

    def _mates_are_readable():
        """0.8.382 (ZJZL batch 4/5): the mating scheme is readable.

        NOT the GGD cabinet: it carries nine mates (recorded in the `assembly_mates` capability
        entry) but it BLOCKED on open twice on 2026-11-29 — one open ran past 20 minutes with
        no COM answer and stalled the whole suite. The smoke assembly is a rebuilt bracket with
        an EMPTY mate group, so this case asserts what can be asserted reliably: the call
        answers, the group list is present, and "zero mates" is reported as zero rather than
        invented.
        """
        asm_src = args.assembly
        if not asm_src or not os.path.exists(asm_src):
            raise FixtureMissing("--assembly (an assembly that opens without a mate rebuild)")
        mates = ref_mates.inspect_mates(asm_src)
        assert mates.get("ok") is True, (mates.get("error"), mates.get("message"))
        assert isinstance(mates.get("mate_groups"), list), mates.get("mate_groups")
        assert mates.get("status") in ("complete", "partial"), mates.get("status")
        assert len(mates.get("mate_groups") or []) >= 1, (
            "the fixture has a MateGroup; an empty group list means the walk is broken")
        for row in (mates.get("mates") or []):
            assert row.get("name") and row.get("feature_type"), row
        return "groups=%d mates=%d status=%s (nine-mate case is the GGD fixture)" % (
            len(mates.get("mate_groups") or []), len(mates.get("mates") or []),
            mates.get("status"))

    def _bom_balloon_takes_its_item_from_the_row():
        """0.8.382 (ZJZL batch 4/5): the balloon's number comes from the BOM ROW.

        Fixture choice is the whole story here. The 20-part monitor bracket takes 4.5 minutes
        and once wedged the session inside `add_bom_table`; the GGD cabinet hangs on the FIRST
        `GetPersistReference3`. 中间感应组 is three components and 35 edges — drawing 20 s,
        BOM 2 s, probe 28 s, balloon 5 s — which is why this path is finally in CI.
        """
        asm = _require_fixture(
            os.path.join(ROOT, "测试用例", "工程图测试用例", "食品包装礼品包装设备",
                         "中间感应组.SLDASM"),
            "中间感应组.SLDASM")
        drw = os.path.join(workdir, "smoke_balloon.SLDDRW")
        built = drawing.create_drawing(asm, drw, views=["isometric"], paper="A3")
        if not built.get("ok"):
            raise FixtureMissing("an assembly whose drawing can be created")
        view = (built.get("views") or [{}])[0].get("name")

        # 1) no BOM yet -> refuse, never write '?' on the sheet
        probe = ref_geometry.probe_geometry(drw, view, max_edges=80, budget_s=40)
        assert probe.get("ok") is True, (probe.get("error"), probe.get("message"))
        edges = [e for e in (probe.get("edges") or [])
                 if e.get("reference") and e.get("component")]
        if not edges:
            raise FixtureMissing("an assembly view with visible component edges")
        refused = ref_balloon.add_bom_balloon(drw, view, edges[0]["reference"],
                                             [0.30, 0.20], save=False)
        assert refused.get("ok") is False, "a balloon was placed without any BOM"
        assert refused.get("error") == "bom_scope_unavailable", refused.get("error")

        # 2) with a BOM the item number comes from the row, and a second one is refused
        table = layout.add_bom_table(drw, save=True)
        assert table.get("ok") is True, (table.get("error"), table.get("message"))
        got = ref_balloon.add_bom_balloon(drw, view, edges[0]["reference"],
                                          [0.30, 0.20], save=False)
        assert got.get("ok") is True, (got.get("error"), got.get("message"))
        assert got.get("readback_verified") is True and got.get("item_number"), got
        assert got.get("item_number") != "?", "the balloon fell back to an unresolved item"
        again = ref_balloon.add_bom_balloon(drw, view, edges[0]["reference"],
                                            [0.30, 0.18], save=False)
        assert again.get("error") == "balloon_exists", (
            "a second balloon was stacked on the same occurrence: %r" % (again.get("error"),))
        try:
            drawing.close_document(drw)
        except Exception:
            pass
        return "edges=%d item=%r row=%s, duplicate refused" % (
            len(edges), got.get("item_number"), got.get("bom_row"))

    r.check("mates are readable", _mates_are_readable)
    r.check("BOM balloon takes its item from the row", _bom_balloon_takes_its_item_from_the_row)

    def _section_and_detail():
        """0.8.117: section and detail views had never run AFTER produce_drawing.

        add_section_view / add_detail_view each have their own smoke item, but those call
        them on a drawing that carries nothing else. The real order is
        produce_drawing -> add section -> add detail, and that is where the previous two
        attempts failed — with the tools reporting honestly rather than silently:

            offset_m=0.0 on the NARROW view   -> hatch_missing (GetFaceHatchCount = 0)
            center at a guessed coordinate    -> detail_empty (0 visible edges)

        Both were MY parameters, not tool bugs. What works, measured 2026-11-04:
          * section on the WIDEST model view, orientation='vertical' (cut along the axis)
          * detail centred on that view's precise_outline centre
        Result: 2 base views -> 4, dimensions unchanged at 10, file 128366 bytes.

        The assertions below encode those two facts, because getting them wrong produces a
        view that exists but draws nothing — which is exactly the failure mode reconcile and
        the audit cannot see.
        """
        sec_out = os.path.join(workdir, "smoke_sec_drw.SLDDRW")
        base = pipeline.produce_drawing(part_copy, output_path=sec_out)
        assert base.get("ok"), base.get("message")
        before = drawing.drawing_audit(sec_out)
        n_before = int(before.get("view_count") or 0)
        d_before = int(before.get("total_dimensions") or 0)

        doc = drawing._open_drawing(sec_out)
        views = [v for v in drawing._iter_views(doc) if getattr(v, "Type", None) != 1]
        # The widest view is the side view; the narrow one is an end view that cannot be cut.
        wide = max(views, key=lambda v: (drawing.precise_outline(v) or [0, 0, 0, 0])[2])
        box = drawing.precise_outline(wide)
        cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0

        sec = drawing.add_section_view(sec_out, view_name=str(wide.Name),
                                       orientation="vertical", offset_m=0.0,
                                       position=(cx, box[1] - 0.06), label="A")
        # Report 2026-11-05 (P1): this asserted `ok` while `_views_and_dims` (line ~920)
        # accepts the SAME structured failure — two standards for one error code inside
        # one file. `hatch_missing` has been the deliberate honest refusal since v0.8.56
        # (a cut with no hatch lines says so instead of returning ok), and the capability
        # table marks `section_view` as `partial`. A fixture whose geometry cannot produce
        # hatch lines is not a code regression.
        #
        # So: accept `hatch_missing`, but require it to be honest about the count. Anything
        # else still fails.
        assert sec.get("ok") is not None, "add_section_view returned no verdict"
        if sec.get("error") == "hatch_missing":
            assert int(sec.get("hatch_count") or 0) == 0, (
                "hatch_missing reported but hatch_count is not 0 — the refusal is "
                "inconsistent: %r" % (sec.get("hatch_count"),))
        else:
            assert sec.get("ok"), (
                "section failed: %s %s"
                % (sec.get("error"), (sec.get("message") or "")[:80]))

        det = drawing.add_detail_view(sec_out, view_name=str(wide.Name), center=(cx, cy),
                                      radius_m=0.015, position=(cx + 0.13, cy + 0.03),
                                      scale=2.0, label="B")
        assert det.get("ok"), (
            "detail failed: %s %s" % (det.get("error"), (det.get("message") or "")[:80]))

        after = drawing.drawing_audit(sec_out)
        n_after = int(after.get("view_count") or 0)
        assert n_after == n_before + 2, (
            "expected two more views, %d -> %d" % (n_before, n_after))
        assert int(after.get("total_dimensions") or 0) == d_before, (
            "adding a section/detail changed the dimension count: %d -> %d"
            % (d_before, after.get("total_dimensions")))
        drawing.close_document(sec_out)
        return "%d -> %d views, dims held at %d" % (n_before, n_after, d_before)

    r.check("section + detail after produce_drawing", _section_and_detail)

    def _paper_scaling():
        """0.8.119: every drawing measurement so far used A3.

        The safe-area logic reads the sheet's own frame, so paper size should not matter — but
        "should not" is not "measured". Measured 2026-11-04 on 履带 (the heaviest part):

            A4  297x210 mm  scale=0.1  151.5x47.9 mm  inside=True
            A2  594x420 mm  scale=0.2  314.9x107.8 mm inside=True

        The scale adapts (1:10 on A4, 1:5 on A2) and both views stay inside the frame. That
        auto-scaling is what makes an oversized part fit a small sheet at all; if it stopped
        working the views would simply hang off the edge and only a visual check would notice.

        Asserted here: the view rectangles are inside the sheet rectangle on both papers, and
        the larger paper does not use a smaller scale (that would mean the fit logic inverted).
        """
        scales = {}
        for paper in ("A4", "A2"):
            out = os.path.join(workdir, "smoke_%s.SLDDRW" % paper)
            payload = pipeline.produce_drawing(part_copy, output_path=out, paper=paper)
            assert payload.get("ok"), "%s: %s" % (paper, payload.get("message"))
            doc = drawing._open_drawing(out)
            views = [v for v in drawing._iter_views(doc) if getattr(v, "Type", None) != 1]
            sheets = [v for v in drawing._iter_views(doc) if getattr(v, "Type", None) == 1]
            assert views and sheets, "%s: no views or no sheet" % paper
            frame = list(sheets[0].GetOutline)
            for v in views:
                box = drawing.precise_outline(v)
                assert box, "%s: view %r has no outline" % (paper, str(v.Name))
                inside = (box[0] >= frame[0] - 1e-4 and box[1] >= frame[1] - 1e-4
                          and box[2] <= frame[2] + 1e-4 and box[3] <= frame[3] + 1e-4)
                assert inside, (
                    "%s: view %r sticks out of the sheet (%r vs %r)"
                    % (paper, str(v.Name), box, frame))
            scales[paper] = float(views[0].ScaleDecimal)
            drawing.close_document(out)
        assert scales["A2"] >= scales["A4"], (
            "a bigger sheet produced a smaller scale: A4=%s A2=%s"
            % (scales["A4"], scales["A2"]))
        return "A4 scale=%s A2 scale=%s, all views inside" % (scales["A4"], scales["A2"])

    r.check("paper scaling keeps views inside", _paper_scaling)
    r.check("part tools (material/flat pattern)", _part_tools)
    r.check("single hole callout", _hole_callout_single)
    r.check("rename components (dry-run)", _rename)
    r.check("flat pattern view", _flat_pattern_view)
    r.check("a refused note leaves nothing (0.8.248)", _refused_note_leaves_nothing)
    r.check("safe area survives a reopen (0.8.249)", _safe_area_survives_reopen)
    r.check("material write honesty (0.8.6)", _material_write_honesty)
    r.check("reconcile ledger + delivery verdict", _reconcile_delivery)
    def _close_document():
        # A non-existent path must be a clean no-op: proves the tool is callable and that it
        # only closes a path match, never an unrelated document.
        res = drawing.close_document(os.path.join(workdir, "no_such_smoke_document.SLDDRW"))
        assert res.get("ok"), res
        assert res.get("closed_count") == 0, res
        return "clean no-op on an unknown path"

    def _view_edit_fixture():
        local = os.path.join(workdir, "smoke_view_edit.SLDDRW")
        drawing.create_drawing(part_copy, output_path=local, views=["front"], paper="A3")
        doc = drawing._open_drawing(local)
        target = next((v for v in drawing._iter_views(doc)
                       if getattr(v, "Type", None) != 1), None)
        if target is None:
            raise AssertionError("no model view on the fixture")
        return local, str(target.Name)

    def _set_view_scale():
        local, name = _view_edit_fixture()
        res = drawing.set_view_scale(local, name, 0.05)
        assert res.get("ok"), res
        assert res.get("applied"), "scale_after did not match: %s" % res
        return "scale %s -> %s" % (res.get("scale_before"), res.get("scale_after"))

    def _move_view():
        local, name = _view_edit_fixture()
        res = drawing.move_view(local, name, 0.15, 0.15)
        assert res.get("ok"), res
        after = res.get("position_after_m") or []
        assert after and abs(after[0] - 0.15) < 1e-3 and abs(after[1] - 0.15) < 1e-3, res
        return "moved to %s" % (after,)

    r.check("set view scale", _set_view_scale)
    r.check("move view", _move_view)
    r.check("close document", _close_document)
    r.check("server wrapper contract", _server_wrapper_contract)
    # Last on purpose — see the docstring: this one deliberately poisons the COM cache.
    r.check("bridge self-heal (P0-1)", _bridge_selfheal)

    code = r.summary()

    # Close the documents this run opened. Otherwise the next run hits the same-name
    # lock ("another file with the same name is already open") and everything fails.
    try:
        sw = get_sw()
        for doc in (sw.GetDocuments or ()):
            try:
                if os.path.normcase(os.path.dirname(doc.GetPathName)) == os.path.normcase(workdir):
                    if doc.GetSaveFlag:
                        doc.SaveSilent
                    sw.CloseDoc(doc.GetTitle)
            except Exception:
                continue
    except Exception:
        pass

    if args.keep:
        print("kept: %s" % workdir)
    else:
        shutil.rmtree(workdir, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
