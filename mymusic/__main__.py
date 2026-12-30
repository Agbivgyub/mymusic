"""Командная строка: сервер, сканирование, статистика."""
from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser

from . import config, db, library, server


def cmd_scan(args: argparse.Namespace) -> int:
    config.ensure_dirs()
    db.init()
    conn = db.connect()

    last = {"line": ""}

    def progress(report: dict) -> None:
        total = report.get("total") or 1
        done = report.get("done") or 0
        phase = report.get("phase", "scan")
        line = (
            f"\r[{phase}] {done}/{total}  "
            f"новых: {report.get('added', 0)}  "
            f"проанализировано: {report.get('analyzed', 0)}"
        )
        if line != last["line"]:
            print(line.ljust(100), end="", file=sys.stderr, flush=True)
            last["line"] = line

    try:
        report = library.scan(conn, force=args.force, progress=progress)
    finally:
        print(file=sys.stderr)
        conn.close()

    print(
        f"Готово за {report['seconds']} с: "
        f"всего {report['total']}, новых {report['added']}, "
        f"обновлено {report['updated']}, удалено {report['removed']}, "
        f"проанализировано {report['analyzed']}."
    )
    if report["errors"]:
        print(f"Ошибки ({len(report['errors'])}):", file=sys.stderr)
        for error in report["errors"][:20]:
            print(f"  - {error}", file=sys.stderr)
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    config.ensure_dirs()
    db.init()
    conn = db.connect()
    total = conn.execute("SELECT COUNT(*) AS n FROM tracks").fetchone()["n"]
    analyzed = conn.execute(
        "SELECT COUNT(*) AS n FROM tracks WHERE features IS NOT NULL"
    ).fetchone()["n"]
    liked = conn.execute("SELECT COUNT(*) AS n FROM tracks WHERE liked = 1").fetchone()["n"]
    plays = conn.execute("SELECT COUNT(*) AS n FROM plays").fetchone()["n"]
    print(f"Фонотека: {config.LIBRARY_DIR}")
    print(f"База:     {config.DB_PATH}")
    print(f"Треков:   {total} (проанализировано {analyzed}), любимых {liked}, прослушиваний {plays}")
    rows = conn.execute(
        "SELECT artist, COUNT(*) AS n FROM tracks WHERE artist != '' "
        "GROUP BY artist ORDER BY n DESC LIMIT 10"
    ).fetchall()
    if rows:
        print("\nТоп исполнителей:")
        for row in rows:
            print(f"  {row['artist']} — {row['n']}")
    conn.close()
    return 0


def cmd_fix_metadata(args: argparse.Namespace) -> int:
    config.ensure_dirs()
    db.init()
    from . import metadata

    conn = db.connect()
    try:
        changes = metadata.apply_fixes(
            conn,
            use_online=bool(args.online),
            apply=bool(args.apply),
            limit=args.limit,
        )
    finally:
        conn.close()
    if not changes:
        print("Подозрительных треков не найдено.")
        return 0
    verb = "Исправлено" if args.apply else "Найдено"
    print(f"{verb}: {len(changes)}")
    for c in changes:
        print(f"- #{c['id']}: {c['old_artist']} / {c['old_title']}  ->  {c['artist']} / {c['title']}")
    if not args.apply:
        print("Это предварительный просмотр. Добавьте --apply для применения.")
    if args.online and not args.apply:
        print("Проверка через интернет была включена (--online).")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    config.ensure_dirs()
    db.init()
    if not config.LIBRARY_DIR.exists():
        print(
            f"Папка с музыкой не найдена: {config.LIBRARY_DIR}\n"
            f"Создайте её или укажите путь: MYMUSIC_LIBRARY=/путь/к/музыке",
            file=sys.stderr,
        )
    elif not args.no_scan:
        server.start_scan(force=args.rescan)

    httpd = server.make_server(args.host, args.port)
    host, port = httpd.server_address[:2]
    url = f"http://{host}:{port}/"
    print(f"MyMusic: {url}")
    print(f"Фонотека: {config.LIBRARY_DIR}")
    print("Ctrl+C — остановить")
    if args.open and not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nПока!")
    finally:
        httpd.server_close()
    return 0


def cmd_desktop(args: argparse.Namespace) -> int:
    from . import desktop

    return desktop.run(
        server=args.server,
        port=args.port,
        data=args.data,
        offline=args.offline,
        ui=args.ui,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mymusic", description="Локальный музыкальный плеер с подборками")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="запустить веб-плеер (по умолчанию)")
    p_serve.add_argument("--host", default=config.HOST)
    p_serve.add_argument("--port", type=int, default=config.PORT)
    p_serve.add_argument("--no-scan", action="store_true", help="не сканировать фонотеку при старте")
    p_serve.add_argument("--rescan", action="store_true", help="пересчитать аудиопризнаки всех треков")
    p_serve.add_argument("--open", action="store_true", help="открыть браузер")
    p_serve.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    p_serve.set_defaults(func=cmd_serve)

    p_scan = sub.add_parser("scan", help="просканировать фонотеку")
    p_scan.add_argument("--force", action="store_true", help="пересчитать все признаки заново")
    p_scan.set_defaults(func=cmd_scan)

    p_stats = sub.add_parser("stats", help="показать статистику библиотеки")
    p_stats.set_defaults(func=cmd_stats)

    p_fix = sub.add_parser("fix-metadata", help="найти/исправить исполнителя и название")
    p_fix.add_argument("--apply", action="store_true", help="применить изменения в базе")
    p_fix.add_argument("--online", action="store_true", help="проверять спорные случаи через интернет (iTunes Search)")
    p_fix.add_argument("--limit", type=int, default=None, help="ограничить число изменений")
    p_fix.set_defaults(func=cmd_fix_metadata)

    p_desktop = sub.add_parser(
        "desktop",
        help="клиент для компьютера: сервер по сети и офлайн-режим",
    )
    p_desktop.add_argument("--server", default=None,
                           help="адрес сервера MyMusic, например http://192.168.1.10:8765")
    p_desktop.add_argument("--port", type=int, default=0,
                           help="локальный порт (по умолчанию 8766)")
    p_desktop.add_argument("--data", default=None,
                           help="каталог для скачанных треков")
    p_desktop.add_argument("--offline", action="store_true",
                           help="сразу открыть скачанное, без сервера")
    p_desktop.add_argument("--window", dest="ui", action="store_const", const="window",
                           help="открыть своё окно приложения (по умолчанию)")
    p_desktop.add_argument("--browser", dest="ui", action="store_const", const="browser",
                           help="открыть интерфейс в окне браузера")
    p_desktop.add_argument("--no-window", "--no-browser", dest="ui",
                           action="store_const", const="none",
                           help="только локальный сервер, без окна")
    p_desktop.set_defaults(func=cmd_desktop, ui="auto")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        argv = ["serve", *argv]
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 1
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
