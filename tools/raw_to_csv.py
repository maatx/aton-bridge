#!/usr/bin/env python3
"""Convert aton-bridge raw logs into a CSV file, to help decode the remaining fields.

Usage:
    python3 tools/raw_to_csv.py data/raw-2026-12-08.log [more files...] -o frames.csv [--anonymize]

Every 130-byte data frame becomes one row with:
- the values already decoded by aton_bridge.py
- every 16-bit word of the frame (offsets 12-128) as unsigned, two's complement and sign-magnitude,
  so unknown fields can be matched against the ATON cloud values (portal, app or the cloud integration)

--anonymize replaces the serial number with XXXXXXXXXXX in the output.
Use it before sharing a CSV publicly.
Other message types are counted and printed at the end.
"""
import argparse
import collections
import csv
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import aton_bridge as ab  # noqa: E402

WORD_OFFSETS = list(range(12, 130, 2))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("logs", nargs="+", help="raw-YYYY-MM-DD.log files written by aton-bridge")
    ap.add_argument("-o", "--output", default="frames.csv", help="output CSV file (default frames.csv)")
    ap.add_argument("--anonymize", action="store_true", help="hide the serial number in the output")
    args = ap.parse_args()

    decoded_keys = None
    others = collections.Counter()
    rows = 0
    with open(args.output, "w", newline="") as out:
        w = None
        for path in args.logs:
            with open(path) as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) < 4 or parts[1] not in ("I2C", "C2I"):
                        continue
                    data = bytes.fromhex(parts[3])
                    if parts[1] == "I2C" and len(data) == ab.FRAME_LEN_DATA and data[0] == ab.FRAME_TYPE_DATA:
                        values = ab.decode_data_frame(data)
                        if args.anonymize:
                            values["serial"] = "X" * 11
                            data = data[:1] + b"X" * 11 + data[12:]
                        if w is None:
                            decoded_keys = list(values.keys())
                            header = ["received_at"] + decoded_keys
                            for o in WORD_OFFSETS:
                                header += [f"u{o}", f"s{o}", f"sm{o}"]
                            header.append("raw_hex")
                            w = csv.writer(out)
                            w.writerow(header)
                        row = [parts[0]] + [values[k] for k in decoded_keys]
                        for o in WORD_OFFSETS:
                            row += [ab.u16(data, o), struct.unpack_from(">h", data, o)[0], ab.sm16(data, o)]
                        row.append(data.hex())
                        w.writerow(row)
                        rows += 1
                    else:
                        others[(parts[1], f"0x{data[0]:02x}" if data else "-", len(data))] += 1
    print(f"{rows} data frames written to {args.output}")
    if others:
        print("Other messages (direction, first byte, length): count")
        for k, v in sorted(others.items()):
            print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
