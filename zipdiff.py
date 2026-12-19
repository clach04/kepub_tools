#!/usr/bin/env python3
"""zipdiff.py - inspect one zip/EPUB archive, or diff two of them.

Usage:
    zipdiff.py ARCHIVE               inspect a single archive
    zipdiff.py BASE.epub OTHER.epub  diff OTHER against BASE (BASE = baseline)

Only zip headers are read (central directory); entries are never decompressed.
CRC-32, sizes, compression type and date_time come straight from the header.

Design notes / future options (documented here, not implemented):
  * --simple: a reduced-output flag to trim the metadata table to the core
    columns (name, type, sizes, CRC). Not implemented yet.
  * Future threshold units: --threshold accepts a bare number (= percent) or a
    number with a unit suffix. Only percent is implemented today; a future
    bytes mode ('2048B', '2KB') would apply the byte delta to the same metric
    rule as percent (uncompressed only when compression types differ, either
    metric when they match).
  * Future all-headers diff flag: today 'differing' counts uncompressed size,
    compressed size, CRC-32, compression type and date_time (unless
    --ignore-dates). A future --all-headers flag would add flag_bits,
    create_system, create_version, extract_version, extra and comment.
  * Sanity checks (EPUB mimetype rules) are OFF by default; enabled per archive
    by an .epub filename or --sanity, disabled by --no-sanity. The skip is
    controlled by the SANITY_CHECKS_DEFAULT constant below.
"""

import argparse
import json
import os
import sys
import zipfile

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------

# Sanity checks default OFF. Set True to turn them on by default for every
# archive (equivalent to always passing --sanity); an .epub filename still
# enables them per archive, and --no-sanity always wins.
SANITY_CHECKS_DEFAULT = False

# Number of moved entry-order positions shown in the text report (the full
# list is always in --json).
ORDER_DIFF_TEXT_LIMIT = 5

# Compression type names.
COMPRESS_NAMES = {0: "stored", 8: "deflate", 12: "bzip2", 14: "lzma"}

# Header fields that always count towards 'differing'.
DIFF_FIELDS_CORE = ("file_size", "compress_size", "CRC", "compress_type")
# Header fields reported in the field-difference count table.
COUNTED_FIELDS = (
    "file_size",
    "compress_size",
    "CRC",
    "compress_type",
    "date_time",
    "flag_bits",
    "create_system",
    "create_version",
    "extract_version",
    "extra",
    "comment",
)


# ---------------------------------------------------------------------------
# Reading archives
# ---------------------------------------------------------------------------

def compress_name(compress_type):
    return COMPRESS_NAMES.get(compress_type, "type%d" % compress_type)


def entry_record(info):
    """Extract the header metadata of one zip entry into a plain dict."""
    extra = info.extra
    try:
        extra_repr = extra.decode("utf-8", "replace")
    except Exception:
        extra_repr = repr(extra)
    return {
        "name": info.filename,
        "compress_type": info.compress_type,
        "compress_type_name": compress_name(info.compress_type),
        "uncompressed_size": info.file_size,
        "compressed_size": info.compress_size,
        "crc": info.CRC,
        "date_time": list(info.date_time),
        "flag_bits": info.flag_bits,
        "create_system": info.create_system,
        "create_version": info.create_version,
        "extract_version": info.extract_version,
        "extra_len": len(extra),
        "extra_hex": extra.hex(),
        "extra_text": extra_repr,
        "comment": info.comment.decode("utf-8", "replace") if info.comment else "",
    }


def read_archive(path):
    """Read a zip archive's headers. Returns (meta, entries_by_name, order)."""
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
    entries = {}
    order = []
    for info in infos:
        rec = entry_record(info)
        entries[rec["name"]] = rec
        order.append(rec["name"])
    meta = {
        "path": path,
        "entry_count": len(infos),
        "total_uncompressed": sum(i.file_size for i in infos),
        "total_compressed": sum(i.compress_size for i in infos),
        "compress_type_counts": {},
    }
    for i in infos:
        key = compress_name(i.compress_type)
        meta["compress_type_counts"][key] = meta["compress_type_counts"].get(key, 0) + 1
    return meta, entries, order


# ---------------------------------------------------------------------------
# EPUB sanity checks
# ---------------------------------------------------------------------------

def sanity_checks_enabled(path, sanity_flag, no_sanity_flag):
    if no_sanity_flag:
        return False
    if sanity_flag or SANITY_CHECKS_DEFAULT:
        return True
    return path.lower().endswith(".epub")


def run_sanity_checks(path, order, entries):
    """EPUB mimetype rules: present, listed first, stored uncompressed."""
    first = order[0] if order else None
    rec = entries.get("mimetype")
    return {
        "archive": path,
        "checked": True,
        "present": rec is not None,
        "first": first == "mimetype",
        "first_entry": first,
        "stored": (rec is not None and rec["compress_type"] == 0),
        "passed": (rec is not None and first == "mimetype"
                   and rec["compress_type"] == 0),
    }


# ---------------------------------------------------------------------------
# Threshold parsing
# ---------------------------------------------------------------------------

def parse_threshold(text):
    """Parse a threshold spec. Bare number = percent; '5%' = percent.

    Future: unit suffixes like '2048B' / '2KB' would mean bytes. Not
    implemented yet - raise a clear error instead of silently misreading.
    """
    s = text.strip()
    if s.endswith("%"):
        num = s[:-1].strip()
        unit = "%"
    else:
        num = s
        unit = "%"
        # Detect an explicit byte-style suffix so the error is helpful.
        for suffix in ("B", "b", "KB", "kb", "KiB", "MB", "MiB"):
            if s.endswith(suffix) and s[:-len(suffix)].replace(".", "", 1).isdigit():
                raise ValueError(
                    "byte-unit thresholds are a future option and not implemented: %r"
                    % text
                )
    try:
        value = float(num)
    except ValueError:
        raise ValueError("invalid threshold %r (expected a number, optionally ending in %%)" % text)
    if value < 0:
        raise ValueError("threshold must not be negative: %r" % text)
    return {"value": value, "unit": unit, "raw": text}


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def pct_change(base, other):
    """Signed percent change from base to other; None when base is 0."""
    if base == 0:
        return None
    return (other - base) / float(base) * 100.0


def compare(base_path, other_path, threshold, ignore_dates=False):
    base_meta, base_entries, base_order = read_archive(base_path)
    other_meta, other_entries, other_order = read_archive(other_path)

    base_names = set(base_entries)
    other_names = set(other_entries)
    added = sorted(other_names - base_names)
    removed = sorted(base_names - other_names)
    common = sorted(base_names & other_names)

    thr_value = threshold["value"]

    # Field-difference counts over common entries.
    field_counts = {}
    for field in COUNTED_FIELDS:
        if field == "date_time" and ignore_dates:
            continue
        count = 0
        for name in common:
            a, b = base_entries[name], other_entries[name]
            if _field_value(a, field) != _field_value(b, field):
                count += 1
        field_counts[field] = count

    rows = []
    for name in common:
        a, b = base_entries[name], other_entries[name]
        type_differs = a["compress_type"] != b["compress_type"]
        size_diff = a["uncompressed_size"] != b["uncompressed_size"]
        csize_diff = a["compressed_size"] != b["compressed_size"]
        crc_diff = a["crc"] != b["crc"]
        date_diff = a["date_time"] != b["date_time"]

        pct_unc = pct_change(a["uncompressed_size"], b["uncompressed_size"])
        pct_cmp = pct_change(a["compressed_size"], b["compressed_size"])
        delta_unc = b["uncompressed_size"] - a["uncompressed_size"]
        delta_cmp = b["compressed_size"] - a["compressed_size"]

        # Differing = any core field differs, or date differs (unless ignored).
        differing = size_diff or csize_diff or crc_diff or type_differs
        if date_diff and not ignore_dates:
            differing = True

        # Type-only difference: compression type differs, content identical.
        type_only = type_differs and not size_diff and not crc_diff

        # Date-only difference: the only difference is date_time.
        date_only = (differing and date_diff and not ignore_dates
                     and not size_diff and not csize_diff and not crc_diff
                     and not type_differs)

        # Threshold rule (ADR 0001): if compression types differ, threshold on
        # uncompressed size only; if the same, either metric may trigger it.
        if type_differs:
            metric_pcts = [pct_unc]
            metric_deltas = [delta_unc]
        else:
            metric_pcts = [pct_unc, pct_cmp]
            metric_deltas = [delta_unc, delta_cmp]

        # A baseline size of 0 makes percent undefined: always flag when the
        # sizes differ, reported as n/a.
        zero_baseline_flag = (
            (a["uncompressed_size"] == 0 and b["uncompressed_size"] != 0)
            or (not type_differs and a["compressed_size"] == 0 and b["compressed_size"] != 0)
        )

        # Magnitude for sorting: max abs percent, or abs byte delta / 1 when a
        # percent is undefined (baseline 0).
        magnitudes = []
        for p, d in zip(metric_pcts, metric_deltas):
            if p is None:
                magnitudes.append(abs(d) if d != 0 else 0.0)
            else:
                magnitudes.append(abs(p))
        magnitude = max(magnitudes) if magnitudes else 0.0

        thresholded = False
        if differing:
            if zero_baseline_flag:
                thresholded = True
            else:
                for p in metric_pcts:
                    if p is not None and abs(p) >= thr_value:
                        thresholded = True
                        break

        rows.append({
            "name": name,
            "differing": differing,
            "type_only": type_only,
            "date_only": date_only,
            "thresholded": thresholded,
            "compress_type_differs": type_differs,
            "uncompressed_pct": pct_unc,
            "compressed_pct": pct_cmp,
            "uncompressed_delta": delta_unc,
            "compressed_delta": delta_cmp,
            "magnitude": magnitude,
            "zero_baseline": zero_baseline_flag,
            "base": a,
            "other": b,
        })

    order_diff = compute_order_diff(base_order, other_order)

    return {
        "baseline": base_meta,
        "other": other_meta,
        "threshold": threshold,
        "ignore_dates": ignore_dates,
        "added": added,
        "removed": removed,
        "common_count": len(common),
        "field_counts": field_counts,
        "rows": rows,
        "order_diff": order_diff,
        "base_entries": base_entries,
        "other_entries": other_entries,
        "base_order": base_order,
        "other_order": other_order,
    }


def _field_value(rec, field):
    if field == "file_size":
        return rec["uncompressed_size"]
    if field == "compress_size":
        return rec["compressed_size"]
    if field == "CRC":
        return rec["crc"]
    if field == "extra":
        return rec["extra_hex"]
    return rec.get(field)


def compute_order_diff(base_order, other_order):
    """Positions where the entry name at index i differs."""
    n = min(len(base_order), len(other_order))
    moved = []
    for i in range(n):
        if base_order[i] != other_order[i]:
            moved.append({"index": i, "base": base_order[i], "other": other_order[i]})
    return {
        "same_order": base_order == other_order,
        "moved_count": len(moved),
        "moved": moved,
    }


# ---------------------------------------------------------------------------
# Text rendering
# ---------------------------------------------------------------------------

def fmt_int(n):
    return "{:,}".format(n)


def fmt_pct(p):
    return "n/a" if p is None else "%+.2f%%" % p


def fmt_delta(d):
    return "%+d" % d


def fmt_date(dt):
    return "%04d-%02d-%02d %02d:%02d:%02d" % tuple(dt)


def entry_line(rec):
    return (
        "    type=%s  unc=%s  cmp=%s  crc=%08x  date=%s  flags=0x%04x  "
        "made_by_os=%d  ver=%d/%d  extra=%dB"
        % (
            rec["compress_type_name"],
            fmt_int(rec["uncompressed_size"]),
            fmt_int(rec["compressed_size"]),
            rec["crc"],
            fmt_date(rec["date_time"]),
            rec["flag_bits"],
            rec["create_system"],
            rec["create_version"],
            rec["extract_version"],
            rec["extra_len"],
        )
    )


def render_inspect(meta, entries, order, sanity):
    lines = []
    lines.append("Archive: %s" % meta["path"])
    lines.append("  entries: %d" % meta["entry_count"])
    lines.append("  total uncompressed: %s bytes" % fmt_int(meta["total_uncompressed"]))
    lines.append("  total compressed:   %s bytes" % fmt_int(meta["total_compressed"]))
    lines.append("  compression types:  %s" % ", ".join(
        "%s=%d" % (k, v) for k, v in sorted(meta["compress_type_counts"].items())))
    lines.append("")
    if sanity is not None and sanity["checked"]:
        lines.append("EPUB sanity checks (mimetype): %s"
                     % ("PASS" if sanity["passed"] else "FAIL"))
        lines.append("  present: %s" % ("yes" if sanity["present"] else "NO"))
        lines.append("  listed first: %s (first entry: %s)"
                     % ("yes" if sanity["first"] else "NO", sanity["first_entry"]))
        lines.append("  stored uncompressed: %s" % ("yes" if sanity["stored"] else "NO"))
    else:
        lines.append("EPUB sanity checks: skipped (not an .epub name, no --sanity)")
    lines.append("")
    lines.append("Entries (in archive order):")
    for name in order:
        rec = entries[name]
        lines.append("  %s" % name)
        lines.append(entry_line(rec))
    return "\n".join(lines)


def render_diff(result, sanity_list, show_all=False, sort_key="size"):
    rows = result["rows"]
    thr = result["threshold"]
    lines = []

    lines.append("Baseline (A): %s" % result["baseline"]["path"])
    lines.append("Compared (B): %s" % result["other"]["path"])
    lines.append("Threshold: %s%s (>=)" % (thr["value"], "%" if thr["unit"] == "%" else " " + thr["unit"]))
    if result["ignore_dates"]:
        lines.append("Dates: ignored")
    lines.append("")

    # Sanity checks.
    for s in sanity_list:
        if s["checked"]:
            lines.append("EPUB sanity checks (%s): %s"
                         % (s["archive"], "PASS" if s["passed"] else "FAIL"))
            lines.append("  present: %s | listed first: %s | stored: %s"
                         % ("yes" if s["present"] else "NO",
                            "yes" if s["first"] else "NO",
                            "yes" if s["stored"] else "NO"))
        else:
            lines.append("EPUB sanity checks (%s): skipped" % s["archive"])
    lines.append("")

    # Totals.
    bm, om = result["baseline"], result["other"]
    lines.append("Totals:")
    lines.append("  entries: A=%d  B=%d" % (bm["entry_count"], om["entry_count"]))
    lines.append("  uncompressed: A=%s  B=%s  delta=%s"
                 % (fmt_int(bm["total_uncompressed"]), fmt_int(om["total_uncompressed"]),
                    fmt_delta(om["total_uncompressed"] - bm["total_uncompressed"])))
    lines.append("  compressed:   A=%s  B=%s  delta=%s"
                 % (fmt_int(bm["total_compressed"]), fmt_int(om["total_compressed"]),
                    fmt_delta(om["total_compressed"] - bm["total_compressed"])))
    lines.append("")

    # Names.
    lines.append("Names:")
    lines.append("  common: %d" % result["common_count"])
    if result["added"]:
        lines.append("  added in B (%d):" % len(result["added"]))
        for n in result["added"]:
            lines.append("    + %s" % n)
    else:
        lines.append("  added in B: none")
    if result["removed"]:
        lines.append("  removed from A (%d):" % len(result["removed"]))
        for n in result["removed"]:
            lines.append("    - %s" % n)
    else:
        lines.append("  removed from A: none")
    lines.append("")

    # Field difference counts.
    lines.append("Header field differences (entries differing per field):")
    for field, count in result["field_counts"].items():
        lines.append("  %-16s %d" % (field, count))
    lines.append("")

    # Order diff.
    od = result["order_diff"]
    lines.append("Entry order: %s" % ("same" if od["same_order"] else "differs"))
    if not od["same_order"]:
        lines.append("  moved positions: %d" % od["moved_count"])
        for m in od["moved"][:ORDER_DIFF_TEXT_LIMIT]:
            lines.append("    [%d] A=%s  B=%s" % (m["index"], m["base"], m["other"]))
        if od["moved_count"] > ORDER_DIFF_TEXT_LIMIT:
            lines.append("    ... %d more (full list in --json)"
                         % (od["moved_count"] - ORDER_DIFF_TEXT_LIMIT))
    lines.append("")

    # Differing entries.
    differing = [r for r in rows if r["differing"]]
    date_only = [r for r in differing if r["date_only"]]
    real = [r for r in differing if not r["date_only"]]

    if sort_key == "name":
        real.sort(key=lambda r: r["name"])
    else:
        real.sort(key=lambda r: (-r["magnitude"], r["name"]))

    type_only = [r for r in rows if r["type_only"]]
    thresholded = [r for r in real if r["thresholded"]]

    lines.append("Thresholded entries (%d at >= %s%s):"
                 % (len(thresholded), thr["value"], "%" if thr["unit"] == "%" else ""))
    if not thresholded:
        lines.append("  (none)")
    for r in thresholded:
        a, b = r["base"], r["other"]
        lines.append("  %s" % r["name"])
        lines.append(
            "    uncompressed: %s -> %s (%s, %s)"
            % (fmt_int(a["uncompressed_size"]), fmt_int(b["uncompressed_size"]),
               fmt_delta(r["uncompressed_delta"]), fmt_pct(r["uncompressed_pct"])))
        lines.append(
            "    compressed:   %s -> %s (%s, %s)"
            % (fmt_int(a["compressed_size"]), fmt_int(b["compressed_size"]),
               fmt_delta(r["compressed_delta"]), fmt_pct(r["compressed_pct"])))
        flags = []
        if r["compress_type_differs"]:
            flags.append("compression type %s -> %s"
                         % (a["compress_type_name"], b["compress_type_name"]))
        if r["zero_baseline"]:
            flags.append("baseline size 0 (percent n/a, always flagged)")
        if flags:
            lines.append("    note: %s" % "; ".join(flags))
    lines.append("")

    # Differing entries below threshold.
    below = [r for r in real if not r["thresholded"]]
    if below:
        lines.append("Differing entries below threshold (%d):" % len(below))
        for r in below:
            a, b = r["base"], r["other"]
            extra = ""
            if r["compress_type_differs"]:
                extra = " [type %s -> %s]" % (a["compress_type_name"], b["compress_type_name"])
            lines.append(
                "  %s: unc %s (%s) cmp %s (%s)%s"
                % (r["name"], fmt_delta(r["uncompressed_delta"]),
                   fmt_pct(r["uncompressed_pct"]), fmt_delta(r["compressed_delta"]),
                   fmt_pct(r["compressed_pct"]), extra))
        lines.append("")

    # Compression-type differences (always listed separately).
    lines.append("Compression type differences (%d):" % len(type_only))
    if not type_only:
        lines.append("  (none)")
    for r in type_only:
        a, b = r["base"], r["other"]
        lines.append("  %s: %s -> %s (content identical, CRC %08x)"
                     % (r["name"], a["compress_type_name"], b["compress_type_name"], a["crc"]))
    lines.append("")

    # Date-only differences collapsed.
    if date_only:
        lines.append("Also %d entries differ only by date (not listed individually)."
                     % len(date_only))
        lines.append("")

    # Full table with --all.
    if show_all:
        names = result["base_order"]
        lines.append("Full metadata table (archive A order):")
        for name in names:
            lines.append("  %s" % name)
            if name in result["base_entries"]:
                lines.append("  A:" + entry_line(result["base_entries"][name]))
            if name in result["other_entries"]:
                lines.append("  B:" + entry_line(result["other_entries"][name]))
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# JSON rendering
# ---------------------------------------------------------------------------

def result_to_json(result, sanity_list):
    return {
        "baseline": result["baseline"],
        "other": result["other"],
        "threshold": result["threshold"],
        "ignore_dates": result["ignore_dates"],
        "added": result["added"],
        "removed": result["removed"],
        "common_count": result["common_count"],
        "field_counts": result["field_counts"],
        "order_diff": result["order_diff"],
        "sanity": sanity_list,
        "entries": {
            "baseline": result["base_entries"],
            "other": result["other_entries"],
        },
        "rows": [
            {
                "name": r["name"],
                "differing": r["differing"],
                "type_only": r["type_only"],
                "date_only": r["date_only"],
                "thresholded": r["thresholded"],
                "compress_type_differs": r["compress_type_differs"],
                "uncompressed_delta": r["uncompressed_delta"],
                "compressed_delta": r["compressed_delta"],
                "uncompressed_pct": r["uncompressed_pct"],
                "compressed_pct": r["compressed_pct"],
                "zero_baseline": r["zero_baseline"],
                "magnitude": r["magnitude"],
            }
            for r in result["rows"]
        ],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="zipdiff.py",
        description="Inspect one zip/EPUB archive, or diff two (baseline first).")
    p.add_argument("archives", nargs="+", metavar="ARCHIVE",
                   help="one path = inspect; two paths = diff (first is baseline)")
    p.add_argument("--threshold", default="0",
                   help="size-change threshold; bare number or N%% = percent "
                        "(default 0%%). Byte units are a future option.")
    p.add_argument("--json", action="store_true",
                   help="emit machine-readable JSON instead of text")
    p.add_argument("--all", action="store_true",
                   help="diff mode: print the full metadata table for all entries")
    p.add_argument("--sort", choices=("size", "name"), default="size",
                   help="diff entry ordering: size (magnitude, default) or name")
    p.add_argument("--ignore-dates", action="store_true",
                   help="do not count date_time as a difference")
    p.add_argument("--sanity", action="store_true",
                   help="force EPUB mimetype sanity checks on")
    p.add_argument("--no-sanity", action="store_true",
                   help="force EPUB mimetype sanity checks off")
    p.add_argument("--fail-on-threshold", action="store_true",
                   help="exit 1 if any entry crosses the threshold")
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if len(args.archives) > 2:
        parser.error("expected 1 (inspect) or 2 (diff) archive paths")

    try:
        threshold = parse_threshold(args.threshold)
    except ValueError as exc:
        parser.error(str(exc))

    if len(args.archives) == 1:
        path = args.archives[0]
        if not os.path.isfile(path):
            parser.error("not a file: %s" % path)
        meta, entries, order = read_archive(path)
        sanity = None
        if sanity_checks_enabled(path, args.sanity, args.no_sanity):
            sanity = run_sanity_checks(path, order, entries)
        if args.json:
            print(json.dumps({
                "mode": "inspect",
                "meta": meta,
                "entries": entries,
                "order": order,
                "sanity": sanity,
            }, indent=2))
        else:
            print(render_inspect(meta, entries, order, sanity))
        return 0

    base_path, other_path = args.archives
    for path in (base_path, other_path):
        if not os.path.isfile(path):
            parser.error("not a file: %s" % path)

    result = compare(base_path, other_path, threshold, ignore_dates=args.ignore_dates)

    sanity_list = []
    for path, order, entries in (
        (base_path, result["base_order"], result["base_entries"]),
        (other_path, result["other_order"], result["other_entries"]),
    ):
        if sanity_checks_enabled(path, args.sanity, args.no_sanity):
            sanity_list.append(run_sanity_checks(path, order, entries))
        else:
            sanity_list.append({"archive": path, "checked": False})

    if args.json:
        print(json.dumps(result_to_json(result, sanity_list), indent=2))
    else:
        print(render_diff(result, sanity_list, show_all=args.all, sort_key=args.sort))

    if args.fail_on_threshold and any(r["thresholded"] for r in result["rows"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
