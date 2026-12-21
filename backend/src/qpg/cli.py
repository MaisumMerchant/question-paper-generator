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


def _sources(args: argparse.Namespace):
    from .sources import registry

    reg = registry.load()
    return reg, reg.select(args.sources)


def cmd_src_download(args: argparse.Namespace) -> int:
    from .sources import registry

    _, srcs = _sources(args)
    failed = 0
    for s in srcs:
        try:
            p = registry.download(s, force=args.force)
            print(f"{s.key}: {p.stat().st_size / 1e6:.0f} MB")
        except Exception as e:  # keep going; report at the end
            failed += 1
            print(f"{s.key}: FAILED {e}")
    return 1 if failed else 0


def cmd_src_status(args: argparse.Namespace) -> int:
    from .sources import pages

    _, srcs = _sources(args)
    for s in srcs:
        if not s.pdf.exists():
            print(f"{s.key:22} not downloaded")
            continue
        total = pages.page_count(s.pdf)
        done = len(list(s.extracted_dir.glob("p*.json"))) if s.extracted_dir.exists() else 0
        print(f"{s.key:22} {total:4} pages, {done:4} extracted")
    return 0


def cmd_src_assemble(args: argparse.Namespace) -> int:
    from .ingest import import_records
    from .sources import assemble, chapters, locate, pages, place, registry

    reg, srcs = _sources(args)
    table = chapters.load()
    out_dir = registry.DATA_DIR / "records"
    out_dir.mkdir(parents=True, exist_ok=True)
    for s in srcs:
        if not s.extracted_dir.exists():
            print(f"{s.key}: nothing extracted yet")
            continue
        total = pages.page_count(s.pdf)
        if s.kind == "past_paper":
            rep = assemble.past_paper(s, total, reg.min_year)
            placed = place.place(rep.records, reg, table)
            if placed:
                print(f"  language subjects: {placed['placed']} put on a book lesson, {placed['general']} general")
        else:
            plan = locate.load_plan(s)
            rep = assemble.book(s, total, plan.chapter_of if plan else None)
        check = chapters.reconcile(rep.records, table)
        path = out_dir / f"{s.key}.json"
        path.write_text(json.dumps(rep.records, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{s.key}: {rep.summary()}")
        if check:
            print(f"  chapters vs book: {check['matched']} match, {check['moved']} moved to the book's unit, "
                  f"{check['flagged']} flagged (source disagrees with the book)")
        print(f"  -> {path}")
        if args.do_import:
            with models.session() as db:
                r = import_records(db, rep.records).as_dict()
            print(f"  imported: added {r['added']}, merged {r['merged']}, clustered {r['clustered']}, "
                  f"flagged {r['flagged']}, quarantined {r['quarantined']}, errors {len(r['errors'])}")
            for e in r["errors"][:10]:
                print("  !", e)
    return 0


def cmd_src_locate(args: argparse.Namespace) -> int:
    from .sources import locate

    for s in _sources(args)[1]:
        if s.kind != "book":
            continue
        p = locate.locate(s, workers=args.workers, force=args.force)
        print(f"{s.key}: {len(p.openers)} chapter openers, {len(p.starts)} exercise starts, "
              f"{len(p.pages)} exercise pages", flush=True)
    return 0


def cmd_src_handoff(args: argparse.Namespace) -> int:
    from .sources import handoff

    total = 0
    for s in _sources(args)[1]:
        n = handoff.export(s, force=args.force)
        total += n
        print(f"{s.key}: {n} page(s) to transcribe")
    print(f"{total} page(s) in data/handoff/; instructions: data/handoff/INSTRUCTIONS.md")
    return 0


def cmd_src_validate(args: argparse.Namespace) -> int:
    from .sources import handoff

    bad = 0
    for s in _sources(args)[1]:
        if not s.extracted_dir.exists():
            continue
        problems = handoff.validate(s)
        n = len(list(s.extracted_dir.glob("p*.json")))
        c = len(list(s.extracted_dir.glob("c*.json")))
        print(f"{s.key}: {n} result file(s){f', {c} contents page(s)' if c else ''}, {len(problems)} problem(s)")
        for pr in problems[:20]:
            print("  !", pr)
        bad += len(problems)
    return 1 if bad else 0


def cmd_src_pack(args: argparse.Namespace) -> int:
    from .sources import packs

    paths = packs.pack(_sources(args)[1], args.name, size=args.size, include_done=args.all)
    for path in paths:
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB")
    print(f"{len(paths)} pack(s) in {packs.PACKS_DIR / args.name}" if paths else "nothing left to transcribe")
    return 0


def cmd_src_unpack(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .sources import packs, registry

    rep = packs.unpack([Path(p) for p in args.paths], registry.load(), force=args.force)
    print(f"saved {len(rep.saved)} result(s), {len(rep.problems)} problem(s)")
    for pr in rep.problems[:30]:
        print("  !", pr)
    return 1 if rep.problems else 0


def cmd_src_chapters(args: argparse.Namespace) -> int:
    from .sources import chapters

    from .sources import locate

    books = [s for s in _sources(args)[1] if s.kind == "book"]
    table = chapters.collect(books)
    for s in books:  # re-plan from the cached OCR with the new chapter list
        if locate.ocr_cache(s).exists():
            locate.locate(s)
    for klass, subjects in table.items():
        print(f"Class {klass}")
        for subject, chs in subjects.items():
            print(f"  {subject}: {len(chs)} chapters")
            if args.list:
                for ch in chs:
                    print(f"     {ch['number']:>2}. {ch['title']}")
    missing = [s.key for s in books if not s.extracted_dir.exists() or not any(s.extracted_dir.glob("c*.json"))]
    if missing:
        print("no contents results yet:", ", ".join(missing))
    print(f"-> {chapters.CHAPTERS_FILE}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import os

    import uvicorn

    from . import settings

    stop_tunnel = None
    if args.tunnel:
        from . import tunnel as cf

        def on_address(public: str) -> None:
            os.environ["QPG_PUBLIC_URL"] = settings.PUBLIC_URL = public  # env too, for --reload workers
            print(f"tunnel: {public}  (new address: re-share open review links from the Papers tab)")

        stop_tunnel = cf.keep(args.port, on_address)
    print(f"admin: http://{args.host}:{args.port}/admin?key={settings.admin_key()}")
    if not args.tunnel:
        print(f"review links use {settings.PUBLIC_URL}")
    try:
        uvicorn.run("qpg.api:app", host=args.host, port=args.port, reload=args.reload)
    finally:
        if stop_tunnel is not None:
            stop_tunnel()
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

    src = sub.add_parser("sources", help="download and extract question sources (config/sources.yaml)")
    ssub = src.add_subparsers(dest="src_cmd", required=True)

    def with_sources(parser):
        parser.add_argument("sources", nargs="*", help="source keys or prefixes (e.g. past-XI, book-XI); default all")
        return parser

    s = with_sources(ssub.add_parser("download", help="download source PDFs"))
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_src_download)

    s = with_sources(ssub.add_parser("status", help="pages and extraction progress per source"))
    s.set_defaults(fn=cmd_src_status)

    s = with_sources(ssub.add_parser("locate", help="find exercise and contents pages in books with local OCR"))
    s.add_argument("--workers", type=int, default=6)
    s.add_argument("--force", action="store_true", help="re-run OCR instead of using the cache")
    s.set_defaults(fn=cmd_src_locate)

    s = with_sources(ssub.add_parser("handoff", help="export pages + instructions for an outside tool (Antigravity)"))
    s.add_argument("--force", action="store_true", help="include pages that already have results")
    s.set_defaults(fn=cmd_src_handoff)

    s = with_sources(ssub.add_parser("validate", help="check result files written by an outside tool"))
    s.set_defaults(fn=cmd_src_validate)

    s = with_sources(ssub.add_parser("pack", help="zip pages + instructions for a chat tool (Gemini)"))
    s.add_argument("--name", required=True, help="name for this set, e.g. urdu-index -> urdu-index-001.zip")
    s.add_argument("--size", type=int, default=40, help="pages per pack")
    s.add_argument("--all", action="store_true", help="also pack pages that already have a result")
    s.set_defaults(fn=cmd_src_pack)

    s = ssub.add_parser("unpack", help="check and save results returned for packs")
    s.add_argument("paths", nargs="+", help="result zip(s), folder(s) or JSON files")
    s.add_argument("--force", action="store_true", help="replace results that already exist")
    s.set_defaults(fn=cmd_src_unpack)

    s = with_sources(ssub.add_parser("chapters", help="chapter list per class/subject from contents pages"))
    s.add_argument("--list", action="store_true", help="print every chapter title")
    s.set_defaults(fn=cmd_src_chapters)

    s = with_sources(ssub.add_parser("assemble", help="build question records from extracted pages"))
    s.add_argument("--import", dest="do_import", action="store_true", help="also import into the bank")
    s.set_defaults(fn=cmd_src_assemble)

    s = sub.add_parser("serve", help="run the API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--reload", action="store_true")
    s.add_argument("--tunnel", action="store_true",
                   help="also open a Cloudflare quick tunnel so teachers' phones can reach review links")
    s.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
