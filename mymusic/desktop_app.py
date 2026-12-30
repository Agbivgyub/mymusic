"""Нативное окно MyMusic на GTK + WebKitGTK.

Это не вкладка браузера, а обычная программа: своё окно, заголовок, иконка
в доке, запуск из меню приложений. Внутри — тот же интерфейс, что и в
веб-версии, поэтому все возможности (плеер, скачивание, офлайн) работают
без отдельной реализации.

Поддерживаются оба актуальных стека:

* GTK 4 + WebKitGTK 6.0 (пакет ``webkitgtk-6.0``);
* GTK 3 + WebKit2GTK 4.1/4.0 (пакет ``webkit2gtk-4.1``).

Если ни одного нет, клиент откатывается на окно браузера.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

APP_ID = "io.github.mymusic.MyMusic"
APP_TITLE = "MyMusic"
ICON_NAME = "mymusic"

_TYPELIB_DIRS = (
    Path("/usr/lib/girepository-1.0"),
    Path("/usr/lib64/girepository-1.0"),
    Path("/usr/local/lib/girepository-1.0"),
)


# ---------------------------------------------------------------------------
# поиск GTK и WebKit
# ---------------------------------------------------------------------------


def _typelib_versions(name: str) -> set[str]:
    """Версии typelib без загрузки самого пространства имён.

    Загружать Gtk, чтобы проверить наличие WebKit, нельзя: gi запоминает
    версию и вторая попытка (Gtk 3 после Gtk 4) падает.
    """
    dirs: list[Path] = []
    extra = os.environ.get("GI_TYPELIB_PATH", "")
    dirs.extend(Path(item) for item in extra.split(os.pathsep) if item)
    dirs.extend(_TYPELIB_DIRS)
    found: set[str] = set()
    prefix = name + "-"
    suffix = ".typelib"
    for directory in dirs:
        try:
            entries = list(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            filename = entry.name
            if filename.startswith(prefix) and filename.endswith(suffix):
                found.add(filename[len(prefix):-len(suffix)])
    return found


def _stack() -> SimpleNamespace | None:
    try:
        import gi
    except ImportError:
        return None

    if "6.0" in _typelib_versions("WebKit"):
        try:
            gi.require_version("Gtk", "4.0")
            gi.require_version("WebKit", "6.0")
            from gi.repository import Gio, GLib, Gtk, WebKit
            return SimpleNamespace(Gtk=Gtk, Gio=Gio, GLib=GLib,
                                   WebKit=WebKit, gtk=4)
        except (ImportError, ValueError):
            pass

    for version in ("4.1", "4.0"):
        if version not in _typelib_versions("WebKit2"):
            continue
        try:
            gi.require_version("Gtk", "3.0")
            gi.require_version("WebKit2", version)
            from gi.repository import Gio, GLib, Gtk, WebKit2 as WebKit
            return SimpleNamespace(Gtk=Gtk, Gio=Gio, GLib=GLib,
                                   WebKit=WebKit, gtk=3)
        except (ImportError, ValueError):
            continue
    return None


def available() -> bool:
    """Есть ли графическая сессия и рабочий GTK + WebKit."""
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return _stack() is not None


def ensure_icon(source: Path | str | None, name: str = ICON_NAME) -> None:
    """Копирует иконку в пользовательский hicolor, если её там ещё нет.

    Нужно для запуска из исходников: ярлык ставит иконку сам, а прямой
    запуск без установки остался бы с иконкой по умолчанию.
    """
    if not source:
        return
    path = Path(source)
    if not path.is_file():
        return
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    target = Path(data_home) / "icons/hicolor/scalable/apps" / f"{name}.svg"
    try:
        if target.is_file():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    except OSError:
        pass


# ---------------------------------------------------------------------------
# вспомогательное
# ---------------------------------------------------------------------------


def _open_external(uri: str) -> None:
    if not uri or not uri.lower().startswith(("http://", "https://", "mailto:")):
        return
    try:
        _stack().Gio.AppInfo.launch_default_for_uri(uri, None)
    except Exception:  # noqa: BLE001 — внешняя ссылка не должна ломать плеер
        pass


def _settings_properties() -> dict[str, object]:
    return {
        "enable-javascript": True,
        "enable-media": True,
        "enable-webaudio": True,
        "enable-smooth-scrolling": True,
        "enable-page-cache": True,
        # Автопереход к следующему треку не должен требовать клика.
        "media-playback-requires-user-gesture": False,
        # Микрофон и камера плееру не нужны.
        "enable-media-stream": False,
        "enable-developer-extras": bool(os.environ.get("MYMUSIC_DEVTOOLS")),
    }


# ---------------------------------------------------------------------------
# диалоги JavaScript (confirm/alert/prompt)
# ---------------------------------------------------------------------------


def _ask_gtk3(stack: SimpleNamespace, parent, kind, dialog) -> tuple[bool, str]:
    Gtk = stack.Gtk
    message = dialog.get_message() or ""
    if kind == stack.WebKit.ScriptDialogType.ALERT:
        window = Gtk.MessageDialog(transient_for=parent, modal=True,
                                   message_type=Gtk.MessageType.INFO,
                                   buttons=Gtk.ButtonsType.OK, text=message)
        window.run()
        window.destroy()
        return True, ""

    if kind == stack.WebKit.ScriptDialogType.PROMPT:
        window = Gtk.Dialog(transient_for=parent, modal=True, title=APP_TITLE)
        window.add_buttons("Отмена", Gtk.ResponseType.CANCEL,
                           "OK", Gtk.ResponseType.OK)
        window.set_default_response(Gtk.ResponseType.OK)
        box = window.get_content_area()
        box.add(Gtk.Label(label=message, xalign=0))
        entry = Gtk.Entry()
        entry.set_text(dialog.prompt_get_default_text() or "")
        entry.set_activates_default(True)
        box.add(entry)
        window.show_all()
        response = window.run()
        text = entry.get_text()
        window.destroy()
        return response == Gtk.ResponseType.OK, text

    window = Gtk.MessageDialog(transient_for=parent, modal=True,
                               message_type=Gtk.MessageType.QUESTION,
                               buttons=Gtk.ButtonsType.OK_CANCEL, text=message)
    window.set_default_response(Gtk.ResponseType.OK)
    response = window.run()
    window.destroy()
    return response == Gtk.ResponseType.OK, ""


def _ask_gtk4(stack: SimpleNamespace, parent, kind, dialog) -> tuple[bool, str]:
    Gtk, GLib = stack.Gtk, stack.GLib
    if not hasattr(Gtk, "AlertDialog"):
        return False, ""
    message = dialog.get_message() or ""
    result = {"ok": False}
    alert = Gtk.AlertDialog()
    alert.set_message(message)
    if kind == stack.WebKit.ScriptDialogType.ALERT:
        alert.set_buttons(["OK"])
        cancel = -1
    else:
        alert.set_buttons(["Отмена", "OK"])
        alert.set_cancel_button(0)
        alert.set_default_button(1)
        cancel = 0

    loop = GLib.MainLoop()

    def finished(dialog_object, response) -> None:
        try:
            result["ok"] = dialog_object.choose_finish(response) != cancel
        except GLib.Error:
            result["ok"] = False
        loop.quit()

    alert.choose(parent, None, finished)
    loop.run()
    return result["ok"], ""


# ---------------------------------------------------------------------------
# запуск окна
# ---------------------------------------------------------------------------


def run(url: str, on_close=None, icon_source: Path | str | None = None,
        icon_name: str = ICON_NAME, profile_dir: Path | str | None = None,
        cache_dir: Path | str | None = None) -> int:
    stack = _stack()
    if stack is None:
        raise RuntimeError("не найдены GTK и WebKitGTK")
    Gtk, Gio, GLib, WebKit = (stack.Gtk, stack.Gio, stack.GLib,
                              stack.WebKit)

    GLib.set_prgname("mymusic")
    GLib.set_application_name(APP_TITLE)
    ensure_icon(icon_source, icon_name)
    try:
        Gtk.Window.set_default_icon_name(icon_name)
    except Exception:  # noqa: BLE001 — в GTK4 может быть уже удалено
        pass

    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    # Профиль WebKit (cookies, кеш, localStorage) держим отдельно от
    # скачанных треков, чтобы каталог данных оставался понятным.
    context = None
    if profile_dir:
        data_path = Path(profile_dir).expanduser()
        cache_path = Path(cache_dir).expanduser() if cache_dir else data_path / "cache"
        try:
            data_path.mkdir(parents=True, exist_ok=True)
            cache_path.mkdir(parents=True, exist_ok=True)
            manager = WebKit.WebsiteDataManager(
                base_data_directory=str(data_path),
                base_cache_directory=str(cache_path),
            )
            context = WebKit.WebContext.new_with_website_data_manager(manager)
        except Exception:  # noqa: BLE001 — без профиля окно всё равно работает
            context = None

    application = Gtk.Application(application_id=APP_ID,
                                  flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    windows: list = []
    main: dict[str, object] = {"window": None}

    def show(window) -> None:
        if stack.gtk == 3:
            window.show_all()
        window.present()

    def make_view(related=None):
        if related is not None:
            view = WebKit.WebView.new_with_related_view(related)
        elif context is not None:
            view = WebKit.WebView.new_with_context(context)
        else:
            view = WebKit.WebView()
        settings = view.get_settings()
        for key, value in _settings_properties().items():
            try:
                settings.set_property(key, value)
            except (TypeError, ValueError):
                pass
        view.connect("decide-policy", on_decide)
        view.connect("create", on_create)
        view.connect("permission-request", on_permission)
        view.connect("script-dialog", on_script_dialog)
        return view

    def make_window(content, title: str):
        window = Gtk.ApplicationWindow(application=application)
        window.set_title(title)
        window.set_default_size(1280, 840)
        window.set_size_request(860, 560)
        try:
            window.set_icon_name(icon_name)
        except Exception:  # noqa: BLE001
            pass
        if hasattr(window, "set_child"):
            window.set_child(content)
        else:
            window.add(content)
        window.connect("destroy", on_destroy)
        windows.append(window)
        return window

    def on_destroy(window) -> None:
        if window in windows:
            windows.remove(window)
        if main["window"] is window:
            main["window"] = None

    def on_create(view, action):
        try:
            uri = action.get_request().get_uri()
        except Exception:  # noqa: BLE001
            return None
        if uri and not uri.startswith(origin):
            _open_external(uri)
            return None
        child = make_view(view)
        window = make_window(child, f"{APP_TITLE} — настройки"
                             if "/settings" in (uri or "") else APP_TITLE)
        show(window)
        return child

    def on_decide(view, decision, decision_type):
        if decision_type != WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            return False
        try:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri()
            navigation = action.get_navigation_type()
        except Exception:  # noqa: BLE001
            return False
        if not uri or uri.startswith(origin) or uri.startswith(("about:", "data:")):
            return False
        if navigation == WebKit.NavigationType.LINK_CLICKED:
            _open_external(uri)
            return True
        return False

    def on_permission(view, request):
        try:
            request.deny()
        except Exception:  # noqa: BLE001
            pass
        return True

    def on_script_dialog(view, dialog):
        kind = dialog.get_dialog_type()
        parent = windows[-1] if windows else None
        try:
            if stack.gtk == 3:
                confirmed, text = _ask_gtk3(stack, parent, kind, dialog)
            else:
                confirmed, text = _ask_gtk4(stack, parent, kind, dialog)
        except Exception:  # noqa: BLE001 — лучше стандартное поведение
            return False
        if kind == WebKit.ScriptDialogType.PROMPT:
            dialog.prompt_set_text(text)
        elif kind in (WebKit.ScriptDialogType.CONFIRM,
                      WebKit.ScriptDialogType.BEFORE_UNLOAD_CONFIRM):
            dialog.confirm_set_confirmed(confirmed)
        return True

    def activate(app) -> None:
        if main["window"] is not None:
            main["window"].present()
            return
        view = make_view()
        window = make_window(view, APP_TITLE)
        main["window"] = window
        show(window)
        view.load_uri(url)

    application.connect("activate", activate)
    try:
        return int(application.run([]) or 0)
    finally:
        if on_close is not None:
            try:
                on_close()
            except Exception:  # noqa: BLE001
                pass


def activate_existing() -> bool:
    """Показать окно уже запущенного экземпляра (если он есть).

    Важно не создавать здесь Gtk.Application: даже неудачная попытка
    register() оставляет в этом процессе экспортированный D-Bus-путь
    ``/io/github/mymusic/MyMusic``. После этого следующий вызов run()
    не может зарегистрировать своё приложение, и окно не открывается.
    Поэтому проверяем владельца имени через обычный Gio.DBusConnection.
    """
    stack = _stack()
    if stack is None:
        return False
    Gio, GLib = stack.Gio, stack.GLib
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        owner_result = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetNameOwner",
            GLib.Variant("(s)", (APP_ID,)),
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
        owner = owner_result.unpack()[0]
        if not owner:
            return False
        object_path = "/" + APP_ID.replace(".", "/")
        bus.call_sync(
            owner,
            object_path,
            "org.gtk.Application",
            "Activate",
            GLib.Variant("(a{sv})", ({},)),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return True
    except Exception:  # noqa: BLE001 — нет окна или нет сессионного D-Bus
        return False
