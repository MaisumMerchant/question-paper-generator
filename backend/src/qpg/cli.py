"""Command line: `uv run qpg <command>`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from . import models


def _load(path: str):
    text = Path(path).read_text(encoding="utf-8")
    return yaml.safe_load(text) if path.endswith((".yaml", ".yml")) else json.loads(text)


def cmd_import(args: argparse.Namespace) -> int:
    from .ingest import import_records

    total = {"added": 0, "merged": 0, "clustered": 0, "quarantined": 0}
    for path in args.files:
        records = _load(path)
        if isinstance(records, dict):
            records = records.get("questions", [])
        with models.session() as db:
            rep = import_records(db, records).as_dict()
        for k in total:
            total[k] += rep[k]
        print(f"{path}: added {rep['added']}, merged {rep['merged']}, clustered {rep['clustered']}, "
              f"quarantined {rep['quarantined']}, errors {len(rep['errors'])}")
        for e in rep["errors"][:20]:
            print("  !", e)
    print("total:", total)
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    from . import papers

    with models.session() as db:
        paper, warnings = papers.create(db, _load(args.blueprint), args.seed)
        v = paper.latest
        for w in warnings:
            print("warning:", w)
        print(f"paper {paper.id} v{v.number}: {v.pages} page(s) at {v.font_pt}pt, "
              f"last page {v.last_page_fill:.0%} full{', OVERFLOW' if v.overflow else ''}")
        print("review:", v.review_pdf)
        print("print: ", v.print_pdf)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("qpg.api:app", host=args.host, port=args.port, reload=args.reload)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="qpg")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("import", help="import question JSON/YAML files into the bank")
    s.add_argument("files", nargs="+")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("build", help="build and render a paper from a blueprint")
    s.add_argument("blueprint")
    s.add_argument("--seed", type=int)
    s.set_defaults(fn=cmd_build)

    s = sub.add_parser("serve", help="run the API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--reload", action="store_true")
    s.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
