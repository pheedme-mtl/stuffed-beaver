import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib, Pango

import os
import re
import logging
import threading
import tempfile

logger = logging.getLogger(__name__)

_TEXT_EXTENSIONS = {
    '.txt', '.md', '.rst', '.py', '.js', '.ts', '.html', '.htm', '.css',
    '.json', '.xml', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf',
    '.sh', '.bash', '.zsh', '.fish', '.bat', '.cmd', '.ps1',
    '.c', '.h', '.cpp', '.hpp', '.cc', '.cxx', '.java', '.kt', '.scala',
    '.rs', '.go', '.rb', '.pl', '.pm', '.lua', '.sql', '.zig', '.ex', '.exs',
    '.php', '.asp', '.aspx', '.jsp', '.twig', '.tpl',
    '.csv', '.tsv', '.log', '.env', '.gitignore', '.dockerignore',
    '.cfg', '.properties', '.gradle', '.makefile', '.cmake',
    '.srt', '.vtt', '.sub', '.nfo', '.diz',
    '.tex', '.bib', '.sty', '.cls',
    '.diff', '.patch',
    '.sqlite', '.db',
    '.sln', '.csproj', '.vcxproj',
    '.ini', '.reg',
}

_BINARY_EXTENSIONS = {
    '.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.zst',
    '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.ico', '.webp', '.tiff',
    '.mp3', '.mp4', '.avi', '.mkv', '.mov', '.wav', '.flac', '.ogg',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
    '.exe', '.dll', '.so', '.dylib', '.o', '.obj',
    '.iso', '.vhd', '.vmdk', '.qcow2',
    '.ttf', '.otf', '.woff', '.woff2', '.eot',
    '.pyc', '.pyo', '.pyd',
}

_TEXT_EXTENSIONS_TUPLE = tuple(_TEXT_EXTENSIONS)


def _is_text_file(name):
    name_lower = name.lower()
    if name_lower.endswith(_TEXT_EXTENSIONS_TUPLE):
        return True
    ext = os.path.splitext(name_lower)[1]
    if not ext or ext in _BINARY_EXTENSIONS:
        return False
    return True


def _search_in_data(data, term, case_sensitive):
    if isinstance(data, bytes):
        try:
            text = data.decode('utf-8', errors='replace')
        except Exception:
            return []
    else:
        text = data
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = re.escape(term)
    results = []
    for i, line in enumerate(text.split('\n'), 1):
        if re.search(pattern, line, flags):
            snippet = line.strip()[:120]
            results.append((i, snippet))
    return results


class SearchDialog(Gtk.Dialog):
    def __init__(self, parent, archive_path, entries, password=None):
        super().__init__(
            title="Search in Archive",
            transient_for=parent,
            modal=True,
            destroy_with_parent=True,
        )
        self.set_default_size(700, 500)
        self._parent = parent
        self._archive_path = archive_path
        self._all_entries = entries
        self._password = password
        self._cancel_flag = threading.Event()

        vbox = self.get_content_area()
        vbox.set_spacing(6)
        vbox.set_margin_start(10)
        vbox.set_margin_end(10)
        vbox.set_margin_top(10)
        vbox.set_margin_bottom(10)

        search_hbox = Gtk.HBox(spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Search file contents...")
        self.search_entry.set_width_chars(40)
        self.search_entry.connect("activate", self._on_search)
        search_hbox.pack_start(self.search_entry, False, False, 0)

        self.search_btn = Gtk.Button(label="Search")
        self.search_btn.connect("clicked", self._on_search)
        search_hbox.pack_start(self.search_btn, False, False, 0)

        self.case_cb = Gtk.CheckButton(label="Aa")
        self.case_cb.set_tooltip_text("Case sensitive")
        search_hbox.pack_start(self.case_cb, False, False, 0)

        vbox.pack_start(search_hbox, False, False, 0)

        self.result_store = Gtk.ListStore(str, str, str)
        self.result_view = Gtk.TreeView(model=self.result_store)
        cols = [
            ("File", 0, 300),
            ("Line", 1, 60),
            ("Match", 2, 280),
        ]
        for title, col_idx, width in cols:
            renderer = Gtk.CellRendererText()
            renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
            col = Gtk.TreeViewColumn(title, renderer, text=col_idx)
            col.set_resizable(True)
            col.set_min_width(width)
            self.result_view.append_column(col)

        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(self.result_view)
        vbox.pack_start(sw, True, True, 0)

        self.status_label = Gtk.Label(label="Enter a search term and press Search")
        self.status_label.set_xalign(0)
        vbox.pack_start(self.status_label, False, False, 0)

        self.add_button(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE)
        self.show_all()

    def _on_search(self, widget=None):
        term = self.search_entry.get_text().strip()
        if not term:
            return
        self._cancel_flag.clear()
        self.result_store.clear()
        self.status_label.set_text("Searching...")
        self.search_btn.set_sensitive(False)
        case_sensitive = self.case_cb.get_active()

        def do_search():
            try:
                from archiver import get_archive_for_path
                arc = get_archive_for_path(self._archive_path, password=self._password)
                arc.open()
                entries = self._all_entries or arc.list_contents()
                total = len(entries)
                match_count = 0
                scanned = 0

                for i, entry in enumerate(entries):
                    if self._cancel_flag.is_set():
                        break
                    if entry.is_dir:
                        scanned += 1
                        GLib.idle_add(self.status_label.set_text,
                                      f"Skipping directory: {entry.name} ({scanned}/{total})")
                        continue

                    if not _is_text_file(entry.name):
                        scanned += 1
                        continue

                    GLib.idle_add(self.status_label.set_text,
                                  f"Searching: {entry.name} ({scanned}/{total})")

                    tmpdir = None
                    try:
                        tmpdir = tempfile.mkdtemp()
                        arc.extract(members=[entry.name], dest=tmpdir)
                        extracted = os.path.join(tmpdir, entry.name)
                        if os.path.isfile(extracted):
                            with open(extracted, 'rb') as f:
                                data = f.read()
                            limit = 1024 * 1024
                            if len(data) > limit:
                                data = data[:limit]
                            results = _search_in_data(data, term, case_sensitive)
                            for line_no, snippet in results:
                                match_count += 1
                                GLib.idle_add(self.result_store.append,
                                              [entry.name, str(line_no), snippet])
                    except Exception as e:
                        logger.debug(f"Search failed for {entry.name}: {e}")
                    finally:
                        if tmpdir:
                            import shutil
                            shutil.rmtree(tmpdir, ignore_errors=True)
                    scanned += 1
                    if scanned % 5 == 0:
                        GLib.idle_add(self.status_label.set_text,
                                      f"Searched {scanned}/{total} files, {match_count} match(es)")

                arc.close()
                if self._cancel_flag.is_set():
                    GLib.idle_add(self.status_label.set_text,
                                  f"Cancelled. {match_count} match(es) found in {scanned} files")
                else:
                    GLib.idle_add(self.status_label.set_text,
                                  f"Done. {match_count} match(es) found in {scanned} files")
            except Exception as e:
                logger.error(f"Search failed: {e}")
                GLib.idle_add(self.status_label.set_text, f"Error: {e}")
            finally:
                GLib.idle_add(self.search_btn.set_sensitive, True)

        self._search_thread = threading.Thread(target=do_search, daemon=True)
        self._search_thread.start()
