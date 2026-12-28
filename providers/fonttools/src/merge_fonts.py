"""Merge two fonts: the first keeps all its characters, the second adds the ones the first does not have.

fontTools joins the tables. It needs two fonts of the same kind and size, so they are made alike first."""
import copy
import os
import re
import unicodedata

from fontTools import subset
from fontTools.merge import Merger, Options
from fontTools.misc.roundTools import otRound
from fontTools.otlLib import builder as layout
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.scaleUpem import scale_upem
from fontTools.ttLib.tables import otTables
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from fontTools.varLib import instancer

COLOR_TABLES = ("COLR", "CBDT", "sbix", "SVG ")
MAX_GLYPHS = 65535
CODES = re.compile(r"(U\+)?[0-9A-F]{4,6}(-(U\+)?[0-9A-F]{4,6})?", re.I)
RESERVED = re.compile(r"Reserved Font Names?:?\s+([\"'\u201c\u2018]?)([^\"'\u201d\u2019.,;()\n]+)", re.I)
RIGHTS = (0, 7, 13)     # copyright, trademark and licence, which a merged font has to keep from both


def _name(font, *ids):
    return next(filter(None, map(font["name"].getDebugName, ids)), None) if "name" in font else None


def _weight(font):
    return font["OS/2"].usWeightClass


def _open(path):
    with open(path, "rb") as f:
        if f.read(4) == b"ttcf":
            raise ValueError(f"{os.path.basename(path)} is a collection of several fonts. "
                             "Export the one you want as a TTF or OTF file")
    font = TTFont(path, recalcTimestamp=False)
    label = _name(font, 16, 1) or os.path.splitext(os.path.basename(path))[0]
    if not font.getBestCmap():
        raise ValueError(f"{label} has no Unicode characters; symbol fonts cannot be merged")
    if any(tag in font for tag in COLOR_TABLES):
        raise ValueError(f"{label} has colour letters or emoji, which would lose their colours. "
                         "Use fonts with one colour")
    if not any(tag in font for tag in ("glyf", "CFF ", "CFF2")):
        raise ValueError(f"{label} holds only pictures of its letters, not outlines")
    missing = [tag.strip() for tag in ("head", "hhea", "hmtx", "OS/2", "name", "post") if tag not in font]
    if missing:
        raise ValueError(f"{label} is incomplete: it has no {', '.join(missing)} table")
    return font, label


def _pin(font, weight):
    """Fix a variable font at one weight, as near as it goes, with its other axes at their defaults."""
    axes = {axis.axisTag: axis for axis in font["fvar"].axes}
    place = {tag: axis.defaultValue for tag, axis in axes.items()}
    if weight and "wght" in axes:
        place["wght"] = min(max(weight, axes["wght"].minValue), axes["wght"].maxValue)
    font = instancer.instantiateVariableFont(font, place, static=True, downgradeCFF2="CFF2" in font)
    if "wght" in axes:
        font["OS/2"].usWeightClass = otRound(place["wght"])
    return font


def _characters_to_replace(text, label, first, added):
    parts = [part for part in re.split(r"[\s,]+", text.strip()) if part]
    if parts and all(CODES.fullmatch(part) for part in parts):
        codes = set(subset.parse_unicodes(",".join(parts)))
    else:
        codes = {ord(c) for c in text if not c.isspace()}
        lacking = "".join(sorted(chr(code) for code in codes - added.keys()))
        if lacking:
            raise ValueError(f"{label} does not have these characters to replace: {lacking!r}")
    if codes and not codes & added.keys():
        raise ValueError(f"{label} has none of the characters to replace")
    return codes & added.keys() & first.keys()


def _keep_characters(font, codes):
    """Leave only these characters, in the kinds of table the merger reads."""
    cmap = {code: name for code, name in font.getBestCmap().items() if code in codes}
    variants = {}
    for table in font["cmap"].tables:
        if table.format == 14:
            for selector, entries in table.uvsDict.items():
                variants[selector] = [entry for entry in entries if entry[0] in codes]
    tables = []
    for fmt, encoding, chars in ((4, 1, {c: n for c, n in cmap.items() if c <= 0xFFFF}), (12, 10, cmap)):
        table = CmapSubtable.newSubtable(fmt)
        table.platformID, table.platEncID, table.language, table.cmap = 3, encoding, 0, chars
        tables.append(table)
    if any(variants.values()):
        table = CmapSubtable.newSubtable(14)
        table.platformID, table.platEncID, table.language, table.cmap = 0, 5, 0, {}
        table.uvsDict = {selector: entries for selector, entries in variants.items() if entries}
        tables.insert(0, table)
    font["cmap"] = newTable("cmap")
    font["cmap"].tableVersion, font["cmap"].tables = 0, tables


def _trim(font, codes):
    """Drop every glyph these characters do not lead to, and hinting, which only works in its own font."""
    options = subset.Options(layout_features=["*"], name_IDs=["*"], name_languages=["*"], glyph_names=True,
                             notdef_outline=True, hinting=False, legacy_cmap=True)
    trimmer = subset.Subsetter(options)
    trimmer.populate(unicodes=codes)
    trimmer.subset(font)


def _lang_systems(script):
    return [s for s in (script.DefaultLangSys, *(r.LangSys for r in script.LangSysRecord)) if s]


def _kerning_to_gpos(font):
    """Old fonts keep kerning in a table of its own, which programs skip once a font has kerning in GPOS."""
    if "kern" not in font:
        return
    has_kerning = "GPOS" in font and font["GPOS"].table.FeatureList and any(
        record.FeatureTag == "kern" for record in font["GPOS"].table.FeatureList.FeatureRecord)
    pairs = {}
    if not has_kerning:
        known = set(font.getGlyphOrder())
        for table in font["kern"].kernTables:
            if getattr(table, "kernTable", None) and getattr(table, "coverage", 1) & 0b111 == 1:  # plain, horizontal
                for pair, value in table.kernTable.items():
                    if value and known.issuperset(pair):
                        pairs[pair] = pairs.get(pair, 0) + value
    del font["kern"]
    if not pairs:
        return
    if "GPOS" not in font or not font["GPOS"].table.ScriptList or not font["GPOS"].table.LookupList:
        table = otTables.GPOS()
        table.Version = 0x00010000
        table.ScriptList, table.FeatureList = otTables.ScriptList(), otTables.FeatureList()
        table.LookupList = otTables.LookupList()
        table.FeatureList.FeatureRecord, table.LookupList.Lookup = [], []
        system = otTables.LangSys()
        system.LookupOrder, system.ReqFeatureIndex, system.FeatureIndex = None, 0xFFFF, []
        record = otTables.ScriptRecord()
        record.ScriptTag, record.Script = "DFLT", otTables.Script()
        record.Script.DefaultLangSys, record.Script.LangSysRecord = system, []
        table.ScriptList.ScriptRecord = [record]
        font["GPOS"] = newTable("GPOS")
        font["GPOS"].table = table
    table = font["GPOS"].table
    values = {pair: (layout.buildValue({"XAdvance": value}), None) for pair, value in pairs.items()}
    table.LookupList.Lookup.append(layout.buildLookup(
        layout.buildPairPosGlyphs(values, font.getReverseGlyphMap()), flags=8))     # 8: look past accents
    feature = otTables.FeatureRecord()
    feature.FeatureTag, feature.Feature = "kern", otTables.Feature()
    feature.Feature.FeatureParams, feature.Feature.LookupListIndex = None, [len(table.LookupList.Lookup) - 1]
    table.FeatureList.FeatureRecord.append(feature)
    for record in table.ScriptList.ScriptRecord:
        for system in _lang_systems(record.Script):
            system.FeatureIndex.append(len(table.FeatureList.FeatureRecord) - 1)


def _simplify_layout(font, keep_labels):
    """Put layout rules in the form the merger accepts."""
    for tag in ("GSUB", "GPOS"):
        if tag not in font:
            continue
        table = font[tag].table
        if not (table.ScriptList and table.FeatureList and table.LookupList):
            del font[tag]
            continue
        if getattr(table, "FeatureVariations", None):
            table.FeatureVariations, table.Version = None, 0x00010000
        features = table.FeatureList.FeatureRecord
        always_on = {}
        for record in table.ScriptList.ScriptRecord:
            for system in _lang_systems(record.Script):
                required, system.ReqFeatureIndex = system.ReqFeatureIndex, 0xFFFF
                if required == 0xFFFF:
                    continue
                if required not in always_on:   # the merger refuses required features; these are never off either
                    always_on[required] = len(features)
                    feature = otTables.FeatureRecord()
                    feature.FeatureTag = "ccmp" if tag == "GSUB" else "mark"
                    feature.Feature = copy.deepcopy(features[required].Feature)
                    features.append(feature)
                system.FeatureIndex.append(always_on[required])
        if not keep_labels:
            for record in features:
                record.Feature.FeatureParams = None     # these point at names in the font they came from


def _share_scripts(fonts):
    """Give both fonts rules for the same scripts and languages.

    Text uses the rules of its own script if the font has them, otherwise the default ones. A Latin font with only
    default rules would lose its kerning as soon as the other font brings rules for Latin."""
    for tag in ("GSUB", "GPOS"):
        lists = [font[tag].table.ScriptList for font in fonts if tag in font]
        if len(lists) < 2:
            continue
        languages = {}
        for scripts in lists:
            for record in scripts.ScriptRecord:
                languages.setdefault(record.ScriptTag, set()).update(
                    r.LangSysTag for r in record.Script.LangSysRecord)
        for scripts in lists:
            own = {record.ScriptTag: record.Script for record in scripts.ScriptRecord}
            fallback = next((own[t] for t in ("DFLT", "dflt", "latn") if t in own), None)
            for script_tag, wanted in languages.items():
                if script_tag not in own:
                    if fallback is None:
                        continue
                    record = otTables.ScriptRecord()
                    record.ScriptTag, record.Script = script_tag, otTables.Script()
                    record.Script.DefaultLangSys = copy.deepcopy(fallback.DefaultLangSys)
                    record.Script.LangSysRecord = []
                    scripts.ScriptRecord.append(record)
                    own[script_tag] = record.Script
                script = own[script_tag]
                for language in sorted(wanted - {r.LangSysTag for r in script.LangSysRecord}):
                    if script.DefaultLangSys:
                        record = otTables.LangSysRecord()
                        record.LangSysTag, record.LangSys = language, copy.deepcopy(script.DefaultLangSys)
                        script.LangSysRecord.append(record)
                script.LangSysRecord.sort(key=lambda r: r.LangSysTag)
            scripts.ScriptRecord.sort(key=lambda r: r.ScriptTag)


def _share_accents(fonts):
    """Without a list of its accents a font leaves that to the program, which stops looking once the other has one."""
    def classes(font):
        found = getattr(font["GDEF"].table, "GlyphClassDef", None) if "GDEF" in font else None
        return found.classDefs if found else None

    if not any(map(classes, fonts)):
        return
    for font in fonts:
        if classes(font):
            continue
        if "GDEF" not in font:
            font["GDEF"] = newTable("GDEF")
            font["GDEF"].table = table = otTables.GDEF()
            table.Version = 0x00010000
            table.AttachList = table.LigCaretList = table.MarkAttachClassDef = None
        found = font["GDEF"].table.GlyphClassDef = otTables.GlyphClassDef()
        found.classDefs = {name: 3 if unicodedata.category(chr(code)) == "Mn" else 1
                           for code, name in font.getBestCmap().items()}


def _tops(font):
    """The highest point of every glyph, 0 for an empty one."""
    if "glyf" in font:
        return {name: getattr(font["glyf"][name], "yMax", 0) for name in font.getGlyphOrder()}
    glyphs, tops = font.getGlyphSet(), {}
    for name in font.getGlyphOrder():
        pen = BoundsPen(glyphs)
        glyphs[name].draw(pen)
        tops[name] = otRound(pen.bounds[3]) if pen.bounds else 0
    return tops


def _origins(font):
    """The height each glyph hangs from in vertical text."""
    if "VORG" in font:
        return {name: font["VORG"][name] for name in font.getGlyphOrder()}
    return {name: font["vmtx"][name][1] + top for name, top in _tops(font).items()}


def _match_kind(font, target, em, redraw):
    """Give a font the outlines the merged one will have, with every glyph hanging where it did in vertical text."""
    origins = list(_origins(font).values()) if "vmtx" in font else None
    if target == "otf" or "glyf" not in font:
        font = redraw(font, target, em / 1000)
    if origins:
        metrics = font["vmtx"].metrics
        for (name, top), origin in zip(_tops(font).items(), origins):   # redrawing may rename glyphs, not move them
            metrics[name] = metrics[name][0], origin - top
    return font


def _share_vertical(fonts):
    """Vertical text needs a height for every glyph, so a font without them gets one em each."""
    vertical = next((font for font in fonts if "vmtx" in font and "vhea" in font), None)
    for font in fonts:
        if vertical is None or font is vertical:
            continue
        if "vmtx" in font and "vhea" in font:
            continue
        em, ascent = font["head"].unitsPerEm, vertical["OS/2"].sTypoAscender
        font["vhea"], font["vmtx"] = copy.deepcopy(vertical["vhea"]), newTable("vmtx")
        font["vmtx"].metrics = {name: (em, ascent - top) for name, top in _tops(font).items()}


def _add_vertical_origins(font):
    """Fonts with PostScript outlines also say where each glyph hangs from in vertical text."""
    origins = _origins(font)
    counts = {}
    for y in origins.values():
        counts[y] = counts.get(y, 0) + 1
    table = font["VORG"] = newTable("VORG")
    table.majorVersion, table.minorVersion = 1, 0
    table.defaultVertOriginY = max(counts, key=counts.get)
    table.VOriginRecords = {name: y for name, y in origins.items() if y != table.defaultVertOriginY}
    table.numVertOriginYMetrics = len(table.VOriginRecords)


def _sort_features(font):
    """Features are listed by name in a font; the merger puts the ones of the second font at the end."""
    for tag in ("GSUB", "GPOS"):
        if tag not in font:
            continue
        table = font[tag].table
        records = table.FeatureList.FeatureRecord
        order = sorted(range(len(records)), key=lambda i: records[i].FeatureTag)
        table.FeatureList.FeatureRecord = [records[i] for i in order]
        place = {old: new for new, old in enumerate(order)}
        for record in table.ScriptList.ScriptRecord:
            for system in _lang_systems(record.Script):
                system.FeatureIndex = sorted(place[i] for i in system.FeatureIndex)


def _set_line_height(merged, first):
    for tag, fields in (("hhea", ("ascent", "descent", "lineGap")),
                        ("OS/2", ("sTypoAscender", "sTypoDescender", "sTypoLineGap", "usWinAscent", "usWinDescent"))):
        for field in fields:
            setattr(merged[tag], field, getattr(first[tag], field))


def _join_rights(merged, added):
    table = merged["name"]
    for name_id in RIGHTS:
        texts = [t.strip() for t in (_name(merged, name_id), _name(added, name_id)) if t and t.strip()]
        if texts:
            table.removeNames(nameID=name_id)
            table.setName("\n".join(dict.fromkeys(texts)), name_id, 3, 1, 0x409)


def _warnings(family, fonts):
    notes = []
    for font, label in fonts:
        rights = "\n".join(filter(None, (_name(font, i) for i in RIGHTS)))
        for name in dict.fromkeys(m[2].strip() for m in RESERVED.finditer(rights)):
            if name and re.search(rf"\b{re.escape(name)}\b", family, re.I):
                notes.append(f"The licence of {label} reserves the name {name!r}. "
                             "Set another name before you share the merged font")
        if font["OS/2"].fsType & 0xF == 2:
            notes.append(f"{label} is marked as not to be embedded or changed without permission of its maker")
    weights = [_weight(font) for font, _ in fonts]
    if abs(weights[0] - weights[1]) >= 150:
        notes.append(f"The fonts differ in weight: {fonts[0][1]} is {weights[0]}, {fonts[1][1]} is {weights[1]}")
    return notes


def merge(first_path, added_path, s, out_dir, redraw, set_names, instance_style):
    """redraw, set_names and instance_style are the adapter's own: the same job in its other utilities."""
    first, first_label = _open(first_path)
    added, added_label = _open(added_path)
    weight, scale = int(s.get("weight", 0)), float(s.get("scale", 100)) / 100
    style = _name(first, 17, 2) or "Regular"
    if weight and "fvar" not in first and "fvar" not in added:
        raise ValueError("weight needs a variable font, and both of these have one fixed weight")
    if "fvar" in first:
        axis = next((a for a in first["fvar"].axes if a.axisTag == "wght"), None)
        if weight and axis and not axis.minValue <= weight <= axis.maxValue:
            raise ValueError(f"the weight of {first_label} goes from {axis.minValue:g} to {axis.maxValue:g}, got {weight}")
        if weight and axis:
            place = {a.axisTag: a.defaultValue for a in first["fvar"].axes}
            place["wght"] = weight
            style = instance_style(first, place) or style
        first = _pin(first, weight)
    if "fvar" in added:
        added = _pin(added, weight or _weight(first))

    own, other = first.getBestCmap(), added.getBestCmap()
    replaced = _characters_to_replace(str(s.get("replace", "")), added_label, own, other)
    new = {code for code in other if code not in own and code >= 0x20}
    if not new | replaced:
        raise ValueError(f"{added_label} has no characters that {first_label} lacks, so there is nothing to add")

    for font in (first, added):
        _kerning_to_gpos(font)
    _trim(added, new | replaced)
    if len(first.getGlyphOrder()) + len(added.getGlyphOrder()) > MAX_GLYPHS:
        raise ValueError(f"together the fonts have more than {MAX_GLYPHS} glyphs, the most one font can hold. "
                         "Keep only the characters you need of one of them first, with font.subset.characters")
    _keep_characters(first, own.keys() - replaced)
    _keep_characters(added, new | replaced)

    em = first["head"].unitsPerEm
    size = otRound(em * scale)
    if added["head"].unitsPerEm != size:
        scale_upem(added, size)
    added["head"].unitsPerEm = em       # scaling to another em and calling it this one changes the size of the letters
    target = "ttf" if "glyf" in first else "otf"
    if target == "otf" and hasattr(first["CFF "].cff[0], "FDSelect"):   # the merger refuses fonts built this way
        first = _match_kind(first, target, em, redraw)
    added = _match_kind(added, target, em, redraw)

    fonts = [first, added]
    for font in fonts:
        _simplify_layout(font, keep_labels=font is first)
    _share_scripts(fonts)
    _share_accents(fonts)
    _share_vertical(fonts)
    for tag in ("MATH", "JSTF"):
        if tag in added:
            del added[tag]
    # BASE and VORG cannot be joined as they are; the rest describes one font's own glyph numbers or signature.
    merged = Merger(Options(drop_tables=["BASE", "VORG", "DSIG", "hdmx", "VDMX", "LTSH"])).merge(fonts)
    _sort_features(merged)

    merged.recalcTimestamp = False      # the same two fonts always give the same file
    for field in ("created", "modified", "fontRevision"):
        setattr(merged["head"], field, getattr(first["head"], field))
    for field in ("sxHeight", "sCapHeight"):
        if hasattr(first["OS/2"], field):
            setattr(merged["OS/2"], field, getattr(first["OS/2"], field))
    if s.get("line_height", "tallest") == "first":
        _set_line_height(merged, first)
    if target == "otf":
        merged["post"].formatType = 3.0
        if "vmtx" in merged:
            _add_vertical_origins(merged)
    family = str(s.get("name", "")).strip()
    if not family:
        family = f"{first_label} {added_label}" if first_label != added_label else f"{first_label} Merged"
    _join_rights(merged, added)
    set_names(merged, family, style)

    out = os.path.join(out_dir, f"merged.{target}")
    merged.save(out)
    props = {"family": family, "style": style, "format": target, "glyphs": len(merged.getGlyphOrder()),
             "characters": len(merged.getBestCmap()), "characters_added": len(new), "characters_replaced": len(replaced),
             "bytes": os.path.getsize(out)}
    warnings = _warnings(family, [(first, first_label), (added, added_label)])
    if warnings:
        props["warnings"] = warnings
    return {"font": {"path": out, "format": target, "props": props}}
