"""Provider tests for fontTools adapter."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont, newTable
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0
from fontTools.ttLib.tables.TupleVariation import TupleVariation

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
FONT = os.path.join(ROOT, "conformance", "fixtures", "font", "sample.ttf")
JAPANESE = os.path.join(ROOT, "conformance", "fixtures", "font", "japanese.otf")

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{}</svg>'
SQUARE = SVG.format('<path d="M6 6h12v12H6z"/>')


class FontToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def invoke(self, cap, font_path=FONT, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        fmt = os.path.splitext(font_path)[1].lstrip(".")
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {"font": {"path": font_path, "format": fmt}}, "output_dir": out_dir,
        }})[0]

    def test_web_and_desktop_roundtrip(self):
        web = self.invoke("font.convert.web@1", settings={"format": "woff2"})["result"]["outputs"]["font"]
        self.assertEqual(web["format"], "woff2")
        desk = self.invoke("font.convert.desktop@1", font_path=web["path"])["result"]["outputs"]["font"]
        self.assertEqual(desk["format"], "ttf")

    def icon_font(self, codes, symbol=False):
        path = os.path.join(self.tmp, "icons.ttf")
        names = [".notdef", *(f"icon{code:x}" for code in codes)]
        builder = FontBuilder(1000)
        builder.setupGlyphOrder(names)
        builder.setupCharacterMap(dict(zip(codes, names[1:])))
        glyphs = {}
        for size, name in enumerate(names, 1):
            pen = TTGlyphPen(None)
            pen.moveTo((0, 0))
            pen.lineTo((size * 100, 0))
            pen.lineTo((size * 100, 500))
            pen.closePath()
            glyphs[name] = pen.glyph()
        builder.setupGlyf(glyphs)
        builder.setupHorizontalMetrics({name: (600, 0) for name in names})
        builder.setupHorizontalHeader(ascent=800, descent=-200)
        builder.setupNameTable({"familyName": "Icons", "styleName": "Regular"})
        builder.setupOS2()
        builder.setupPost()
        if symbol:      # how Wingdings stores its characters
            table = builder.font["cmap"].getcmap(3, 1)
            table.platEncID = 0
            builder.font["cmap"].tables = [table]
        builder.save(path)
        return path

    def outputs(self, *args, **kwargs):
        reply = self.invoke(*args, **kwargs)
        self.assertNotIn("error", reply)
        (output,) = reply["result"]["outputs"].values()
        return output

    def test_symbol_fonts_are_read(self):
        font = self.icon_font([0xF041, 0xF042, 0xF043], symbol=True)
        with open(self.outputs("font.inspect.coverage@1", font, {"text": "AZ\uf042"})["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual((report["covered"], report["missing"]), (["A", "\uf042"], ["Z"]))
        svg = self.outputs("font.convert.glyphs-to-svg@1", font, {"text": "AB"})
        self.assertEqual(svg["props"]["paths"], 2)
        for text in ("A", "\uf041"):
            with self.subTest(text=text):
                small = self.outputs("font.subset.characters@1", font, {"text": text, "format": "ttf"})
                with TTFont(small["path"]) as subset:
                    self.assertEqual(list(subset["cmap"].getcmap(3, 0).cmap), [0xF041])
                    self.assertEqual(len(subset.getGlyphOrder()), 2)
        self.assertIn("'Z'", self.invoke("font.subset.characters@1", font, {"text": "Z"})["error"]["message"])

    def test_subset_by_code_from_a_font_without_letters(self):
        font = self.icon_font([0x41, 0xE001, 0xE002])
        small = self.outputs("font.subset.characters@1", font, {"text": "ABC", "unicodes": "U+E002", "format": "ttf"})
        with TTFont(small["path"]) as subset:
            self.assertEqual(list(subset.getBestCmap()), [0xE002])
        for settings, message in (({"text": "XYZ", "unicodes": "U+E002"}, "'XYZ'"),
                                  ({"text": "", "unicodes": "stars"}, "U+0041")):
            with self.subTest(settings=settings):
                self.assertIn(message, self.invoke("font.subset.characters@1", font, settings)["error"]["message"])
        # a font with letters still gets the default ones too
        both = self.outputs("font.subset.characters@1", FONT, {"text": "ABC", "unicodes": "U+0061", "format": "ttf"})
        with TTFont(both["path"]) as subset:
            self.assertEqual(sorted(map(chr, subset.getBestCmap())), list("ABCa"))

    def test_collections_name_their_fonts(self):
        path = os.path.join(self.tmp, "family.ttc")
        collection = TTCollection()
        collection.fonts = [TTFont(FONT), TTFont(self.icon_font([0xE001]))]
        collection.save(path)
        for cap in ("font.inspect.metadata@1", "font.convert.web@1", "font.edit.rename@1"):
            with self.subTest(cap):
                message = self.invoke(cap, path)["error"]["message"]
                self.assertIn("collection of 2 fonts (Workshop Sample", message)
                self.assertIn("Icons", message)

    def test_renaming_sets_the_marks_for_bold_and_italic(self):
        path = FONT
        for style, selection, mac in (("Bold", 1 << 5, 1), ("Italic", 1, 2), ("bold italic", 1 << 5 | 1, 3),
                                      ("Black Italic", 1, 2), ("Light", 1 << 6, 0), ("Regular", 1 << 6, 0)):
            with self.subTest(style=style):
                path = self.outputs("font.edit.rename@1", path, {"family": "Demo", "style": style})["path"]
                with TTFont(path) as font:
                    self.assertEqual(font["OS/2"].fsSelection & 0b1100001, selection)
                    self.assertEqual(font["head"].macStyle, mac)

    def test_rename_needs_a_name(self):
        self.assertIn("family name is empty", self.invoke("font.edit.rename@1", settings={"family": " "})["error"]["message"])

    def test_static_instance_pins_unspecified_axes_at_defaults(self):
        path = os.path.join(self.tmp, "variable.ttf")
        with TTFont(FONT) as font:
            builder = FontBuilder(font=font)
            builder.setupFvar([("wght", 100, 400, 900, "Weight"), ("wdth", 50, 100, 150, "Width")], [])
            builder.setupGvar({})
            builder.save(path)
        result = self.invoke("font.instance.static@1", path, {"axes": "wght=700"})["result"]["outputs"]["font"]
        with TTFont(result["path"]) as static:
            self.assertNotIn("fvar", static)
            self.assertEqual(static["OS/2"].usWeightClass, 700)

    def test_static_instance_rejects_unusable_axes(self):
        path = os.path.join(self.tmp, "variable.ttf")
        with TTFont(FONT) as font:
            builder = FontBuilder(font=font)
            builder.setupFvar([("wdth", 50, 100, 150, "Width")], [])
            builder.setupGvar({})
            builder.save(path)
        for axes, message in (("WDTH=80", "no axis WDTH"), ("wdth:80", "axis=value"), ("80", "axis=value")):
            with self.subTest(axes=axes):
                response = self.invoke("font.instance.static@1", path, {"axes": axes})
                self.assertIn(message, response["error"]["message"])
        self.assertIn("result", self.invoke("font.instance.static@1", path))

    def variable(self, axes, instances=(), names=()):
        path = os.path.join(self.tmp, "named.ttf")
        with TTFont(FONT) as font:
            builder = FontBuilder(font=font)
            builder.setupNameTable({"familyName": "Demo", "styleName": "Regular"})
            for name_id, language, text in names:
                font["name"].setName(text, name_id, 3, 1, language)
            builder.setupFvar(axes, [{"location": place, "stylename": style} for style, place in instances])
            builder.setupGvar({})
            builder.save(path)
        return path

    def test_static_instances_are_named_for_their_style(self):
        path = self.variable(
            [("wght", 100, 400, 900, "Weight"), ("wdth", 50, 100, 150, "Width")],
            [("Bold", {"wght": 700, "wdth": 100}), ("Light Italic", {"wght": 300, "wdth": 100}),
             ("Condensed Bold", {"wght": 700, "wdth": 50})],
            [(1, 0x411, "Old Name"), (25, 0x409, "DemoVariable")])
        for axes, linked, style, ps in (
                ("wght=700", ("Demo", "Bold"), "Bold", "Demo-Bold"),
                ("wght=300", ("Demo Light", "Italic"), "Light Italic", "Demo-LightItalic"),
                ("wght=700,wdth=50", ("Demo Condensed Bold", "Regular"), "Condensed Bold", "Demo-CondensedBold"),
                ("wght=650", ("Demo wght650", "Regular"), "wght650", "Demo-wght650")):
            with self.subTest(axes=axes):
                result = self.invoke("font.instance.static@1", path, {"axes": axes})["result"]["outputs"]["font"]
                with TTFont(result["path"]) as font:
                    name = font["name"].getDebugName
                    self.assertEqual((name(1), name(2)), linked)     # the four styles every app can group
                    self.assertEqual((name(16), name(17), name(4), name(6)), ("Demo", style, f"Demo {style}", ps))
                    self.assertNotIn("Old Name", {record.toUnicode() for record in font["name"].names})
                    self.assertIsNone(name(25))
                    self.assertEqual(bool(font["OS/2"].fsSelection & 1 << 5), linked[1] == "Bold")
                    self.assertEqual(bool(font["head"].macStyle & 0b10), linked[1] == "Italic")
                meta = self.invoke("font.inspect.metadata@1", result["path"])["result"]["outputs"]["metadata"]
                self.assertEqual(meta["props"]["family"], "Demo")

    def test_a_static_instance_at_the_default_keeps_its_names(self):
        path = self.variable([("wght", 100, 400, 900, "Weight")], [("Book", {"wght": 400})])
        result = self.invoke("font.instance.static@1", path)["result"]["outputs"]["font"]
        with TTFont(result["path"]) as font:
            self.assertEqual([font["name"].getDebugName(i) for i in (1, 2)], ["Demo", "Regular"])

    def test_static_instance_refuses_what_the_font_cannot_do(self):
        path = self.variable([("wght", 300, 400, 700, "Weight")])
        for font, axes, message in ((path, "wght=900", "wght goes from 300 to 700"),
                                    (path, "wght=nan", "wght goes from 300 to 700"),
                                    (FONT, "wght=700", "not a variable font")):
            with self.subTest(axes=axes, font=font):
                response = self.invoke("font.instance.static@1", font, {"axes": axes})
                self.assertIn(message, response["error"]["message"])

    def test_the_default_weight_works_when_the_font_starts_heavier(self):
        path = self.variable([("wght", 500, 600, 900, "Weight")], [("Medium", {"wght": 500})])
        result = self.invoke("font.instance.static@1", path, {"axes": "wght=400"})["result"]["outputs"]["font"]
        with TTFont(result["path"]) as font:
            self.assertEqual((font["OS/2"].usWeightClass, font["name"].getDebugName(17)), (500, "Medium"))

    def test_outline_conversion_keeps_names_metrics_and_features(self):
        path = os.path.join(self.tmp, "featured.ttf")
        with TTFont(FONT) as font:
            font["name"].setName("Test license", 13, 3, 1, 0x409)
            first = font.getGlyphOrder()[1]
            FontBuilder(font=font).addOpenTypeFeatures(f"feature kern {{ pos {first} {first} -20; }} kern;")
            font.save(path)
            ascent = font["OS/2"].usWinAscent
        for target in ("otf", "ttf"):
            path = self.invoke("font.convert.outlines@1", path, {"target": target})["result"]["outputs"]["font"]["path"]
            with TTFont(path) as converted:
                self.assertEqual("CFF " in converted, target == "otf")
                self.assertIn("GPOS", converted)
                self.assertEqual(converted["name"].getDebugName(13), "Test license")
                self.assertEqual(converted["OS/2"].usWinAscent, ascent)

    def test_coverage_lists_every_codepoint(self):
        path = os.path.join(self.tmp, "many.ttf")
        with TTFont(FONT) as font:
            font.getBestCmap().update(dict.fromkeys(range(0x400, 0x500), "A"))
            font.save(path)
        coverage = self.invoke("font.inspect.coverage@1", path)["result"]["outputs"]["coverage"]
        with open(coverage["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual(len(report["codepoints_hex"]), report["codepoint_count"])
        self.assertEqual(report["sample_checked"], "ABC")

    def test_subset_of_an_otf_font_is_named_otf(self):
        otf = self.invoke("font.convert.outlines@1", settings={"target": "otf"})["result"]["outputs"]["font"]["path"]
        for source, expected in ((otf, "otf"), (FONT, "ttf")):
            font = self.invoke("font.subset.characters@1", source, {"text": "A", "format": "ttf"})["result"]["outputs"]["font"]
            self.assertEqual((font["format"], os.path.splitext(font["path"])[1]), (expected, f".{expected}"))

    def test_subset_refuses_letters_the_font_does_not_have(self):
        for settings, message in (({"text": "A\u4f60B\u597d"}, "does not have these characters: '\u4f60\u597d'"),
                                  ({"text": "A\ue000"}, "does not have these characters: " + repr("\ue000")),
                                  ({"text": "", "unicodes": "U+4E00-4EFF"}, "none of the characters"),
                                  ({"text": "", "unicodes": ""}, "none of the characters")):
            with self.subTest(settings=settings):
                response = self.invoke("font.subset.characters@1", settings=settings)
                self.assertIn(message, response["error"]["message"])

    def test_subset_allows_line_breaks_and_gaps_in_ranges(self):
        for settings in ({"text": "A\r\n\tB\ufe0f\u200d"}, {"text": "A", "unicodes": "U+0041-4EFF"}):
            with self.subTest(settings=settings):
                self.assertIn("result", self.invoke("font.subset.characters@1", settings=settings))

    def test_rename_leaves_no_old_names(self):
        path = os.path.join(self.tmp, "localized.ttf")
        with TTFont(FONT) as font:
            font["name"].setName("Old Name", 1, 1, 0, 0)
            font["name"].setName("Old Name", 4, 3, 1, 0x411)
            for name_id in (3, 21, 25):
                font["name"].setName("Old Name", name_id, 3, 1, 0x409)
            font.save(path)
        renamed = self.invoke("font.edit.rename@1", path, {"family": "New", "style": "Bold"})["result"]["outputs"]["font"]
        with TTFont(renamed["path"]) as font:
            names = {r.toUnicode() for r in font["name"].names if r.nameID in (1, 3, 4, 21, 25)}
        self.assertEqual(names, {"New", "New Bold", "New-Bold"})

    def test_rename_reaches_the_names_inside_postscript_outlines(self):
        otf = self.invoke("font.convert.outlines@1", settings={"target": "otf"})["result"]["outputs"]["font"]["path"]
        for family, ps, full, inner in (
                ("New", "New-Bold", "New Bold", "New"),
                ("Zo\u00eb Sans", "ZoSans7eceb023-Bold", "Zo\u00eb Sans Bold", "Zo\u00eb Sans"),
                ("\u062e\u0648\u0634", "Font80d781c8-Bold", "Font80d781c8-Bold", "Font80d781c8-Bold")):
            with self.subTest(family=family):
                renamed = self.invoke("font.edit.rename@1", otf, {"family": family, "style": "Bold"})
                with TTFont(renamed["result"]["outputs"]["font"]["path"]) as font:
                    cff = font["CFF "].cff
                    self.assertEqual((cff.fontNames, cff[0].FullName, cff[0].FamilyName), ([ps], full, inner))
                    self.assertEqual(font["name"].getDebugName(6), ps)
                    self.assertEqual(font["name"].getDebugName(1), family)
                    self.assertEqual(len(cff[0].CharStrings), len(font.getGlyphOrder()))

    def test_postscript_names_are_valid_and_tell_fonts_apart(self):
        named = [("\u6b22\u8fce", "Regular"), ("\u4f60\u597d", "Regular"), ("New", "\u7c97\u4f53"), ("New", "Regular"),
                 ("\u0416-1", "\u041a\u0443\u0440\u0441\u0438\u0432"), ("\u0416" * 200, "Bold" * 40)]
        found = set()
        for family, style in named:
            renamed = self.invoke("font.edit.rename@1", settings={"family": family, "style": style})
            with TTFont(renamed["result"]["outputs"]["font"]["path"]) as font:
                ps, unique = (font["name"].getDebugName(i) for i in (6, 3))
            self.assertRegex(ps, r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
            found.add((ps, unique))
        self.assertEqual(len({ps for ps, _ in found}), len(named))
        self.assertEqual(len({unique for _, unique in found}), len(named))

    def test_fonts_named_in_another_script_can_change_outlines(self):
        path = self.invoke("font.edit.rename@1", settings={"family": "\u6b22\u8fce", "style": "Regular"})
        for target in ("otf", "ttf"):
            path = path["result"]["outputs"]["font"]["path"]
            path = self.invoke("font.convert.outlines@1", path, {"target": target})
            with TTFont(path["result"]["outputs"]["font"]["path"]) as font:
                self.assertEqual(font["name"].getDebugName(1), "\u6b22\u8fce")
                self.assertTrue(font["name"].getDebugName(6).isascii())

    def test_metadata_coverage_rename_subset_and_svg(self):
        meta = self.invoke("font.inspect.metadata@1")["result"]["outputs"]["metadata"]
        self.assertGreater(meta["props"]["glyph_count"], 3)

        cov = self.invoke("font.inspect.coverage@1", settings={"text": "ABC"})["result"]["outputs"]["coverage"]
        self.assertTrue(cov["props"]["all_covered"])

        renamed = self.invoke("font.edit.rename@1", settings={"family": "Studio Sans", "style": "Bold"})["result"]["outputs"]["font"]
        meta2 = self.invoke("font.inspect.metadata@1", font_path=renamed["path"])["result"]["outputs"]["metadata"]
        self.assertEqual(meta2["props"]["family"], "Studio Sans")

        sub = self.invoke("font.subset.characters@1", settings={"text": "A", "unicodes": "", "format": "woff2"})["result"]["outputs"]["font"]
        self.assertLess(sub["props"]["glyphs_after"], sub["props"]["glyphs_before"])

        svg = self.invoke("font.convert.glyphs-to-svg@1", settings={"text": "AB"})["result"]["outputs"]["vector"]
        with open(svg["path"], encoding="utf-8") as f:
            self.assertIn("<path", f.read())
        boxes = self.invoke("font.convert.glyphs-to-svg@1", settings={"text": "A\u4f60B\u597d"})
        self.assertIn("does not have these characters: '\u4f60\u597d'", boxes["error"]["message"])

        static = self.invoke("font.instance.static@1")["result"]["outputs"]["font"]
        self.assertTrue(os.path.isfile(static["path"]))

    def build(self, icons, settings=None, codes=None):
        path = os.path.join(tempfile.mkdtemp(dir=self.tmp), "icons.zip")
        with zipfile.ZipFile(path, "w") as archive:
            for name, svg in icons.items():
                archive.writestr(name, svg)
        inputs = {"icons": {"path": path, "format": "zip"}}
        if codes is not None:
            inputs["codes"] = {"path": os.path.join(self.tmp, "codes.json"), "format": "json"}
            with open(inputs["codes"]["path"], "w", encoding="utf-8") as file:
                json.dump(codes, file)
        return self.call({"method": "invoke", "params": {
            "capability": "vector.convert.icon-font@1", "settings": settings or {}, "inputs": inputs,
            "output_dir": tempfile.mkdtemp(dir=self.tmp)}})[0]

    def files(self, icons, settings=None, codes=None):
        response = self.build(icons, settings, codes)
        self.assertIn("result", response, response)
        output = response["result"]["outputs"]["archive"]
        with zipfile.ZipFile(output["path"]) as archive:
            return {name: archive.read(name) for name in archive.namelist()}, output["props"]

    def error(self, icons, **more):
        return self.build(icons, **more)["error"]["message"]

    def ink(self, svg, settings=None):
        """(covered area, bounds, advance) of one icon, in shares of the font's height."""
        files, _ = self.files({"x.svg": svg}, settings)
        with TTFont(io.BytesIO(files["icons.ttf"])) as font:
            name, glyphs, em = font.getBestCmap()[0xE000], font.getGlyphSet(), font["head"].unitsPerEm
            area, bounds = AreaPen(glyphs), BoundsPen(glyphs)
            glyphs[name].draw(area)
            glyphs[name].draw(bounds)
            # TrueType wants outer edges clockwise, which counts as a negative area.
            return -area.value / em ** 2, tuple(round(v / em, 3) for v in bounds.bounds), glyphs[name].width / em

    def test_icon_font_holds_every_icon_with_its_name_and_code(self):
        files, props = self.files({"Arrow Left.svg": SQUARE, "home.svg": SQUARE, "__MACOSX/._home.svg": "x",
                                   "notes.txt": "x", "\u062e\u0627\u0646\u0647.svg": SQUARE}, {"name": "My Icons", "prefix": "ui"})
        self.assertEqual(list(files), ["my-icons.woff2", "my-icons.ttf", "my-icons.css", "icons.json", "preview.html"])
        self.assertEqual(props["icons"], 3)
        listing = json.loads(files["icons.json"])["icons"]
        self.assertEqual(listing, {"arrow-left": "e000", "home": "e001", "\u062e\u0627\u0646\u0647": "e002"})
        css = files["my-icons.css"].decode()
        self.assertIn('.ui-home::before { content: "\\e001"; }', css)
        self.assertIn('font-family: "My Icons"', css)
        for name in ("my-icons.woff2", "my-icons.ttf"):
            with TTFont(io.BytesIO(files[name])) as font:
                self.assertLessEqual({0xE000, 0xE001, 0xE002}, set(font.getBestCmap()))
                self.assertEqual(font["name"].getDebugName(1), "My Icons")

    def test_icons_keep_their_place_and_size_unless_trimmed(self):
        area, bounds, advance = self.ink(SQUARE)
        self.assertAlmostEqual(area, 0.25, places=3)
        self.assertEqual((bounds, advance), ((0.25, 0.25, 0.75, 0.75), 1))
        area, bounds, advance = self.ink(SVG.format('<path d="M2 2h4v2H2z"/>'), {"trim": True})
        self.assertEqual((bounds, advance), ((0, 0.25, 1, 0.75), 1))
        wide = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 24"><path d="M0 0h48v12H0z"/></svg>'
        self.assertEqual(self.ink(wide)[1:], ((0, 0.5, 2, 1), 2))       # the top of the drawing is the top of the glyph

    def test_strokes_holes_clips_and_masks_are_kept(self):
        cases = {
            "stroke": ('<path d="M4 12h16" stroke="#000" stroke-width="3"/>', 48),
            "even-odd hole": ('<path fill-rule="evenodd" d="M2 2h20v20H2zM6 6h12v12H6z"/>', 256),
            "stroked box": ('<path d="M4 4h16v16H4z" fill="none" stroke="#000" stroke-width="2"/>', 128),
            "overlap": ('<path d="M2 2h12v12H2z"/><path d="M8 8h12v12H8z"/>', 252),
            "clip": ('<clipPath id="c"><path d="M0 0h12v24H0z"/></clipPath><path clip-path="url(#c)" d="M4 4h16v16H4z"/>', 128),
            "mask": ('<mask id="m"><path d="M0 0h24v24H0z" fill="#fff"/><path d="M8 8h8v8H8z"/></mask>'
                     '<path mask="url(#m)" d="M4 4h16v16H4z"/>', 192),
            "outside the canvas": ('<path d="M12 0h24v24H12z"/>', 288),
        }
        for name, (shapes, expected) in cases.items():
            with self.subTest(name):
                self.assertAlmostEqual(self.ink(SVG.format(shapes))[0] * 576, expected, delta=0.5)

    def test_drawings_that_skia_combines_wrongly_come_out_whole(self):
        # An envelope from Tabler Icons (MIT): in its own position the result loses part of the line.
        envelope = ('<g fill="none" stroke="#000" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                    '<path d="M12 19h-7a2 2 0 0 1 -2 -2v-10a2 2 0 0 1 2 -2h14a2 2 0 0 1 2 2v8"/><path d="M16 19h6"/><path d="M3 7l9 6l9 -6"/></g>')
        plain = self.ink(SVG.format(envelope))[0]
        turned = self.ink(SVG.format('<g transform="rotate(90 12 12)">' + envelope + "</g>"))[0]
        self.assertAlmostEqual(plain, turned, places=3)
        self.assertGreater(plain, 0.15)

    def test_white_on_a_colour_becomes_a_hole(self):
        badge = '<path d="M2 2h20v20H2z" fill="{}"/><path d="M8 8h8v8H8z" fill="{}"/>'
        self.assertAlmostEqual(self.ink(SVG.format(badge.format("#0a5", "#fff")))[0] * 576, 336, delta=0.5)
        self.assertAlmostEqual(self.ink(SVG.format(badge.format("#fff", "#fff")))[0] * 576, 400, delta=0.5)
        self.assertAlmostEqual(self.ink(SVG.format(badge.format("#fff", "#0a5")))[0] * 576, 64, delta=0.5)

    def test_what_one_colour_cannot_show_is_reported(self):
        _, props = self.files({
            "flag.svg": SVG.format('<path d="M0 0h24v12H0z" fill="#c00"/><path d="M0 12h24v12H0z" fill="#00c"/>'),
            "soft.svg": SVG.format('<path d="M0 0h24v24H0z" opacity="0.2"/><path d="M6 6h4v4H6z"/>'), "plain.svg": SQUARE})
        self.assertEqual(props["warnings"], ["Faint shapes were left out: soft", "Several colours became one: flag"])

    def test_codes_stay_when_icons_come_and_go(self):
        first, _ = self.files({"home.svg": SQUARE, "star.svg": SQUARE})
        second, _ = self.files({"alarm.svg": SQUARE, "star.svg": SQUARE}, codes=json.loads(first["icons.json"]))
        listing = json.loads(second["icons.json"])
        self.assertEqual(listing["icons"], {"alarm": "e002", "star": "e001"})
        self.assertEqual(listing["retired"], {"home": "e000"})
        third, _ = self.files({"home.svg": SQUARE, "new.svg": SQUARE}, codes=listing)
        self.assertEqual(json.loads(third["icons.json"])["icons"], {"home": "e000", "new": "e003"})
        for codes, message in (([1], "icons.json"), ({"icons": {"a": "e000", "b": "e000"}}, "same code"),
                               ({"icons": {"a": "41"}}, "between")):
            with self.subTest(codes=codes):
                self.assertIn(message, self.error({"home.svg": SQUARE}, codes=codes))

    def test_typing_a_name_gives_the_icon(self):
        icons = {"arrow.svg": SQUARE, "arrow-left.svg": SQUARE, "\u062e\u0627\u0646\u0647.svg": SQUARE}
        files, _ = self.files(icons)
        with TTFont(io.BytesIO(files["icons.ttf"])) as font:
            rules = {}
            for lookup in font["GSUB"].table.LookupList.Lookup:
                for table in lookup.SubTable:
                    for first, ligatures in getattr(table, "ExtSubTable", table).ligatures.items():
                        rules.update({(first, *lig.Component): lig.LigGlyph for lig in ligatures})
            self.assertEqual(rules, {tuple("arrow"): "uniE000", (*"arrow", "hyphen", *"left"): "uniE001"})
        files, _ = self.files(icons, {"ligatures": False})
        with TTFont(io.BytesIO(files["icons.ttf"])) as font:
            self.assertNotIn("GSUB", font)
            self.assertNotIn(ord("a"), font.getBestCmap())

    def test_same_filename_in_a_new_folder_does_not_renumber_icons(self):
        files, _ = self.files({"solid/home.svg": SQUARE})
        first = json.loads(files["icons.json"])
        both, _ = self.files({"solid/home.svg": SQUARE, "outline/home.svg": SQUARE}, codes=first)
        current = json.loads(both["icons.json"])
        self.assertEqual(current["icons"], {"home": "e000", "outline-home": "e001"})
        last, _ = self.files({"outline/home.svg": SQUARE}, codes=current)
        self.assertEqual(json.loads(last["icons.json"])["icons"], {"outline-home": "e001"})

    def test_new_root_icon_cannot_take_a_previous_code(self):
        files, _ = self.files({"solid/home.svg": SQUARE})
        codes = json.loads(files["icons.json"])
        self.assertIn("Rename one", self.error({"solid/home.svg": SQUARE, "home.svg": SQUARE}, codes=codes))
        codes["paths"] = {"solid/home.svg": "missing"}
        self.assertIn("icons.json", self.error({"home.svg": SQUARE}, codes=codes))

    def test_icons_with_one_name_are_told_apart_by_folder(self):
        files, _ = self.files({"set/solid/home.svg": SQUARE, "set/outline/home.svg": SQUARE, "set/solid/star.svg": SQUARE})
        self.assertEqual(list(json.loads(files["icons.json"])["icons"]), ["outline-home", "solid-home", "star"])
        self.assertIn("Rename one", self.error({"Home.svg": SQUARE, "home!.svg": SQUARE}))

    def test_unusable_icons_are_named(self):
        message = self.error({"good.svg": SQUARE, "empty.svg": SVG.format(""), "broken.svg": "<svg"})
        self.assertIn("2 of 3", message)
        self.assertIn("empty shows nothing", message)
        self.assertIn("broken cannot be read", message)
        self.assertIn("no SVG files", self.error({"photo.png": "x"}))
        self.assertIn("prefix", self.error({"home.svg": SQUARE}, settings={"prefix": "1"}))

    def test_two_runs_give_the_same_bytes(self):
        icons = {"home.svg": SQUARE, "star.svg": SVG.format('<circle cx="12" cy="12" r="9"/>')}
        first = self.files(icons)[0]
        time.sleep(1.1)             # fonts hold the second they were made in
        self.assertEqual(first, self.files(icons)[0])


    def test_keeps_the_fonts_own_modified_date(self):
        # Saving stamped the current time into the font, so each run gave a different file.
        with TTFont(FONT) as font:
            modified = font["head"].modified
        for cap in ("font.convert.desktop@1", "font.convert.outlines@1", "font.convert.web@1",
                    "font.edit.rename@1", "font.instance.static@1", "font.subset.characters@1"):
            with self.subTest(cap=cap):
                out = self.invoke(cap)["result"]["outputs"]["font"]["path"]
                with TTFont(out) as font:
                    self.assertEqual(font["head"].modified, modified)

    def merge(self, font=FONT, added=JAPANESE, **settings):
        return self.call({"method": "invoke", "params": {
            "capability": "font.merge.combine@1", "settings": settings, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {"font": {"path": font}, "added": {"path": added}}}})[0]

    def merged(self, *fonts, **settings):
        response = self.merge(*fonts, **settings)
        self.assertIn("result", response, response.get("error"))
        return response["result"]["outputs"]["font"]

    def changed(self, name, change, source=FONT):
        path = os.path.join(self.tmp, name)
        with TTFont(source) as font:
            change(font)
            font.save(path)
        return path

    @staticmethod
    def features(font, tag, script):
        """The features text in this script uses, with the rules each one leads to."""
        table = font[tag].table
        system = next(r.Script.DefaultLangSys for r in table.ScriptList.ScriptRecord if r.ScriptTag == script)
        records = [table.FeatureList.FeatureRecord[i] for i in system.FeatureIndex]
        return {r.FeatureTag: [table.LookupList.Lookup[i] for i in r.Feature.LookupListIndex] for r in records}

    def test_merge_adds_what_the_first_font_lacks(self):
        result = self.merged(name="Studio Mix")
        self.assertEqual((result["format"], result["props"]["characters_added"]), ("ttf", 7))
        with TTFont(FONT) as first, TTFont(result["path"]) as font:
            cmap, before = font.getBestCmap(), first.getBestCmap()
            self.assertEqual(set(cmap), set(before) | {*map(ord, "\u4e00\u4e8c\u4e09\u53e3\u65e5\u5c71\u30fc")})
            for code, name in before.items():       # the first font's own letters, "A" included, do not change
                self.assertEqual(font["glyf"][cmap[code]].getCoordinates(font["glyf"])[0],
                                 first["glyf"][name].getCoordinates(first["glyf"])[0])
                self.assertEqual(font["hmtx"][cmap[code]], first["hmtx"][name])
            sun = font["glyf"][cmap[0x65E5]]        # drawn on 2048 units, shown on 1000
            self.assertEqual((sun.xMin, sun.yMin, sun.xMax, sun.yMax), (146, -49, 853, 732))
            self.assertEqual(font["hmtx"][cmap[0x65E5]][0], 1000)
            self.assertEqual((font["name"].getDebugName(1), font["name"].getDebugName(6)),
                             ("Studio Mix", "StudioMix-Regular"))

    def test_merge_gives_the_same_file_every_time(self):
        files = []
        for _ in range(2):
            with open(self.merged()["path"], "rb") as f:
                files.append(f.read())
        self.assertEqual(files[0], files[1])
        with TTFont(FONT) as first, TTFont(self.merged()["path"]) as font:
            self.assertEqual(font["head"].modified, first["head"].modified)

    def test_merge_works_with_postscript_outlines_first(self):
        result = self.merged(JAPANESE, FONT)
        self.assertEqual(result["format"], "otf")
        with TTFont(result["path"]) as font:
            cmap = font.getBestCmap()
            pen = BoundsPen(font.getGlyphSet())
            font.getGlyphSet()[cmap[ord("A")]].draw(pen)
            self.assertEqual(pen.bounds, (300, 0, 1748, 1400))      # its own A, not the one of the added font
            self.assertIn(ord("b"), cmap)
            self.assertEqual(font["VORG"][cmap[0x65E5]], 1802)

    def test_merge_can_replace_and_resize(self):
        for replace in ("A", "U+0041", "U+0040-0041"):
            with self.subTest(replace=replace):
                result = self.merged(replace=replace, scale=50)
                self.assertEqual(result["props"]["characters_replaced"], 1)
                with TTFont(result["path"]) as font:
                    self.assertEqual(font["hmtx"][font.getBestCmap()[ord("A")]][0], 500)
                    self.assertEqual(font["head"].unitsPerEm, 1000)

    def test_merge_keeps_kerning_when_the_other_font_knows_more_scripts(self):
        def kern(font):
            FontBuilder(font=font).addOpenTypeFeatures(
                "languagesystem DFLT dflt; feature kern { pos A T -80; } kern;")

        def latin_rules(font):
            FontBuilder(font=font).addOpenTypeFeatures(
                "languagesystem latn dflt; languagesystem latn TRK; feature kern { pos one two -40; } kern;",
                tables=["GPOS"])

        added = self.changed("added.otf", latin_rules, JAPANESE)
        with TTFont(self.merged(self.changed("kern.ttf", kern), added)["path"]) as font:
            cmap = font.getBestCmap()
            for script in ("DFLT", "latn"):
                pairs = {glyph for lookup in self.features(font, "GPOS", script)["kern"]
                         for table in lookup.SubTable for glyph in table.Coverage.glyphs}
                self.assertIn(cmap[ord("A")], pairs, script)
            self.assertIn(cmap[0x4E00], pairs)
            self.assertIn("vert", self.features(font, "GSUB", "kana"))

    def test_merge_keeps_kerning_of_old_fonts(self):
        def old_kerning(font):
            table = KernTable_format_0(apple=False)
            table.coverage, table.version, table.tupleIndex, table.kernTable = 1, 0, None, {("A", "T"): -80}
            font["kern"] = newTable("kern")
            font["kern"].version, font["kern"].kernTables = 0, [table]

        with TTFont(self.merged(self.changed("old.ttf", old_kerning))["path"]) as font:
            self.assertNotIn("kern", font)
            pair = self.features(font, "GPOS", "DFLT")["kern"][0].SubTable[0]
            self.assertEqual(pair.Coverage.glyphs, [font.getBestCmap()[ord("A")]])
            self.assertEqual(pair.PairSet[0].PairValueRecord[0].Value1.XAdvance, -80)

    def test_merge_gives_every_glyph_a_height_for_vertical_text(self):
        with TTFont(self.merged()["path"]) as font:
            self.assertEqual(set(font["vmtx"].metrics), set(font.getGlyphOrder()))
            self.assertEqual(font["vmtx"][font.getBestCmap()[ord("A")]][0], 1000)

    def test_merge_matches_the_weight_of_a_variable_font(self):
        def variable(font):
            builder = FontBuilder(font=font)
            builder.setupNameTable({"familyName": "Demo", "styleName": "Regular"})
            builder.setupFvar([("wght", 300, 400, 800, "Weight")], [{"location": {"wght": 700}, "stylename": "Bold"}])
            builder.setupGvar({name: [TupleVariation({"wght": (0, 1, 1)}, [(100, 0)] * (
                len(font["glyf"][name].getCoordinates(font["glyf"])[0]) + 4))] for name in font.getGlyphOrder()})

        def only_a(font):
            font["cmap"].tables = [t for t in font["cmap"].tables if t.isUnicode()]
            for table in font["cmap"].tables:
                table.cmap = {ord("A"): "A"}

        demo = self.changed("demo.ttf", variable)
        bold = self.changed("bold.ttf", lambda font: (only_a(font), setattr(font["OS/2"], "usWeightClass", 800)))
        with TTFont(FONT) as plain, TTFont(self.merged(bold, demo)["path"]) as font:
            self.assertNotIn("fvar", font)
            name = font.getBestCmap()[ord("B")]
            self.assertEqual(font["glyf"][name].xMin, plain["glyf"]["B"].xMin + 100)    # drawn at its boldest
        result = self.merged(demo, weight=700)
        self.assertEqual(result["props"]["style"], "Bold")
        self.assertIn("differ in weight", result["props"]["warnings"][0])
        self.assertIn("goes from 300 to 800", self.merge(demo, weight=900)["error"]["message"])
        self.assertIn("needs a variable font", self.merge(weight=700)["error"]["message"])

    def test_merge_line_height(self):
        with TTFont(FONT) as first:
            own = first["hhea"].ascent
        for choice, ascent in (("first", own), ("tallest", max(own, 1160))):
            with self.subTest(choice=choice), TTFont(self.merged(line_height=choice)["path"]) as font:
                self.assertEqual(font["hhea"].ascent, ascent)

    def test_merge_keeps_the_rights_of_both_fonts(self):
        def rights(font):
            font["name"].setName("Copyright A, with Reserved Font Name 'Demo'", 0, 3, 1, 0x409)
            font["name"].setName("Licence A", 13, 3, 1, 0x409)

        path = self.changed("rights.ttf", rights)
        result = self.merged(path, name="Demo Mix")
        self.assertIn("reserves the name 'Demo'", result["props"]["warnings"][0])
        self.assertNotIn("warnings", self.merged(path, name="Studio Mix")["props"])
        with TTFont(result["path"]) as font:
            self.assertEqual(font["name"].getDebugName(13), "Licence A\nCC0 1.0 Universal")

    def test_merge_refuses_what_it_cannot_do_well(self):
        def colour(font):
            font["SVG "] = newTable("SVG ")
            font["SVG "].docList = []

        collection = os.path.join(self.tmp, "both.ttc")
        with TTFont(FONT) as font:
            fonts = TTCollection()
            fonts.fonts = [font, font]
            fonts.save(collection)
        for font, settings, message in ((FONT, {}, "nothing to add"), (collection, {}, "collection of several fonts"),
                                        (self.changed("colour.ttf", colour), {}, "lose their colours"),
                                        (JAPANESE, {"replace": "xy"}, "does not have these characters"),
                                        (JAPANESE, {"replace": "U+0400-04FF"}, "none of the characters")):
            with self.subTest(message=message):
                self.assertIn(message, self.merge(FONT, font, **settings)["error"]["message"])


if __name__ == "__main__":
    unittest.main()
