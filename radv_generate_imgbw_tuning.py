#!/usr/bin/env python3
"""Print Mesa compute-blit tuning tables from an imgbw sweep directory."""

import argparse
import csv
import math
from pathlib import Path
import re
from statistics import geometric_mean

FORMATS = {"r8": 1, "r16f": 2, "rgba8": 4, "rgba16f": 8, "rgba32f": 16}
SAMPLES = {"resolve": (2, 4, 8), "clear_image": (1, 2, 4, 8), "copy": (1, 2, 4, 8)}
FILENAME = re.compile(
    r"vkd\.imgbw\.(resolve|clear_image|copy)\.2d\.1layers\.(\w+)\."
    r"(\d+)s\.(nofmask|general|fmask)\.bpl(\d+)\.wave(32|64)\.csv"
)


def table_mean(path):
    values = []
    with path.open(newline="", encoding="utf-8-sig") as stream:
        rows = csv.reader(stream)
        header = next(rows, [])
        if not header or header[0].strip() != "Size":
            raise ValueError(f"{path}: missing Size header")
        for line, row in enumerate(rows, 2):
            if len(row) != len(header):
                raise ValueError(f"{path}:{line}: expected {len(header)} columns")
            for size, cell in zip(header[1:], row[1:]):
                if cell.strip() == "n/a":
                    continue
                try:
                    value = float(cell)
                except ValueError:
                    raise ValueError(f"{path}:{line}: invalid {size.strip()} value {cell!r}") from None
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"{path}:{line}: expected positive finite throughput, got {cell}")
                values.append(value)
    if not values:
        raise ValueError(f"{path}: no throughput measurements")
    return geometric_mean(values)


def select_settings(directory):
    winners = {}
    split = None
    for path in sorted(directory.glob("*.csv")):
        match = FILENAME.fullmatch(path.name)
        if not match:
            raise ValueError(f"unrecognized sweep filename: {path.name}")
        operation, fmt, samples, layout, bpl, wave = match.groups()
        samples, bpl, wave = int(samples), int(bpl), int(wave)
        if fmt not in FORMATS or samples not in SAMPLES[operation]:
            raise ValueError(f"unsupported format or sample count: {path.name}")
        if samples == 1:
            if layout != "nofmask":
                raise ValueError(f"unexpected layout for single-sample test: {path.name}")
        else:
            has_fmask = layout != "nofmask"
            if split is not None and split != has_fmask:
                raise ValueError("mixed FMASK and no-FMASK sweeps")
            split = has_fmask

        # GENERAL and no-FMASK results both use the ordinary table.
        key = operation, layout == "fmask", fmt, samples
        # For an exact tie prefer Wave64, then the smaller BPL.
        rank = table_mean(path), wave, -bpl
        if key not in winners or rank > winners[key]:
            winners[key] = rank

    for operation, fmask, counts, _ in branches(split):
        for fmt in FORMATS:
            for samples in counts:
                key = operation, fmask, fmt, samples
                if key not in winners:
                    layout = "general" if split and samples > 1 else "nofmask"
                    if fmask:
                        layout = "fmask"
                    raise ValueError(f"no CSV for {operation}.{fmt}.{samples}s.{layout}")
    return winners, split


def branches(split):
    if split:
        yield "resolve", True, SAMPLES["resolve"], "d->is_resolve && blit->src_has_non_identity_fmask"
    yield "resolve", False, SAMPLES["resolve"], "d->is_resolve"
    if split:
        yield "clear_image", True, (2, 4, 8), "d->clear_sample0_only"
    yield "clear_image", False, SAMPLES["clear_image"], "d->is_clear"
    if split:
        yield "copy", True, (2, 4, 8), "blit->copy_physical_samples"
    yield "copy", False, SAMPLES["copy"], None


def emit(winners, split):
    for i, (operation, fmask, counts, condition) in enumerate(branches(split)):
        prefix = "} else " if i else ""
        branch = f"if ({condition}) " if condition else ""
        print(f"{prefix}{branch}{{")
        for name in ("bpl", "wave_sizes"):
            print(f"   static const unsigned {name}[][{len(counts)}] = {{")
            print("      /* " + ", ".join(map(str, counts)) + " samples */")
            for fmt, bpe in FORMATS.items():
                cells = []
                for samples in counts:
                    key = operation, fmask, fmt, samples
                    _, wave, negative_bpl = winners[key]
                    cells.append(str(-negative_bpl if name == "bpl" else wave))
                print("      {" + ", ".join(cells) + f"}}, /* {bpe} bpe */")
            print("   };")

        if operation == "resolve":
            sample_index = "util_logbase2(d->src_samples) - 1"
        elif fmask:
            sample_index = "util_logbase2(d->dst_samples) - 1"
        else:
            sample_index = "util_logbase2(d->effective_dst_samples)"
        indices = f"[util_logbase2(d->dst_bpe)][{sample_index}]"
        print()
        print(f"   bytes_per_lane = bpl{indices};")
        print(f"   wave_size = wave_sizes{indices};")
    print("}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error(f"not a directory: {args.directory}")
    try:
        emit(*select_settings(args.directory))
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
