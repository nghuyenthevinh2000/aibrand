"""CLI entrypoint and self-check for the batch content factory."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence

from factory import DEFAULT_WORKSPACE, atomic_write_json
from factory.cloud import (
    buffer_channels_list,
    build_buffer_post_cmd,
    build_rclone_batch_sync_cmd,
    build_rclone_upload_cmd,
    ensure_gdrive_folder,
    find_buffer,
    find_rclone,
    postiz_integrations_list,
    publish_video_to_buffer,
    publish_video_to_postiz,
    rclone_batch_sync_videos,
    rclone_upload_video_bundle,
    resolve_buffer_channel_id,
    resolve_postiz_integration_id,
    upload_video_bundle,
)
from factory.registry import (
    import_pages,
    init_workspace,
    load_page_template,
    load_pages,
    load_workspace_config,
    page_research_dir,
    page_videos_dir,
    page_work_dir,
    resolve_page_gdrive_folder,
    save_page_template,
    set_dotted_key,
    upsert_page,
    validate_template,
    validate_video_bundle,
)
from factory.research import (
    RESEARCH_SHEET_HEADERS,
    build_sheet_rows,
    run_batch_research,
    sync_saved_research_to_gsheets,
)



def _split_multi(values: Optional[Sequence[str]]) -> List[str]:
    out: List[str] = []
    for raw in values or []:
        for part in str(raw).split(","):
            p = part.strip()
            if p:
                out.append(p)
    return out


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def run_check() -> int:
    """Fast stdlib self-check covering 100-page templates, research, and dry-run video batching."""
    with tempfile.TemporaryDirectory(prefix="factory_check_") as tmp:
        ws = Path(tmp) / "workspace"
        init_workspace(ws, gsheet_id="sheet_test_123", gsheet_tab="Research", gdrive_root_folder_id="drive_root_123")

        # 1. Generate and import 100 pages with distinct per-page brand overrides.
        csv_path = Path(tmp) / "pages_100.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow([
                "page_id", "name", "topic", "platform", "handle",
                "base_template", "gdrive_folder_id", "voice_id", "bg_top", "cyan", "orange", "caption_look",
            ])
            for i in range(1, 101):
                bg_top = f"#F{i % 10}F{i % 9}EE"
                cyan = "#63F2F7" if i % 2 == 0 else "#FFDE59"
                cap_look = "boxed_highlight" if i % 2 == 0 else "bold_pop"
                writer.writerow([
                    f"page_{i:03d}",
                    f"Page {i:03d}",
                    f"topic_{(i - 1) % 5 + 1}",
                    "facebook",
                    f"handle_{i:03d}",
                    "nas-daily-review",
                    f"gdrive_folder_{i:03d}",
                    f"voice_{i:03d}",
                    bg_top,
                    cyan,
                    "#D9541E",
                    cap_look,
                ])

        imported = import_pages(ws, csv_path)
        assert len(imported) == 100, f"Expected 100 imported pages, got {len(imported)}"
        pages = load_pages(ws)
        assert len(pages) == 100

        for idx, p in enumerate(pages, start=1):
            tmpl = load_page_template(ws, p["page_id"])
            errs = validate_template(tmpl)
            assert not errs, f"Template validation failed for {p['page_id']}: {errs}"
            assert tmpl["voice"]["model_id"] == "eleven_v3"
            assert tmpl["theme"]["bgTop"] == f"#F{idx % 10}F{idx % 9}EE"

        # Verify mandatory eleven_v3 enforcement rejects non-eleven_v3 providers.
        bad_tmpl = load_page_template(ws, "page_001")
        bad_tmpl["voice"]["provider"] = "kokoro"
        assert validate_template(bad_tmpl), "Expected validation error for non-elevenlabs provider"

        # 2. Run batch research across pages with a deterministic stub collector.
        def _stub_collector(ch: Any, cfg: Any, run_dir: Optional[Path] = None) -> Dict[str, Any]:
            return {
                "channel_id": ch.channel_id,
                "topic": ch.topic,
                "platform": ch.platform,
                "status": "ok",
                "reels": [
                    {
                        "video_id": f"vid_{ch.channel_id}_1",
                        "url": f"https://www.facebook.com/reel/{ch.channel_id}01",
                        "caption": f"Top AI workflow for {ch.channel_id}",
                        "author_handle": f"author_{ch.channel_id}",
                        "views": 120000,
                        "likes": 4500,
                        "comments": 210,
                        "shares": 320,
                        "hashtags": ["ai", "automation"],
                    }
                ],
            }

        subset_ids = [f"page_{i:03d}" for i in range(1, 11)]
        res_summary = run_batch_research(
            ws,
            page_ids=subset_ids,
            batch_size=4,
            workers=2,
            sync_gsheet=False,
            collector_fn=_stub_collector,
        )
        assert res_summary["pages_processed"] == 10
        assert res_summary["total_reels"] == 10

        per_page_map: Dict[str, Dict[str, Any]] = {}
        for pid in subset_ids:
            rfile = page_research_dir(ws, pid) / "latest.json"
            assert rfile.exists(), f"Missing per-page research JSON: {rfile}"
            per_page_map[pid] = json.loads(rfile.read_text(encoding="utf-8"))

        rows = build_sheet_rows(per_page_map, {p["page_id"]: p for p in pages})
        assert len(rows) >= 10
        assert all(len(r) == len(RESEARCH_SHEET_HEADERS) for r in rows)

        # 3. Verify page templates resolve through tools.video_engine.
        for pid, expected_cyan in (("page_001", "#FFDE59"), ("page_002", "#63F2F7")):
            tmpl = load_page_template(ws, pid)
            assert tmpl["theme"]["cyan"] == expected_cyan, f"Template color {expected_cyan} missing in {pid}"

        # 5. Verify rclone resolution & fast upload/batch-sync command generation.
        assert find_rclone(), "Expected rclone binary to be found (matching scripts/gdrive_sync.sh)"
        up_cmd = build_rclone_upload_cmd(
            page_videos_dir(ws, "page_001") / "sample-slug",
            page_id="page_001",
            slug="sample-slug",
            page_folder_id="gdrive_folder_001",
            dry_run=True,
        )
        assert "--drive-root-folder-id" in up_cmd and "gdrive_folder_001" in up_cmd
        assert "/final.mp4" in up_cmd and "--dry-run" in up_cmd
        ph_cmd = build_rclone_upload_cmd(
            page_videos_dir(ws, "page_001") / "sample-slug",
            page_id="page_001",
            slug="sample-slug",
            page_folder_id="REPLACE_WITH_PAGE_1_GDRIVE_FOLDER_ID",
            dry_run=True,
        )
        assert "--drive-root-folder-id" not in ph_cmd

        # 5b. Verify bundle brand guard rejects cross-page mixups.
        sample_dir = page_videos_dir(ws, "page_001") / "sample-slug"
        sample_dir.mkdir(parents=True, exist_ok=True)
        (sample_dir / "final.mp4").write_bytes(b"mp4")
        (sample_dir / "template.json").write_text(json.dumps({"name": "page_001", "base_template": "nas-daily-review"}), encoding="utf-8")
        (sample_dir / "caption.md").write_text("- Page: page_001\n", encoding="utf-8")
        assert not validate_video_bundle(sample_dir, pages[0])
        assert validate_video_bundle(sample_dir, pages[1]), "Expected mismatch for wrong page_id"

        batch_cmd = build_rclone_batch_sync_cmd(ws / "pages", root_folder_id="drive_root_123", dry_run=True)
        assert "--fast-list" in batch_cmd and "16" in batch_cmd and "64M" in batch_cmd
        assert "/*/videos/*/final.mp4" in batch_cmd

        # 6. Verify Buffer CLI resolution & TikTok post command generation.
        assert find_buffer(), "Expected @bufferapp/cli (`buffer`) binary to be installed"
        buf_cmd = build_buffer_post_cmd(
            "ch_tiktok_123",
            page_videos_dir(ws, "page_001") / "sample-slug" / "final.mp4",
            text="Test TikTok caption #ai",
            dry_run=True,
        )
        assert "posts" in buf_cmd and "create" in buf_cmd and "--dry-run" in buf_cmd
        assert '"channelId": "ch_tiktok_123"' in " ".join(buf_cmd)
        for bad_caption in ("**bold** caption", "** **", "## Heading\nbody", "[link](https://example.com)"):
            try:
                build_buffer_post_cmd(
                    "ch_fb_123",
                    page_videos_dir(ws, "page_001") / "sample-slug" / "final.mp4",
                    text=bad_caption,
                    dry_run=True,
                )
                raise AssertionError(f"Expected ValueError for markdown caption: {bad_caption!r}")
            except ValueError:
                pass

    print("factory self-check passed: 100 pages, templates, research, and dry-run video batching OK.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m factory",
        description="Batch content factory CLI for 100+ pages, brand templates, inflow research, and videos.",
    )
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE, help=f"Workspace dir (default: {DEFAULT_WORKSPACE})")
    parser.add_argument("--check", action="store_true", help="Run fast self-check and exit")

    sub = parser.add_subparsers(dest="command")

    # init
    p_init = sub.add_parser("init", help="Initialize factory workspace")
    p_init.add_argument("--gsheet-id", default="", help="Default Google Spreadsheet ID for research sync")
    p_init.add_argument("--gsheet-tab", default="Research", help="Google Sheet tab name (default: Research)")
    p_init.add_argument("--gdrive-root", default="", help="Root Google Drive folder ID for per-page folders")
    p_init.add_argument("--gdrive-remote", default="", help="rclone remote name (default: gdrive:)")
    p_init.add_argument("--gdrive-remote-dir", default="", help="Remote base path when no root folder ID is set")
    p_init.add_argument("--from-inflow", type=Path, help="Optional inflow channels JSON to import immediately")

    # page
    p_page = sub.add_parser("page", help="Manage pages/channels")
    page_sub = p_page.add_subparsers(dest="page_cmd", required=True)

    p_page_add = page_sub.add_parser("add", help="Add or update a single page")
    p_page_add.add_argument("--id", required=True, dest="page_id")
    p_page_add.add_argument("--name", default="")
    p_page_add.add_argument("--topic", default="default")
    p_page_add.add_argument("--platform", default="facebook")
    p_page_add.add_argument("--handle", default="")
    p_page_add.add_argument("--base-template", default="nas-daily-review")
    p_page_add.add_argument("--gdrive-folder-id", default="")
    p_page_add.add_argument("--gsheet-id", default="")
    p_page_add.add_argument("--cdp-port", type=int, default=None)

    p_page_imp = page_sub.add_parser("import", help="Bulk-import pages from JSON or CSV")
    p_page_imp.add_argument("source", type=Path, help="Path to JSON or CSV file")

    p_page_ls = page_sub.add_parser("list", help="List registered pages")
    p_page_ls.add_argument("--topic", action="append", default=[])

    # template
    p_tmpl = sub.add_parser("template", help="Inspect, edit, or validate per-page brand templates")
    tmpl_sub = p_tmpl.add_subparsers(dest="tmpl_cmd", required=True)

    p_t_show = tmpl_sub.add_parser("show", help="Print a page's template.json")
    p_t_show.add_argument("page_id")

    p_t_set = tmpl_sub.add_parser("set", help="Set a dotted key on a page's template.json")
    p_t_set.add_argument("page_id")
    p_t_set.add_argument("key", help="Dotted key path (e.g. theme.bgTop, voice.voice_id, caption_look)")
    p_t_set.add_argument("value", help="Value (JSON literal or string)")

    p_t_val = tmpl_sub.add_parser("validate", help="Validate templates for all or one page")
    p_t_val.add_argument("page_id", nargs="?", default=None)

    # research
    p_res = sub.add_parser("research", help="Run inflow_research across managed pages + save JSON + sync GSheet")
    p_res.add_argument("--page", action="append", default=[], help="Filter page_id (repeatable or comma-separated)")
    p_res.add_argument("--topic", action="append", default=[], help="Filter topic (repeatable or comma-separated)")
    p_res.add_argument("--limit", type=int, default=100, help="Target reels per channel (default: 100)")
    p_res.add_argument("--workers", type=int, default=3, help="Parallel browser workers (default: 3)")
    p_res.add_argument("--batch-size", type=int, default=25, help="Channels per batch chunk (default: 25)")
    p_res.add_argument("--min-views", type=int, default=0)
    p_res.add_argument("--max-followers", type=int, default=None)
    p_res.add_argument("--no-enrich-followers", action="store_true")
    p_res.add_argument("--headless", action="store_true")
    p_res.add_argument("--from-file", type=Path, default=None, help="Offline replay snapshot JSON/dir")
    p_res.add_argument("--no-gsheet", action="store_true", help="Skip Google Sheet sync")
    p_res.add_argument("--gsheet-id", default=None)
    p_res.add_argument("--gsheet-tab", default=None)

    # sync-sheets
    p_sync = sub.add_parser("sync-sheets", help="Sync saved per-page research/latest.json files to Google Sheets")
    p_sync.add_argument("--page", action="append", default=[])
    p_sync.add_argument("--gsheet-id", default=None)
    p_sync.add_argument("--gsheet-tab", default=None)

    # video
    p_vid = sub.add_parser("video", help="Plan and batch-render template-precise videos")
    vid_sub = p_vid.add_subparsers(dest="vid_cmd", required=True)

    p_v_plan = vid_sub.add_parser("plan", help="Generate starter jobs JSON from per-page research")
    p_v_plan.add_argument("--page", action="append", default=[])
    p_v_plan.add_argument("--top-n", type=int, default=1)
    p_v_plan.add_argument("--out", type=Path, required=True, help="Output jobs JSON path")

    p_v_build = vid_sub.add_parser("build", help="Batch-render videos from a jobs JSON file")
    p_v_build.add_argument("--jobs", type=Path, required=True, help="Path to jobs JSON")
    p_v_build.add_argument("--page", action="append", default=[], help="Filter page_id")
    p_v_build.add_argument("--workers", type=int, default=2, help="Parallel video workers (default: 2)")
    p_v_build.add_argument("--no-upload", action="store_true", help="Skip Google Drive upload")
    p_v_build.add_argument("--backend", choices=("rclone", "gdrive"), default=None, help="Upload backend (default: rclone)")
    p_v_build.add_argument("--dry-run", action="store_true", help="Generate HTML/timings/template without TTS/render/upload")
    p_v_build.add_argument("--no-resume", action="store_true", help="Rebuild jobs even if already done in state")

    # upload
    p_up = sub.add_parser("upload", help="Upload rendered video bundles to Google Drive (fast rclone by default)")
    p_up.add_argument("--page", default=None, dest="page_id", help="Page ID (omit with --all)")
    p_up.add_argument("--slug", default=None, help="Video slug (omit with --all)")
    p_up.add_argument("--all", action="store_true", help="Parallel-sync all pages/*/videos/* via rclone --fast-list")
    p_up.add_argument("--backend", choices=("rclone", "gdrive"), default=None, help="Upload backend (default: rclone)")
    p_up.add_argument("--gdrive-root", default=None, help="Override Drive root folder ID")
    p_up.add_argument("--dry-run", action="store_true", help="Preview rclone transfer without uploading")

    # publish (Buffer CLI)
    p_pub = sub.add_parser("publish", help="Publish/schedule rendered video to TikTok/social via Buffer CLI")
    p_pub.add_argument("--page", default=None, dest="page_id", help="Page ID")
    p_pub.add_argument("--slug", default=None, help="Video slug under pages/<page_id>/videos/<slug>/")
    p_pub.add_argument("--channel-id", default=None, help="Buffer channel ID (auto-resolved if omitted)")
    p_pub.add_argument("--text", default=None, help="Override caption (defaults to caption.md)")
    p_pub.add_argument("--mode", choices=("addToQueue", "shareNow", "shareNext", "customScheduled"), default="addToQueue")
    p_pub.add_argument("--due-at", default=None, help="ISO-8601 timestamp with offset for customScheduled")
    p_pub.add_argument("--draft", action="store_true", help="Save as Buffer draft instead of scheduling")
    p_pub.add_argument("--list-channels", action="store_true", help="List connected Buffer/Postiz channels")
    p_pub.add_argument("--backend", choices=("auto", "postiz", "buffer"), default="auto", help="Publishing backend (default: auto)")
    p_pub.add_argument("--postiz-url", default="http://127.0.0.1:4007/api/public/v1", help="Postiz public API URL")
    p_pub.add_argument("--dry-run", action="store_true", help="Validate locally without posting")

    # status
    sub.add_parser("status", help="Show workspace counts and batch video state")

    # web
    p_web = sub.add_parser("web", help="Launch local research insights dashboard")
    p_web.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.check:
        return run_check()
    if not args.command:
        parser.print_help()
        return 0

    ws: Path = args.workspace

    if args.command == "init":
        _print_json(init_workspace(
            ws,
            gsheet_id=args.gsheet_id,
            gsheet_tab=args.gsheet_tab,
            gdrive_root_folder_id=args.gdrive_root,
            gdrive_remote=args.gdrive_remote,
            gdrive_remote_dir=args.gdrive_remote_dir,
            from_inflow=args.from_inflow,
        ))
        return 0

    if args.command == "page":
        if args.page_cmd == "add":
            rec = upsert_page(ws, {
                "page_id": args.page_id,
                "name": args.name or args.page_id,
                "topic": args.topic,
                "platform": args.platform,
                "handle": args.handle or args.page_id,
                "base_template": args.base_template,
                "gdrive_folder_id": args.gdrive_folder_id,
                "gsheet_id": args.gsheet_id,
                "cdp_port": args.cdp_port,
            })
            _print_json(rec)
            return 0
        if args.page_cmd == "import":
            imported = import_pages(ws, args.source)
            _print_json({"imported_count": len(imported), "page_ids": [p["page_id"] for p in imported]})
            return 0
        if args.page_cmd == "list":
            pages = load_pages(ws, topics=_split_multi(args.topic))
            _print_json({"count": len(pages), "pages": pages})
            return 0

    if args.command == "template":
        if args.tmpl_cmd == "show":
            _print_json(load_page_template(ws, args.page_id))
            return 0
        if args.tmpl_cmd == "set":
            tmpl = load_page_template(ws, args.page_id)
            set_dotted_key(tmpl, args.key, args.value)
            save_page_template(ws, args.page_id, tmpl)
            _print_json({"page_id": args.page_id, "updated_key": args.key})
            return 0
        if args.tmpl_cmd == "validate":
            targets = load_pages(ws, page_ids=[args.page_id] if args.page_id else None)
            failures = {}
            for p in targets:
                errs = validate_template(load_page_template(ws, p["page_id"]))
                if errs:
                    failures[p["page_id"]] = errs
            _print_json({"checked": len(targets), "valid": len(targets) - len(failures), "failures": failures})
            return 1 if failures else 0

    if args.command == "research":
        _print_json(run_batch_research(
            ws,
            page_ids=_split_multi(args.page),
            topics=_split_multi(args.topic),
            limit=args.limit,
            workers=args.workers,
            batch_size=args.batch_size,
            min_views=args.min_views,
            max_followers=args.max_followers,
            enrich_followers=not args.no_enrich_followers,
            headless=args.headless,
            from_file=args.from_file,
            sync_gsheet=not args.no_gsheet,
            gsheet_id=args.gsheet_id,
            gsheet_tab=args.gsheet_tab,
        ))
        return 0

    if args.command == "sync-sheets":
        _print_json(sync_saved_research_to_gsheets(
            ws,
            page_ids=_split_multi(args.page),
            gsheet_id=args.gsheet_id,
            gsheet_tab=args.gsheet_tab,
        ))
        return 0

    if args.command == "video":
        print("factory/video.py has been removed; use `uv run python -m tools.video_engine <group>` directly.", file=sys.stderr)
        return 1

    if args.command == "upload":
        cfg = load_workspace_config(ws)
        backend = (args.backend or cfg.get("upload_backend") or "rclone").strip().lower()
        root_id = str(args.gdrive_root or cfg.get("gdrive_root_folder_id") or "").strip()

        if args.all:
            _print_json(rclone_batch_sync_videos(
                ws / "pages",
                remote=str(cfg.get("gdrive_remote") or "gdrive:"),
                remote_dir=str(cfg.get("gdrive_remote_dir") or "factory-pages"),
                root_folder_id=root_id,
                dry_run=args.dry_run,
            ))
            return 0

        if not args.page_id or not args.slug:
            print("Provide --page and --slug (or pass --all).", file=sys.stderr)
            return 1

        pages = {p["page_id"]: p for p in load_pages(ws)}
        if args.page_id not in pages:
            print(f"Page not found: {args.page_id}", file=sys.stderr)
            return 1
        page = pages[args.page_id]
        folder_id = str(page.get("gdrive_folder_id") or "").strip()
        if folder_id.upper().startswith("REPLACE_WITH_"):
            folder_id = ""
        final_dir = page_videos_dir(ws, args.page_id) / args.slug
        bundle_errs = validate_video_bundle(final_dir, page)
        if bundle_errs:
            for err in bundle_errs:
                print(f"Brand/bundle error: {err}", file=sys.stderr)
            return 1

        if backend == "rclone" and find_rclone():
            _print_json(rclone_upload_video_bundle(
                final_dir,
                page_id=args.page_id,
                slug=args.slug,
                remote=str(cfg.get("gdrive_remote") or "gdrive:"),
                remote_dir=str(cfg.get("gdrive_remote_dir") or "factory-pages"),
                page_folder_id=folder_id,
                root_folder_id=root_id,
                page_gdrive_path=str(page.get("gdrive_path") or "").strip(),
                dry_run=args.dry_run,
            ))
            return 0

        if not folder_id:
            folder_id = ensure_gdrive_folder(args.page_id, parent_id=root_id or None)
            resolve_page_gdrive_folder(ws, args.page_id, folder_id)
        _print_json(upload_video_bundle(folder_id, args.slug, final_dir))
        return 0

    if args.command == "publish":
        if args.list_channels:
            _print_json({
                "buffer": buffer_channels_list() if find_buffer() else [],
                "postiz": postiz_integrations_list(args.postiz_url),
            })
            return 0
        if not args.page_id or not args.slug:
            print("Provide --page and --slug (or pass --list-channels).", file=sys.stderr)
            return 1
        pages = {p["page_id"]: p for p in load_pages(ws)}
        if args.page_id not in pages:
            print(f"Page not found: {args.page_id}", file=sys.stderr)
            return 1
        page = pages[args.page_id]
        final_dir = page_videos_dir(ws, args.page_id) / args.slug
        bundle_errs = validate_video_bundle(final_dir, page)
        if bundle_errs:
            for err in bundle_errs:
                print(f"Brand/bundle error: {err}", file=sys.stderr)
            return 1

        use_postiz = args.backend == "postiz" or (
            args.backend == "auto" and (bool(page.get("postiz_integration_id")) or page.get("platform") == "facebook")
        )
        if use_postiz:
            integration_id = args.channel_id or resolve_postiz_integration_id(page, postiz_url=args.postiz_url)
            _print_json(publish_video_to_postiz(
                integration_id,
                final_dir,
                text=args.text,
                schedule=args.due_at,
                postiz_url=args.postiz_url,
                dry_run=args.dry_run,
            ))
            return 0

        channel_id = args.channel_id or resolve_buffer_channel_id(page)
        _print_json(publish_video_to_buffer(
            channel_id,
            final_dir,
            text=args.text,
            mode=args.mode,
            due_at=args.due_at,
            draft=args.draft,
            dry_run=args.dry_run,
        ))
        return 0

    if args.command == "status":
        pages = load_pages(ws)
        state_path = ws / "state" / "video_batch.json"
        vstate = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        researched = sum(1 for p in pages if (page_research_dir(ws, p["page_id"]) / "latest.json").exists())
        _print_json({
            "workspace": str(ws),
            "config": load_workspace_config(ws),
            "pages": len(pages),
            "pages_with_research": researched,
            "video_jobs_tracked": len(vstate),
        })
        return 0

    if args.command == "web":
        from factory.web.server import serve
        serve(host=args.host, port=args.port)
        return 0

    return 0
