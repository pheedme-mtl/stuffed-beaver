#!/usr/bin/env python3

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GObject, GLib, Pango, Gdk

import os
import sys
import json
import logging
import argparse
import threading
import time
import signal
import mimetypes
import shutil
import tempfile
import subprocess
import traceback
import zipfile
import tarfile
from datetime import datetime
import urllib.parse

logger = logging.getLogger(__name__)

from archiver import (
    get_archive_for_path, create_archive, ArchiveEntry, ArchiveOptions,
    COMPRESSION_LEVELS, COMPRESSION_NAMES, ENCRYPTION_METHODS, HAS_PATOOL
)
from formats import ARCHIVE_FORMATS, FORMAT_BY_EXT, identify_archive, get_filter_string, format_extensions_display, get_extensions_list
from progress import ProgressBarGroup
from deps import ensure_tool

import archivemount
from archivemount import mount_archive, unmount_archive, get_mount_for_archive, get_active_mounts, unmount_all, install_fusepy, cleanup_orphans
from batchconvert import BatchConvertDialog, run_batch_convert, run_batch_convert_damm
from archivesearch import SearchDialog

ZIP_METHOD_NAMES = {0: "Stored", 8: "Deflated", 12: "BZip2", 14: "LZMA"}

IS_WINDOWS = (sys.platform == 'win32')


class ProgressMonitor:
    def __init__(self, progress_group, num_tasks=1):
        self.pg = progress_group
        self.num_tasks = num_tasks
        self.start_time = time.time()
        self.bytes_processed = 0
        self._lock = threading.Lock()

    def update_overall(self, current, total, message=""):
        self.pg.update_overall(current, total, message)
        elapsed = time.time() - self.start_time
        if elapsed > 0:
            self.pg.update_speed(self.bytes_processed / elapsed if elapsed > 0 else 0)
            if current > 0 and total > 0:
                remaining = (total - current) * (elapsed / current)
                self.pg.update_eta(remaining)

    def update_task(self, task_idx, current, total, message=""):
        self.pg.update_task(task_idx, current, total, message)

    def mark_complete(self, task_idx, success=True, message=""):
        self.pg.mark_complete(task_idx, success, message)

    def mark_all_complete(self, success=True):
        for i in range(self.num_tasks):
            self.pg.mark_complete(i, success)


class ArchiveManager(Gtk.Window):
    def __init__(self):
        super().__init__(title="Stuffed Beaver - Archive Manager")
        self.set_default_size(960, 680)
        self.set_border_width(0)
        self.set_position(Gtk.WindowPosition.CENTER)

        self.current_archive = None
        self.archive_path = None
        self.archive_entries = []
        self.mode = "standard"
        self.clipboard = None

        self.settings_dir = os.path.expanduser("~/.config/arcman")
        self.settings_file = os.path.join(self.settings_dir, "settings.json")
        self._last_create_options = None
        self._last_format_ext = None
        self._pending_archive = False
        self._pending_files = []
        self._pending_options = None
        self._archive_password = None

        self._spinner_chars = ['-', '\\', '|', '/']
        self._spinner_idx = 0
        self._spinner_id = None
        self._drive_light_on = False
        self._memory_timer_id = None
        self._recompress_pending = False
        self._deletions_pending = False
        self._pending_deletions = set()
        self._mount_point = None
        self._dise_temp_dir = None
        self._rebuild_pending = False
        self._dise_dest_dir = None
        self._active_subprocess_pids = set()
        self._active_subprocess_lock = threading.Lock()

        self._load_settings()

        cleanup_orphans()

        self._init_ui()
        self._connect_signals()
        self._setup_drag_drop()

        screen = self.get_screen()
        try:
            css = b"""
            .arcman-toolbar { padding: 4px; background: #2d2d2d; }
            .arcman-status { padding: 2px 8px; font-size: 9pt; }
            .arcman-filelist row { min-height: 24px; }
            .arcman-big-button { padding: 12px 24px; font-size: 12pt; }
            .wizard-page { padding: 24px; }
            """
            provider = Gtk.CssProvider()
            provider.load_from_data(css)
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        except Exception:
            pass

    def _init_ui(self):
        self.vbox = Gtk.VBox(spacing=0)

        self._build_menubar()
        self._build_toolbar()
        self._build_mode_switcher()
        self._build_progress_area()
        self._build_statusbar()

        self.add(self.vbox)

    def _settings_path(self):
        return self.settings_file

    def _load_settings(self):
        try:
            if os.path.exists(self.settings_file):
                with open(self.settings_file) as f:
                    data = json.load(f)
                self._last_format_ext = data.get('last_format_ext', '.zip')
                opts_dict = data.get('last_options', {})
                if opts_dict:
                    self._last_create_options = ArchiveOptions.from_dict(opts_dict)
                geom = data.get('window_geometry', {})
                w = geom.get('width')
                h = geom.get('height')
                if w and h:
                    self.set_default_size(w, h)
                if geom.get('maximized'):
                    self.maximize()
            else:
                self._last_format_ext = '.zip'
        except Exception:
            self._last_format_ext = '.zip'

    def _save_settings(self):
        try:
            os.makedirs(self.settings_dir, exist_ok=True)
            data = {'last_format_ext': self._last_format_ext or '.zip'}
            if self._last_create_options:
                data['last_options'] = {
                    'compression_level': self._last_create_options.compression_level,
                    'password': self._last_create_options.password or '',
                    'encryption_method': self._last_create_options.encryption_method,
                    'encrypt_filenames': self._last_create_options.encrypt_filenames,
                    'solid': self._last_create_options.solid,
                    'split_volumes': self._last_create_options.split_volumes,
                    'volume_size': self._last_create_options.volume_size,
                    'volume_unit': self._last_create_options.volume_unit,
                    'recovery_record': self._last_create_options.recovery_record,
                    'recovery_record_pct': self._last_create_options.recovery_record_pct,
                }
            maximized = self.get_window() and (self.get_window().get_state() & Gdk.WindowState.MAXIMIZED)
            rect = self.get_allocation()
            data['window_geometry'] = {
                'width': rect.width,
                'height': rect.height,
                'maximized': bool(maximized),
            }
            with open(self.settings_file, 'w') as f:
                json.dump(data, f)
        except Exception:
            pass

    def _build_menubar(self):
        mb = Gtk.MenuBar()

        file_menu = Gtk.Menu()
        file_items = [
            ("Open Archive", self.on_open_archive, "<Ctrl>O"),
            ("New Archive", self.on_new_archive, "<Ctrl>N"),
            (None, None, None),
            ("Create Options...", self._on_create_options_menu, None),
            (None, None, None),
            ("Close Archive", self.on_close_archive, "<Ctrl>W"),
            (None, None, None),
            ("Quit", self.on_quit, "<Ctrl>Q"),
        ]
        for label, cb, accel in file_items:
            if label is None:
                file_menu.append(Gtk.SeparatorMenuItem())
                continue
            item = Gtk.MenuItem.new_with_mnemonic(label)
            if cb:
                item.connect("activate", cb)
            if accel:
                item.set_accel_path(f"<StuffedBeaver>/File/{label}")
            file_menu.append(item)
        file_mi = Gtk.MenuItem.new_with_mnemonic("_File")
        file_mi.set_submenu(file_menu)
        mb.append(file_mi)

        op_menu = Gtk.Menu()
        op_items = [
            ("Extract Here", self.on_extract, "<Ctrl>E"),
            ("Extract To...", self.on_extract_to, "<Ctrl><Shift>E"),
            ("Test Archive", self.on_test, "<Ctrl>T"),
            (None, None, None),
            ("Search in Archive...", self.on_search_archive, "<Ctrl>F"),
            (None, None, None),
            ("Add Files...", self.on_add_files, "<Ctrl>A"),
            ("Delete Files", self.on_delete_files, "Delete"),
            (None, None, None),
            ("Mount Archive", self.on_mount_archive, None),
            ("Unmount Archive", self.on_unmount_archive, None),
            (None, None, None),
            ("Install DEB Package", self.on_install_deb, None),
            (None, None, None),
            ("Convert This Archive...", self.on_convert_this_archive, None),
            ("Batch Format Conversion...", self.on_batch_convert, None),
            (None, None, None),
            ("Archive Properties...", self.on_archive_properties, None),
            ("Archive Info", self.on_archive_info, "<Ctrl>I"),
        ]
        for label, cb, accel in op_items:
            if label is None:
                op_menu.append(Gtk.SeparatorMenuItem())
                continue
            if IS_WINDOWS and label in ("Mount Archive", "Unmount Archive", "Install DEB Package"):
                continue
            item = Gtk.MenuItem.new_with_mnemonic(label)
            if cb:
                item.connect("activate", cb)
            if accel:
                item.set_accel_path(f"<StuffedBeaver>/Op/{label}")
            op_menu.append(item)
        op_mi = Gtk.MenuItem.new_with_mnemonic("_Operations")
        op_mi.set_submenu(op_menu)
        mb.append(op_mi)

        view_menu = Gtk.Menu()
        view_items = [
            ("Standard Mode", self.on_mode_standard, None),
            ("Wizard Mode", self.on_mode_wizard, None),
            (None, None, None),
            ("Show Hidden", None, None),
            ("Sort by Name", None, None),
        ]
        for label, cb, accel in view_items:
            if label is None:
                view_menu.append(Gtk.SeparatorMenuItem())
                continue
            item = Gtk.MenuItem.new_with_mnemonic(label)
            if cb:
                item.connect("activate", cb)
            if accel:
                item.set_accel_path(f"<StuffedBeaver>/View/{label}")
            view_menu.append(item)
        view_mi = Gtk.MenuItem.new_with_mnemonic("_View")
        view_mi.set_submenu(view_menu)
        mb.append(view_mi)

        help_menu = Gtk.Menu()
        help_items = [
            ("About Stuffed Beaver", self.on_about, None),
            ("Supported Formats", self.on_formats, None),
        ]
        for label, cb, accel in help_items:
            item = Gtk.MenuItem.new_with_mnemonic(label)
            if cb:
                item.connect("activate", cb)
            help_menu.append(item)
        help_mi = Gtk.MenuItem.new_with_mnemonic("_Help")
        help_mi.set_submenu(help_menu)
        mb.append(help_mi)

        self.vbox.pack_start(mb, False, False, 0)

    def _build_toolbar(self):
        toolbar = Gtk.Toolbar()
        toolbar.set_style(Gtk.ToolbarStyle.BOTH)
        toolbar.set_icon_size(Gtk.IconSize.LARGE_TOOLBAR)
        toolbar.get_style_context().add_class("arcman-toolbar")

        def add_toolbtn(icon, label, tooltip, cb):
            btn = Gtk.ToolButton.new()
            btn.set_icon_name(icon)
            btn.set_label(label)
            btn.set_tooltip_text(tooltip)
            btn.set_is_important(True)
            if cb:
                btn.connect("clicked", cb)
            toolbar.insert(btn, -1)
            return btn

        self.btn_open = add_toolbtn("document-open", "Open", "Open archive", self.on_open_archive)
        self.btn_new = add_toolbtn("document-new", "New", "New archive", self.on_new_archive)

        toolbar.insert(Gtk.SeparatorToolItem(), -1)

        self.btn_extract = add_toolbtn("archive-extract", "Extract", "Extract archive", self.on_extract)
        self.btn_test = add_toolbtn("emblem-ok", "Test", "Test archive integrity", self.on_test)
        self.btn_repair = add_toolbtn("system-run", "Repair", "Repair archive using recovery records", self.on_repair)

        toolbar.insert(Gtk.SeparatorToolItem(), -1)

        self.btn_add = add_toolbtn("list-add", "Add", "Add files to archive", self.on_add_files)
        self.btn_add_folder = add_toolbtn("list-add", "Add Folder", "Add folder contents to archive", self.on_add_folder)
        self.btn_del = add_toolbtn("list-remove", "Delete", "Delete selected files", self.on_delete_files)
        self.btn_commit = add_toolbtn("document-save", "Commit", "Create archive with queued files", self.on_commit)
        self.btn_commit.set_sensitive(False)

        toolbar.insert(Gtk.SeparatorToolItem(), -1)

        self.btn_search = add_toolbtn("edit-find", "Search", "Search file contents in archive (Ctrl+F)", self.on_search_archive)
        self.btn_mount = add_toolbtn("drive-harddisk", "Mount", "Mount archive as virtual folder", self.on_mount_archive)
        self.btn_unmount = add_toolbtn("drive-harddisk", "Unmount", "Unmount archive", self.on_unmount_archive)
        self.btn_unmount.set_sensitive(False)
        if IS_WINDOWS:
            self.btn_mount.set_no_show_all(True)
            self.btn_unmount.set_no_show_all(True)
        self.btn_convert = add_toolbtn("document-save-as", "Convert", "Convert current archive to another format", self.on_convert_this_archive)
        self.btn_batch_convert = add_toolbtn("document-save-as", "Batch Convert", "Batch format conversion (multiple archives)", self.on_batch_convert)

        self.btn_install_deb = add_toolbtn("system-run", "Install DEB", "Install .deb package on this system", self.on_install_deb)
        self.btn_install_deb.set_sensitive(False)
        if IS_WINDOWS:
            self.btn_install_deb.set_no_show_all(True)

        toolbar.insert(Gtk.SeparatorToolItem(), -1)

        self.btn_options = add_toolbtn("document-properties", "Options", "Configure create archive options", self._on_create_options_menu)
        self.btn_wizard = add_toolbtn("preferences-system", "Wizard", "Switch to Wizard mode", self.on_mode_wizard)

        self.vbox.pack_start(toolbar, False, False, 0)
        self.toolbar = toolbar

    def _build_mode_switcher(self):
        hbox = Gtk.HBox(spacing=0)
        self.mode_notebook = Gtk.Notebook()
        self.mode_notebook.set_show_tabs(False)
        self.mode_notebook.set_show_border(False)

        self.standard_page = Gtk.VBox(spacing=0)
        self.wizard_page = Gtk.VBox(spacing=0)

        self.mode_notebook.append_page(self.standard_page, Gtk.Label(label="Standard"))
        self.mode_notebook.append_page(self.wizard_page, Gtk.Label(label="Wizard"))

        hbox.pack_start(self.mode_notebook, True, True, 0)
        self.vbox.pack_start(hbox, True, True, 0)

        self._build_standard_page()
        self._build_wizard_page()

    def _build_standard_page(self):
        paned = Gtk.VPaned()
        paned.set_position(460)
        self.standard_page.pack_start(paned, True, True, 0)

        self._build_archive_list(paned)
        self._build_file_details(paned)

    def _build_archive_list(self, parent):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_shadow_type(Gtk.ShadowType.ETCHED_IN)

        self.file_store = Gtk.ListStore(
            GObject.TYPE_STRING,
            GObject.TYPE_STRING,
            GObject.TYPE_STRING,
            GObject.TYPE_STRING,
            GObject.TYPE_STRING,
            GObject.TYPE_STRING,
            GObject.TYPE_STRING,
            GObject.TYPE_BOOLEAN,
        )

        self.file_view = Gtk.TreeView(model=self.file_store)
        self.file_view.set_search_column(0)

        columns = [
            ("Name", 0, 250),
            ("Size", 1, 80),
            ("Packed", 2, 80),
            ("Ratio", 3, 60),
            ("Modified", 4, 140),
            ("Method", 5, 80),
            ("CRC", 6, 80),
        ]
        for title, col_idx, width in columns:
            renderer = Gtk.CellRendererText()
            if col_idx == 0:
                renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
            col = Gtk.TreeViewColumn(title, renderer, text=col_idx)
            col.set_resizable(True)
            col.set_min_width(width)
            col.set_sort_column_id(col_idx)
            self.file_view.append_column(col)

        self.file_view.connect("row-activated", self.on_file_activated)
        self.file_view.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)

        sw.add(self.file_view)
        parent.pack1(sw, True, True)

    def _build_file_details(self, parent):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(100)

        self.detail_buffer = Gtk.TextBuffer()
        self.detail_view = Gtk.TextView.new_with_buffer(self.detail_buffer)
        self.detail_view.set_editable(False)
        self.detail_view.set_cursor_visible(False)
        self.detail_view.set_wrap_mode(Gtk.WrapMode.WORD)
        self.detail_view.set_margin_start(8)
        self.detail_view.set_margin_end(8)
        self.detail_view.set_margin_top(4)
        self.detail_view.set_margin_bottom(4)

        sw.add(self.detail_view)
        parent.pack2(sw, False, True)

    def _build_progress_area(self):
        self.progress_group = ProgressBarGroup(max_bars=2)
        self.progress_group.connect("all-complete", self.on_all_complete)

        self.progress_revealer = Gtk.Revealer()
        self.progress_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.progress_revealer.set_transition_duration(200)
        self.progress_revealer.add(self.progress_group)
        self.progress_revealer.set_reveal_child(False)
        self.vbox.pack_start(self.progress_revealer, False, False, 0)

        self.progress_window = Gtk.Window(
            title="Stuffed Beaver - Progress",
            type_hint=Gdk.WindowTypeHint.UTILITY,
            transient_for=self,
            destroy_with_parent=True,
        )
        self.progress_window.set_default_size(520, 220)
        self.progress_window.set_resizable(True)
        self.progress_window.connect("delete-event", self._on_progress_window_close)

        self.progress_group.connect("detach-clicked", self._on_detach_progress)
        self._progress_detached = False

    def _build_statusbar(self):
        hbox = Gtk.HBox()
        self.statusbar = Gtk.Statusbar()
        self.statusbar.get_style_context().add_class("arcman-status")
        self.status_ctx = self.statusbar.get_context_id("status")
        self.statusbar.push(self.status_ctx, "Ready")
        hbox.pack_start(self.statusbar, True, True, 0)

        self.progress_btn = Gtk.ToggleButton(label="Progress")
        self.progress_btn.set_no_show_all(True)
        self.progress_btn.set_visible(False)
        self.progress_btn.connect("toggled", self._on_toggle_progress)
        hbox.pack_start(self.progress_btn, False, False, 0)

        self.dise_cb = Gtk.CheckButton(label="DISE")
        self.dise_cb.set_tooltip_text("Drive Intelligent Space Estimation — warn if insufficient disk space")
        self.dise_cb.set_margin_start(8)
        self.dise_cb.set_margin_end(4)
        hbox.pack_start(self.dise_cb, False, False, 0)

        self.damm_cb = Gtk.CheckButton(label="DAMM")
        self.damm_cb.set_tooltip_text("Distributed Asynchronous Multi-core Manager — parallel processing across all CPU cores")
        self.damm_cb.set_margin_start(8)
        self.damm_cb.set_margin_end(4)
        self.damm_cb.connect("toggled", self._on_damm_toggled)
        hbox.pack_start(self.damm_cb, False, False, 0)

        self.damm_warning = Gtk.Label()
        self.damm_warning.set_margin_start(2)
        self.damm_warning.set_margin_end(4)
        self.damm_warning.set_no_show_all(True)
        self.damm_warning.set_visible(False)
        hbox.pack_start(self.damm_warning, False, False, 0)

        self.memory_label = Gtk.Label(label="")
        self.memory_label.set_margin_start(8)
        self.memory_label.set_margin_end(4)
        self.memory_label.set_xalign(1)
        hbox.pack_start(self.memory_label, False, False, 0)

        self.drive_light = Gtk.Label(label="\u25cf")
        self.drive_light.set_margin_start(2)
        self.drive_light.set_margin_end(2)
        hbox.pack_start(self.drive_light, False, False, 0)

        self.spinner_label = Gtk.Label(label="")
        self.spinner_label.set_margin_start(4)
        self.spinner_label.set_margin_end(8)
        self.spinner_label.set_width_chars(1)
        hbox.pack_start(self.spinner_label, False, False, 0)
        self.vbox.pack_start(hbox, False, False, 0)

        self._start_memory_timer()

    def _build_wizard_page(self):
        self.wizard_notebook = Gtk.Notebook()
        self.wizard_notebook.set_show_tabs(False)
        self.wizard_notebook.set_show_border(False)

        pages = [
            ("Welcome", self._build_wizard_welcome),
            ("Operation", self._build_wizard_operation),
            ("Select Files", self._build_wizard_select),
            ("Options", self._build_wizard_options),
            ("Processing", self._build_wizard_processing),
            ("Complete", self._build_wizard_complete),
        ]

        self.wizard_pages = []
        for title, builder in pages:
            page = Gtk.VBox(spacing=12)
            page.get_style_context().add_class("wizard-page")
            header = Gtk.Label(label=f"<b>{title}</b>")
            header.set_use_markup(True)
            header.set_xalign(0)
            header.set_margin_bottom(8)
            page.pack_start(header, False, False, 0)
            content = Gtk.VBox(spacing=8)
            page.pack_start(content, True, True, 0)
            builder(content)
            self.wizard_pages.append(page)
            self.wizard_notebook.append_page(page, Gtk.Label(label=title))

        self.wizard_notebook.set_current_page(0)

        nav_hbox = Gtk.HBox(spacing=6)
        nav_hbox.set_margin_top(12)
        nav_hbox.set_margin_bottom(8)
        nav_hbox.set_margin_start(8)
        nav_hbox.set_margin_end(8)

        self.wiz_back = Gtk.Button(label="_Back", use_underline=True)
        self.wiz_back.connect("clicked", self.on_wizard_back)
        self.wiz_next = Gtk.Button(label="_Next", use_underline=True)
        self.wiz_next.connect("clicked", self.on_wizard_next)
        self.wiz_cancel = Gtk.Button(label="_Cancel", use_underline=True)
        self.wiz_cancel.connect("clicked", lambda w: self.on_mode_standard(None))

        nav_hbox.pack_start(self.wiz_cancel, False, False, 0)
        nav_hbox.pack_end(self.wiz_next, False, False, 0)
        nav_hbox.pack_end(self.wiz_back, False, False, 0)

        self.wizard_page.pack_start(self.wizard_notebook, True, True, 0)
        self.wizard_page.pack_start(nav_hbox, False, False, 0)

        self.wizard_data = {}

    def _build_wizard_welcome(self, content):
        lbl = Gtk.Label(label="Welcome to Stuffed Beaver Wizard Mode!\n\n"
                        "This wizard will guide you through common archive operations.\n\n"
                        "Choose an operation to get started.")
        lbl.set_line_wrap(True)
        lbl.set_xalign(0)
        content.pack_start(lbl, False, False, 0)

    def _build_wizard_operation(self, content):
        self.wiz_op_create = Gtk.RadioButton.new_with_label_from_widget(None, "Create Archive")
        self.wiz_op_extract = Gtk.RadioButton.new_with_label_from_widget(
            self.wiz_op_create, "Extract Archive")
        self.wiz_op_test = Gtk.RadioButton.new_with_label_from_widget(
            self.wiz_op_create, "Test Archive")
        self.wiz_op_repair = Gtk.RadioButton.new_with_label_from_widget(
            self.wiz_op_create, "Repair Archive (RAR only)")
        content.pack_start(self.wiz_op_create, False, False, 0)
        content.pack_start(self.wiz_op_extract, False, False, 0)
        content.pack_start(self.wiz_op_test, False, False, 0)
        content.pack_start(self.wiz_op_repair, False, False, 0)
        self.wiz_op_extract.set_active(True)

    def _build_wizard_select(self, content):
        hbox = Gtk.HBox(spacing=6)
        self.wiz_file_chooser = Gtk.FileChooserButton(
            title="Select archive or files",
            action=Gtk.FileChooserAction.OPEN
        )
        self.wiz_file_chooser.set_width_chars(50)
        wiz_browse = Gtk.Button(label="Browse...")
        wiz_browse.connect("clicked", self.on_wizard_browse)
        hbox.pack_start(self.wiz_file_chooser, True, True, 0)
        hbox.pack_start(wiz_browse, False, False, 0)
        content.pack_start(hbox, False, False, 0)

        self.wiz_files_list = Gtk.ListStore(GObject.TYPE_STRING, GObject.TYPE_STRING)
        self.wiz_files_view = Gtk.TreeView(model=self.wiz_files_list)
        renderer = Gtk.CellRendererText()
        col = Gtk.TreeViewColumn("Files to process", renderer, text=0)
        self.wiz_files_view.append_column(col)
        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(150)
        sw.add(self.wiz_files_view)
        content.pack_start(sw, True, True, 0)

        btn_hbox = Gtk.HBox(spacing=4)
        wiz_add = Gtk.Button(label="Add Files...")
        wiz_add.connect("clicked", self.on_wizard_add_files)
        wiz_add_folder = Gtk.Button(label="Add Folder...")
        wiz_add_folder.connect("clicked", self.on_wizard_add_folder)
        wiz_clear = Gtk.Button(label="Clear")
        wiz_clear.connect("clicked", lambda w: self.wiz_files_list.clear())
        btn_hbox.pack_start(wiz_add, False, False, 0)
        btn_hbox.pack_start(wiz_add_folder, False, False, 0)
        btn_hbox.pack_start(wiz_clear, False, False, 0)
        content.pack_start(btn_hbox, False, False, 0)

    def _build_wizard_options(self, content):
        notebook = Gtk.Notebook()

        page_general = Gtk.VBox(spacing=8)
        page_general.set_margin_start(8)
        page_general.set_margin_end(8)
        page_general.set_margin_top(8)
        page_general.set_margin_bottom(8)

        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(12)

        self.wiz_dest_chooser = Gtk.FileChooserButton(
            title="Destination folder",
            action=Gtk.FileChooserAction.SELECT_FOLDER
        )
        self.wiz_dest_chooser.set_current_folder(os.path.expanduser("~"))
        grid.attach(Gtk.Label(label="Destination:", xalign=0), 0, 0, 1, 1)
        grid.attach(self.wiz_dest_chooser, 1, 0, 2, 1)

        self.wiz_overwrite = Gtk.CheckButton(label="Overwrite existing files")
        self.wiz_overwrite.set_active(True)
        grid.attach(self.wiz_overwrite, 0, 1, 3, 1)

        self.wiz_recurse = Gtk.CheckButton(label="Recurse into subdirectories")
        self.wiz_recurse.set_active(True)
        grid.attach(self.wiz_recurse, 0, 2, 3, 1)

        page_general.pack_start(grid, False, False, 0)
        notebook.append_page(page_general, Gtk.Label(label="General"))

        self._wiz_page_compress = Gtk.VBox(spacing=8)
        self._wiz_page_compress.set_margin_start(8)
        self._wiz_page_compress.set_margin_end(8)
        self._wiz_page_compress.set_margin_top(8)
        self._wiz_page_compress.set_margin_bottom(8)

        cl_box = Gtk.VBox(spacing=4)
        cl_box.pack_start(Gtk.Label(label="Compression level:", xalign=0), False, False, 0)
        adj = Gtk.Adjustment(value=5, lower=0, upper=9, step_increment=1, page_increment=2)
        self.wiz_compression = Gtk.HScale(adjustment=adj)
        self.wiz_compression.set_digits(0)
        self.wiz_compression.set_value_pos(Gtk.PositionType.RIGHT)
        self.wiz_compression.set_size_request(250, -1)
        cl_box.pack_start(self.wiz_compression, False, False, 0)

        self.wiz_compression_label = Gtk.Label(label="Normal (level 5)")
        self.wiz_compression_label.set_xalign(0)
        self.wiz_compression.connect('value-changed', lambda s:
            self.wiz_compression_label.set_text(
                COMPRESSION_NAMES.get(int(s.get_value()), f"Level {int(s.get_value())}")
            )
        )
        cl_box.pack_start(self.wiz_compression_label, False, False, 0)

        self._wiz_page_compress.pack_start(cl_box, False, False, 0)
        notebook.append_page(self._wiz_page_compress, Gtk.Label(label="Compression"))

        self._wiz_page_security = Gtk.VBox(spacing=8)
        self._wiz_page_security.set_margin_start(8)
        self._wiz_page_security.set_margin_end(8)
        self._wiz_page_security.set_margin_top(8)
        self._wiz_page_security.set_margin_bottom(8)

        pw_box = Gtk.HBox(spacing=8)
        pw_box.pack_start(Gtk.Label(label="Password:"), False, False, 0)
        self.wiz_password = Gtk.Entry()
        self.wiz_password.set_visibility(False)
        self.wiz_password.set_placeholder_text("Leave blank for no encryption")
        pw_box.pack_start(self.wiz_password, True, True, 0)
        self._wiz_page_security.pack_start(pw_box, False, False, 0)

        pw_vis = Gtk.CheckButton(label="Show password")
        pw_vis.connect('toggled', lambda c: self.wiz_password.set_visibility(c.get_active()))
        self._wiz_page_security.pack_start(pw_vis, False, False, 0)

        self._wiz_meth_box = Gtk.HBox(spacing=8)
        self._wiz_meth_box.pack_start(Gtk.Label(label="Encryption:"), False, False, 0)
        self.wiz_encryption = Gtk.ComboBoxText()
        self.wiz_encryption.append_text("ZipCrypto (legacy)")
        self.wiz_encryption.append_text("AES-256 (strong)")
        self.wiz_encryption.set_active(1)
        self._wiz_meth_box.pack_start(self.wiz_encryption, True, True, 0)
        self._wiz_page_security.pack_start(self._wiz_meth_box, False, False, 0)

        notebook.append_page(self._wiz_page_security, Gtk.Label(label="Security"))

        self._wiz_page_advanced = Gtk.VBox(spacing=8)
        self._wiz_page_advanced.set_margin_start(8)
        self._wiz_page_advanced.set_margin_end(8)
        self._wiz_page_advanced.set_margin_top(8)
        self._wiz_page_advanced.set_margin_bottom(8)

        self.wiz_solid = Gtk.CheckButton(label="Solid archive (better compression for 7z/RAR)")
        self.wiz_solid.set_active(True)
        self._wiz_page_advanced.pack_start(self.wiz_solid, False, False, 0)

        self.wiz_rr = Gtk.CheckButton(label="Add recovery record (RAR only)")
        self.wiz_rr.set_active(False)
        self._wiz_page_advanced.pack_start(self.wiz_rr, False, False, 0)

        self._wiz_rr_hbox = Gtk.HBox(spacing=8)
        self._wiz_rr_hbox.set_sensitive(False)
        self.wiz_rr.connect('toggled', lambda c: self._wiz_rr_hbox.set_sensitive(c.get_active()))
        self._wiz_rr_hbox.pack_start(Gtk.Label(label="Recovery size:"), False, False, 0)
        rr_adj = Gtk.Adjustment(value=5, lower=1, upper=100, step_increment=1)
        self.wiz_rr_pct = Gtk.HScale(adjustment=rr_adj)
        self.wiz_rr_pct.set_digits(0)
        self.wiz_rr_pct.set_value_pos(Gtk.PositionType.RIGHT)
        self.wiz_rr_pct.set_size_request(120, -1)
        self._wiz_rr_hbox.pack_start(self.wiz_rr_pct, True, True, 0)
        self.wiz_rr_label = Gtk.Label(label="5%")
        self.wiz_rr_pct.connect('value-changed', lambda s: self.wiz_rr_label.set_text(f"{int(s.get_value())}%"))
        self._wiz_rr_hbox.pack_start(self.wiz_rr_label, False, False, 0)
        self._wiz_page_advanced.pack_start(self._wiz_rr_hbox, False, False, 0)

        self.wiz_split = Gtk.CheckButton(label="Split into volumes")
        self.wiz_split.set_active(False)
        self._wiz_page_advanced.pack_start(self.wiz_split, False, False, 0)

        self._wiz_vol_box = Gtk.HBox(spacing=8)
        self._wiz_vol_box.set_sensitive(False)
        self.wiz_split.connect('toggled', lambda c: self._wiz_vol_box.set_sensitive(c.get_active()))

        vol_adj = Gtk.Adjustment(value=10, lower=1, upper=65536, step_increment=1)
        self.wiz_vol_scale = Gtk.HScale(adjustment=vol_adj)
        self.wiz_vol_scale.set_digits(0)
        self.wiz_vol_scale.set_size_request(120, -1)
        self._wiz_vol_box.pack_start(self.wiz_vol_scale, True, True, 0)

        self.wiz_vol_spin = Gtk.SpinButton(adjustment=vol_adj)
        self.wiz_vol_spin.set_digits(0)
        self._wiz_vol_box.pack_start(self.wiz_vol_spin, False, False, 0)

        self.wiz_vol_unit = Gtk.ComboBoxText()
        self.wiz_vol_unit.append_text("B")
        self.wiz_vol_unit.append_text("KB")
        self.wiz_vol_unit.append_text("MB")
        self.wiz_vol_unit.append_text("GB")
        self.wiz_vol_unit.set_active(2)
        self._wiz_vol_box.pack_start(self.wiz_vol_unit, False, False, 0)

        self._wiz_page_advanced.pack_start(self._wiz_vol_box, False, False, 0)

        notebook.append_page(self._wiz_page_advanced, Gtk.Label(label="Advanced"))

        content.pack_start(notebook, True, True, 0)

    def _update_wizard_options_ghosting(self, ext=None):
        caps = self._get_format_capabilities(ext)
        self._wiz_page_compress.set_sensitive(caps['compression'])
        self._wiz_page_security.set_sensitive(caps['encryption'])
        self._wiz_meth_box.set_sensitive(len(caps['methods']) > 1)
        self.wiz_solid.set_sensitive(caps['solid'])
        self.wiz_rr.set_sensitive(caps['recovery_record'])
        if not caps['recovery_record']:
            self._wiz_rr_hbox.set_sensitive(False)
        self.wiz_split.set_sensitive(caps['split_volumes'])
        if not caps['split_volumes']:
            self._wiz_vol_box.set_sensitive(False)

    def _build_wizard_processing(self, content):
        self.wiz_progress = ProgressBarGroup(max_bars=2)
        self.wiz_progress.set_no_show_all(False)
        content.pack_start(self.wiz_progress, True, True, 0)

    def _build_wizard_complete(self, content):
        self.wiz_result_label = Gtk.Label(label="Operation complete!")
        self.wiz_result_label.set_xalign(0)
        self.wiz_result_label.set_line_wrap(True)
        content.pack_start(self.wiz_result_label, False, False, 0)

        self.wiz_result_detail = Gtk.Label(label="")
        self.wiz_result_detail.set_xalign(0)
        self.wiz_result_detail.set_line_wrap(True)
        content.pack_start(self.wiz_result_detail, False, False, 0)

    def _connect_signals(self):
        self.connect("delete-event", self.on_quit)

    def _setup_drag_drop(self):
        self._drag_in_progress = False
        targets = [Gtk.TargetEntry.new("text/uri-list", Gtk.TargetFlags.OTHER_APP, 0)]
        self.file_view.drag_dest_set(Gtk.DestDefaults.MOTION | Gtk.DestDefaults.HIGHLIGHT, targets, Gdk.DragAction.COPY)
        self.file_view.connect("drag_drop", self._on_file_view_drag_drop)
        self.file_view.connect("drag_data_received", self._on_drop_files_into_archive)
        self.file_view.connect("drag_motion", self._on_drag_motion)
        self.file_view.connect("drag_leave", self._on_drag_leave)
        self.file_view.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, targets, Gdk.DragAction.COPY)
        self.file_view.connect("drag_data_get", self._on_drag_files_from_archive)
        self.drag_dest_set(Gtk.DestDefaults.DROP, targets, Gdk.DragAction.COPY)
        self.connect("drag_data_received", self._on_drop_archive_to_open)

    def _on_drag_motion(self, widget, context, x, y, time):
        logger.debug(f"_on_drag_motion: x={x}, y={y}")
        self._drag_in_progress = True
        Gdk.drag_status(context, Gdk.DragAction.COPY, time)
        return True

    def _on_drag_leave(self, widget, context, time):
        logger.debug("_on_drag_leave")
        self._drag_in_progress = False

    def _on_file_view_drag_drop(self, widget, context, x, y, time):
        logger.debug(f"_on_file_view_drag_drop: x={x}, y={y}")
        target = Gdk.Atom.intern("text/uri-list", False)
        widget.drag_get_data(context, target, time)
        return True

    def _on_drop_files_into_archive(self, widget, context, x, y, data, info, time):
        try:
            self._on_drop_files_into_archive_impl(widget, context, x, y, data, info, time)
        except Exception as e:
            logger.error(f"_on_drop_files_into_archive failed: {e}", exc_info=True)
            context.finish(False, False, time)

    def _on_drop_files_into_archive_impl(self, widget, context, x, y, data, info, time):
        logger.debug(f"_on_drop_files_into_archive_impl: data.length={data.get_length()}")
        uris = data.get_uris()
        logger.debug(f"_on_drop_files_into_archive: get_uris={uris!r}")
        if not uris:
            raw = data.get_data()
            logger.debug(f"_on_drop_files_into_archive: get_data={raw!r}")
            if raw:
                text = raw.decode('utf-8', errors='replace')
                uris = [u.strip() for u in text.replace('\r\n', '\n').split('\n') if u.strip()]
        paths = []
        for uri in uris:
            parsed = urllib.parse.urlparse(uri)
            if parsed.scheme == 'file':
                paths.append(urllib.parse.unquote(parsed.path))
        if not paths:
            context.finish(False, False, time)
            return
        known_exts = get_extensions_list()
        if not self.archive_path and not self._pending_archive:
            archive_paths = [p for p in paths if os.path.isfile(p) and any(p.lower().endswith(e) for e in known_exts)]
            if archive_paths:
                self.load_archive(archive_paths[0])
                context.finish(True, False, time)
                return
            self._show_error("No archive", "Open or create an archive first")
            context.finish(False, False, time)
            return
        added = 0
        for path in paths:
            if not os.path.exists(path):
                continue
            if os.path.isdir(path):
                base = os.path.basename(path)
                for dirpath, dirnames, filenames in os.walk(path):
                    for fn in filenames:
                        full = os.path.join(dirpath, fn)
                        rel = os.path.join(base, os.path.relpath(full, path))
                        sz = self._safe_getsize(full)
                        if sz or os.path.exists(full):
                            self._pending_files.append((full, rel, sz, False))
                            added += 1
            else:
                sz = self._safe_getsize(path)
                if sz or os.path.exists(path):
                    self._pending_files.append((path, os.path.basename(path), sz, False))
                    added += 1
        if added:
            if not self._pending_archive and not self._rebuild_pending:
                self._rebuild_pending = True
            self._show_pending_ui()
            self._set_status(f"{len(self._pending_files)} files queued")
        context.finish(True, False, time)

    def _on_drag_files_from_archive(self, widget, context, data, info, time):
        sel = self.file_view.get_selection()
        model, rows = sel.get_selected_rows()
        if not rows:
            return
        uris = []
        if self._pending_files:
            pending_map = {}
            for fp, an, sz, d in self._pending_files:
                pending_map[an] = fp
            for row_ref in rows:
                name = model[row_ref][0]
                fp = pending_map.get(name)
                if fp and os.path.exists(fp):
                    uris.append('file://' + urllib.parse.quote(os.path.abspath(fp)))
        elif self.archive_entries and self.archive_path and os.path.exists(self.archive_path):
            tmpdir = tempfile.mkdtemp(prefix="arcman_drag_")
            names = [model[row][0] for row in rows]
            try:
                arc = get_archive_for_path(self.archive_path, password=self._archive_password)
                arc.open()
                arc.extract(members=names, dest=tmpdir)
                arc.close()
                for name in names:
                    extracted = os.path.join(tmpdir, name)
                    if os.path.exists(extracted):
                        uris.append('file://' + urllib.parse.quote(os.path.abspath(extracted)))
            except Exception as e:
                logger.error(f"Drag extract failed: {e}")
                shutil.rmtree(tmpdir, ignore_errors=True)
        if uris:
            data.set_uris(uris)

    def _on_drop_archive_to_open(self, widget, context, x, y, data, info, time):
        logger.debug(f"_on_drop_archive_to_open: data={data}, context={context}")
        if not data:
            context.finish(False, False, time)
            return
        uris = data.get_uris()
        logger.debug(f"_on_drop_archive_to_open: get_uris={uris!r}")
        if not uris:
            raw = data.get_data()
            logger.debug(f"_on_drop_archive_to_open: get_data={raw!r}")
            if raw:
                text = raw.decode('utf-8', errors='replace')
                uris = [u.strip() for u in text.replace('\r\n', '\n').split('\n') if u.strip()]
        exts = get_extensions_list()
        for uri in uris:
            parsed = urllib.parse.urlparse(uri)
            if parsed.scheme != 'file':
                continue
            path = urllib.parse.unquote(parsed.path)
            if not os.path.isfile(path):
                continue
            path_lower = path.lower()
            if any(path_lower.endswith(e) for e in exts):
                self.load_archive(path)
                break
        context.finish(True, False, time)

    def _set_status(self, text):
        self.statusbar.push(self.status_ctx, text)

    def _set_title_stuffing(self):
        self.set_title("Stuffing Beaver")

    def _set_title_unstuffing(self):
        self.set_title("UnStuffing Beaver")

    def _restore_title(self):
        if self.archive_path:
            name = os.path.basename(self.archive_path)
            if self._recompress_pending:
                self.set_title(f"Stuffed Beaver - {name} (recompress pending)")
            elif self._deletions_pending:
                self.set_title(f"Stuffed Beaver - {name} (delete pending)")
            elif self._rebuild_pending:
                self.set_title(f"Stuffed Beaver - {name} (add pending)")
            elif self._pending_archive:
                self.set_title(f"Stuffed Beaver - {name} (pending)")
            else:
                self.set_title(f"Stuffed Beaver - {name}")
        else:
            self.set_title("Stuffed Beaver - Archive Manager")

    def _estimate_extract_space(self, members=None):
        total = 0
        entries = members if members else self.archive_entries
        for entry in entries:
            total += entry.size
        return total

    def _estimate_commit_space(self):
        total = 0
        if self._recompress_pending or self._rebuild_pending:
            for entry in self.archive_entries:
                total += entry.size
        if self._pending_archive or self._pending_files:
            for fp, an, sz, d in self._pending_files:
                total += sz
        if self._deletions_pending:
            for entry in self.archive_entries:
                if entry.name not in self._pending_deletions:
                    total += entry.size
        return total

    def _dise_check(self, needed_bytes, dest_path, operation_label):
        if not self.dise_cb.get_active():
            return True
        try:
            usage = shutil.disk_usage(dest_path)
            needed = needed_bytes + (512 * 1024 * 1024)
            if usage.free >= needed:
                return True
            return self._show_dise_dialog(needed_bytes, usage.free, dest_path, operation_label)
        except Exception as e:
            logger.warning(f"DISE check failed: {e}")
            return True

    def _show_dise_dialog(self, needed_bytes, free_bytes, dest_path, operation_label):
        dialog = Gtk.Dialog(
            title="DISE - Insufficient Disk Space",
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
        )
        dialog.set_default_size(500, 300)
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button("Continue Anyway", Gtk.ResponseType.YES)
        ok_btn = dialog.add_button("Change & Continue", Gtk.ResponseType.OK)
        ok_btn.set_label("Change && Continue")

        vbox = dialog.get_content_area()
        vbox.set_spacing(8)
        vbox.set_margin_start(12)
        vbox.set_margin_end(12)
        vbox.set_margin_top(12)
        vbox.set_margin_bottom(12)

        def fmt(n):
            for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
                if n < 1024:
                    return f"{n:.1f} {unit}" if unit != 'B' else f"{n} B"
                n /= 1024
            return f"{n:.1f} PB"

        lbl = Gtk.Label(label=f"<b>DISE Warning</b>\n\n"
            f"Operation: {operation_label}\n"
            f"Estimated space needed: {fmt(needed_bytes)}\n"
            f"Available at destination: {fmt(free_bytes)}\n"
            f"Destination: {dest_path}\n\n"
            f"Choose an alternate temporary or destination directory below.",
            use_markup=True, xalign=0, wrap=True)
        vbox.pack_start(lbl, False, False, 0)

        frame = Gtk.Frame(label="Alternate Directories")
        frame_vbox = Gtk.VBox(spacing=6)
        frame_vbox.set_margin_start(8)
        frame_vbox.set_margin_end(8)
        frame_vbox.set_margin_top(8)
        frame_vbox.set_margin_bottom(8)

        tmp_hbox = Gtk.HBox(spacing=6)
        tmp_hbox.pack_start(Gtk.Label(label="Temp dir:", xalign=0), False, False, 0)
        self._dise_temp_chooser = Gtk.FileChooserButton(
            title="Temporary directory",
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        if self._dise_temp_dir:
            self._dise_temp_chooser.set_filename(self._dise_temp_dir)
        else:
            self._dise_temp_chooser.set_current_folder(os.path.dirname(dest_path) or "/tmp")
        tmp_hbox.pack_start(self._dise_temp_chooser, True, True, 0)
        frame_vbox.pack_start(tmp_hbox, False, False, 0)

        dest_hbox = Gtk.HBox(spacing=6)
        dest_hbox.pack_start(Gtk.Label(label="Dest dir:", xalign=0), False, False, 0)
        self._dise_dest_chooser = Gtk.FileChooserButton(
            title="Destination directory",
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        if self._dise_dest_dir:
            self._dise_dest_chooser.set_filename(self._dise_dest_dir)
        else:
            self._dise_dest_chooser.set_current_folder(dest_path)
        dest_hbox.pack_start(self._dise_dest_chooser, True, True, 0)
        frame_vbox.pack_start(dest_hbox, False, False, 0)

        frame.add(frame_vbox)
        vbox.pack_start(frame, False, False, 0)

        dialog.show_all()

        response = dialog.run()
        if response == Gtk.ResponseType.YES:
            self._dise_temp_dir = None
            self._dise_dest_dir = None
            dialog.destroy()
            return True
        elif response == Gtk.ResponseType.OK:
            self._dise_temp_dir = self._dise_temp_chooser.get_filename() or None
            self._dise_dest_dir = self._dise_dest_chooser.get_filename() or None
            dialog.destroy()
            return True
        else:
            dialog.destroy()
            return False

    def _dise_get_temp_dir(self):
        return self._dise_temp_dir or tempfile.gettempdir()

    def _dise_get_dest_dir(self, original_dest):
        return self._dise_dest_dir or original_dest

    def _start_spinner(self):
        if self._spinner_id is not None:
            return
        self._drive_light_set(True)
        def tick():
            self._spinner_idx = (self._spinner_idx + 1) % 4
            self.spinner_label.set_text(self._spinner_chars[self._spinner_idx])
            return True
        self._spinner_id = GLib.timeout_add(200, tick)

    def _stop_spinner(self):
        if self._spinner_id is not None:
            GLib.source_remove(self._spinner_id)
            self._spinner_id = None
        self.spinner_label.set_text("")
        self._drive_light_set(False)

    def _drive_light_set(self, active):
        if active:
            self.drive_light.set_markup('<span foreground="#0f0">\u25cf</span>')
        else:
            self.drive_light.set_markup('<span foreground="#444">\u25cf</span>')
        self._drive_light_on = active

    def _get_process_rss(self, pid):
        try:
            with open(f'/proc/{pid}/status') as f:
                for line in f:
                    if line.startswith('VmRSS:'):
                        return int(line.split()[1])
        except (IOError, ValueError):
            pass
        return 0

    def _update_memory(self):
        try:
            my_pid = os.getpid()
            prog_rss = self._get_process_rss(my_pid)
            child_rss = 0
            try:
                for p in os.listdir('/proc'):
                    if p.isdigit() and int(p) != my_pid:
                        rss = self._get_process_rss(int(p))
                        if rss:
                            try:
                                with open(f'/proc/{p}/status') as f:
                                    for line in f:
                                        if line.startswith('PPid:') and int(line.split()[1]) == my_pid:
                                            child_rss += rss
                                            break
                            except (IOError, ValueError):
                                pass
            except (IOError, OSError):
                pass
            total_kb = prog_rss + child_rss
            if total_kb >= 1024:
                text = f"Mem: {total_kb / 1024:.1f}M"
            else:
                text = f"Mem: {total_kb}K"
            self.memory_label.set_text(text)
        except (IOError, OSError, ValueError):
            self.memory_label.set_text("")
        return True

    def _on_toggle_progress(self, btn):
        if self._progress_detached:
            if btn.get_active():
                self.progress_window.show_all()
                self.progress_window.present()
            else:
                self.progress_window.hide()
        else:
            self.progress_revealer.set_reveal_child(btn.get_active())

    def _on_progress_window_close(self, *args):
        self._attach_progress()
        self.progress_btn.set_active(False)
        return True

    def _on_detach_progress(self, progress_group):
        if self._progress_detached:
            self._attach_progress()
        else:
            self._detach_progress()

    def _detach_progress(self):
        self.progress_revealer.set_reveal_child(False)
        self.progress_revealer.remove(self.progress_group)
        self.progress_window.add(self.progress_group)
        self.progress_window.show_all()
        self.progress_window.present()
        self.progress_group.set_detach_visible(True)
        self.progress_group.detach_btn.set_label("Attach")
        self._progress_detached = True

    def _attach_progress(self):
        self.progress_window.hide()
        self.progress_window.remove(self.progress_group)
        self.progress_revealer.add(self.progress_group)
        self.progress_revealer.set_reveal_child(True)
        self.progress_group.set_detach_visible(True)
        self.progress_group.detach_btn.set_label("Detach")
        self._progress_detached = False

    def _show_progress_window(self):
        self.progress_btn.show()
        if self._progress_detached:
            self.progress_window.show_all()
            self.progress_window.present()
        else:
            self.progress_revealer.set_reveal_child(True)
        self.progress_btn.set_active(True)

    def _hide_progress_window(self):
        if self._progress_detached:
            self.progress_window.hide()
        else:
            self.progress_revealer.set_reveal_child(False)
        self.progress_btn.set_active(False)

    def _start_memory_timer(self):
        self._update_memory()
        self._memory_timer_id = GLib.timeout_add(3000, self._update_memory)

    def _set_controls_sensitive(self, sensitive):
        for child in self.toolbar.get_children():
            if isinstance(child, Gtk.ToolItem) and not isinstance(child, Gtk.SeparatorToolItem):
                child.set_sensitive(sensitive)

    def _track_subprocess_pid(self, pid):
        with self._active_subprocess_lock:
            self._active_subprocess_pids.add(pid)

    def _untrack_subprocess_pid(self, pid):
        with self._active_subprocess_lock:
            self._active_subprocess_pids.discard(pid)

    def _kill_tracked_subprocesses(self):
        with self._active_subprocess_lock:
            pids = list(self._active_subprocess_pids)
            self._active_subprocess_pids.clear()
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except Exception as e:
                logger.warning(f"Failed to kill subprocess {pid}: {e}")

    def _safe_getsize(self, path):
        try:
            return os.path.getsize(path) if os.path.exists(path) else 0
        except OSError:
            return 0

    def _update_ui_state(self):
        has_archive = self.archive_path is not None and not self._pending_archive and not self._recompress_pending and not self._deletions_pending and not self._rebuild_pending
        is_pending = self._pending_archive
        is_recompress = self._recompress_pending
        is_deletions = self._deletions_pending
        is_rebuild = self._rebuild_pending
        is_deb = has_archive and self.archive_path.lower().endswith('.deb')

        self.btn_extract.set_sensitive(has_archive)
        self.btn_test.set_sensitive(has_archive)
        self.btn_repair.set_sensitive(has_archive)
        can_delete = has_archive and bool(self._get_archive_format_name(self.archive_path.lower())) if self.archive_path else False
        self.btn_del.set_sensitive(can_delete)
        self.btn_add.set_sensitive(has_archive or is_pending or is_rebuild)
        self.btn_add_folder.set_sensitive(has_archive or is_pending or is_rebuild)
        self.btn_search.set_sensitive(has_archive)
        self.btn_convert.set_sensitive(True)
        self.btn_mount.set_sensitive(has_archive and self._mount_point is None)
        self.btn_unmount.set_sensitive(self._mount_point is not None)
        self.btn_commit.set_sensitive(
            (is_pending and len(self._pending_files) > 0) or is_recompress or is_deletions
            or (is_rebuild and len(self._pending_files) > 0)
        )
        self.btn_install_deb.set_sensitive(is_deb)
        self.btn_install_deb.set_visible(is_deb)
        self._update_damm_warning()

    def _update_damm_warning(self):
        if not self.damm_cb.get_active():
            self.damm_warning.set_visible(False)
            return
        if not self.archive_path or self._pending_archive:
            self.damm_warning.set_visible(False)
            return
        try:
            arc = get_archive_for_path(self.archive_path)
            if arc.supports_multithreaded:
                self.damm_warning.set_visible(False)
            else:
                self.damm_warning.set_markup(
                    '<span foreground="orange">⚠ Single-threaded format</span>'
                )
                self.damm_warning.set_visible(True)
        except Exception:
            self.damm_warning.set_visible(False)

    def _on_damm_toggled(self, widget):
        self._update_damm_warning()

    def _show_pending_ui(self):
        self.file_store.clear()
        pending_size = sum(sz for _p, _a, sz, _d in self._pending_files)
        if self._rebuild_pending:
            self.detail_buffer.set_text(
                f"Add files to existing archive: {self.archive_path}\n"
                f"Files queued: {len(self._pending_files)}\n"
                f"Total size: {self._format_size(pending_size)}\n"
                "Use Add/Add Folder to queue more files, then Commit to rebuild."
            )
        else:
            self.detail_buffer.set_text(
                f"New archive (pending): {self.archive_path}\n"
                f"Files queued: {len(self._pending_files)}\n"
                f"Total size: {self._format_size(pending_size)}\n"
                "Use Add/Add Folder to queue files, then Commit to create."
            )
        for full_path, arcname, size, is_dir in self._pending_files:
            modified = self._format_time(os.path.getmtime(full_path)) if os.path.exists(full_path) else "-"
            self.file_store.append([arcname, self._format_size(size), "-", "-", modified, "Pending", "-", is_dir])
        name = os.path.basename(self.archive_path)
        if self._rebuild_pending:
            self.set_title(f"Stuffed Beaver - {name} (add pending)")
        else:
            self.set_title(f"Stuffed Beaver - {name} (pending)")
        self._update_ui_state()

    def _clear_pending(self):
        self._pending_archive = False
        self._pending_files = []
        self._pending_options = None
        self._recompress_pending = False
        self._deletions_pending = False
        self._pending_deletions = set()
        self._rebuild_pending = False
        self._update_ui_state()

    def _show_error(self, title, message):
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(message)
        dialog.run()
        dialog.destroy()

    def _show_info(self, title, message):
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(message)
        dialog.run()
        dialog.destroy()

    def _show_question(self, title, message):
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=title,
        )
        dialog.format_secondary_text(message)
        result = dialog.run()
        dialog.destroy()
        return result == Gtk.ResponseType.YES

    def _ensure_dependency(self, tool_name, description=None):
        if ensure_tool(tool_name):
            return True
        desc = description or tool_name
        confirmed = self._show_question(
            "Tool Required",
            f"The '{desc}' tool is required for this operation.\n\n"
            f"Install it now? (requires administrator privileges)"
        )
        if not confirmed:
            return False
        self._start_spinner()
        self._set_status(f"Installing {desc}...")
        self.progress_group.show_operation(
            f"Installing {desc}...", num_tasks=1,
            task_labels=["Installing dependency"],
        )
        self._show_progress_window()
        try:
            result = ensure_tool(tool_name)
        except Exception as e:
            result = False
            logger.error(f"ensure_tool({tool_name}) error: {e}")
        self._stop_spinner()
        self.progress_group.set_cancel_callback(None)
        if result:
            self.progress_group.mark_complete(0, True, f"{desc} installed")
            self._set_status(f"{desc} installed")
        else:
            self.progress_group.mark_complete(0, False, f"Failed to install {desc}")
            self._set_status(f"Failed to install {desc}")
            self._show_error("Installation Failed",
                f"Could not install {desc}.\n"
                f"Try manually: sudo apt-get install {tool_name}")
        return result

    def _get_format_capabilities(self, ext=None):
        ext = (ext or self._last_format_ext or '.zip').lower()
        fmt_info = FORMAT_BY_EXT.get(ext)

        if fmt_info:
            fmt_name = fmt_info[0]
            fmt_data = fmt_info[1]
        else:
            if ext in ('.7z', '.cb7'):
                fmt_name = '7Z'
            elif ext in ('.rar', '.cbr'):
                fmt_name = 'RAR'
            else:
                return {
                    'name': ext.upper(), 'compression': False, 'max_level': 9,
                    'encryption': False, 'methods': [],
                    'encrypt_filenames': False, 'solid': False,
                    'recovery_record': False, 'split_volumes': False,
                }

        if fmt_name == 'ZIP':
            return {
                'name': 'ZIP', 'compression': True, 'max_level': 9,
                'encryption': True, 'methods': ['zipcrypto', 'aes256'],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name in ('RAR', 'RAR5'):
            return {
                'name': 'RAR', 'compression': True, 'max_level': 5,
                'encryption': True, 'methods': ['aes256'],
                'encrypt_filenames': True, 'solid': True,
                'recovery_record': True, 'split_volumes': True,
            }
        if fmt_name == '7Z':
            return {
                'name': '7z', 'compression': True, 'max_level': 9,
                'encryption': True, 'methods': ['aes256'],
                'encrypt_filenames': True, 'solid': True,
                'recovery_record': False, 'split_volumes': True,
            }
        if fmt_name == 'WIM':
            return {
                'name': 'WIM', 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name == 'SQUASHFS':
            return {
                'name': 'SquashFS', 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name in ('TAR', 'TAR_GZ', 'TAR_BZ2', 'TAR_XZ', 'TAR_ZST'):
            return {
                'name': fmt_name.replace('_', '-'), 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name in ('CPIO', 'LZIP', 'ARJ'):
            return {
                'name': fmt_name, 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name in ('GZIP', 'BZIP2', 'XZ', 'COMPRESS'):
            return {
                'name': fmt_name, 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name == 'CAB':
            return {
                'name': 'CAB', 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        if fmt_name == 'ISO':
            return {
                'name': 'ISO', 'compression': False, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }

        can_create = fmt_data.get('can_create', False) if fmt_data else False
        if can_create:
            return {
                'name': fmt_name, 'compression': True, 'max_level': 9,
                'encryption': False, 'methods': [],
                'encrypt_filenames': False, 'solid': False,
                'recovery_record': False, 'split_volumes': False,
            }
        return {
            'name': fmt_name, 'compression': False, 'max_level': 9,
            'encryption': False, 'methods': [],
            'encrypt_filenames': False, 'solid': False,
            'recovery_record': False, 'split_volumes': False,
        }

    def _show_archive_options_dialog(self, title="Archive Options", current=None, ext=None, parent=None):
        logger.debug(f"_show_archive_options_dialog: title={title!r}, ext={ext!r}, parent={parent}")
        try:
            if current is None:
                current = self._last_create_options or ArchiveOptions()
            caps = self._get_format_capabilities(ext)
            dialog = Gtk.Dialog(
                title=f"{title} - {caps['name']}",
                transient_for=parent or self,
                modal=True,
                destroy_with_parent=True,
            )
            dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
            dialog.add_button(Gtk.STOCK_OK, Gtk.ResponseType.OK)
            dialog.set_default_size(420, 420)

            vbox = dialog.get_content_area()
            vbox.set_margin_start(12)
            vbox.set_margin_end(12)
            vbox.set_margin_top(12)
            vbox.set_margin_bottom(12)
            vbox.set_spacing(8)

            frame_compress = Gtk.Frame(label="Compression")
            frame_compress.set_shadow_type(Gtk.ShadowType.ETCHED_IN)
            cvbox = Gtk.VBox(spacing=4)
            cvbox.set_margin_start(8)
            cvbox.set_margin_end(8)
            cvbox.set_margin_top(8)
            cvbox.set_margin_bottom(8)

            cl_hbox = Gtk.HBox(spacing=8)
            cl_label = Gtk.Label(label="Level:")
            max_lvl = caps['max_level']
            val = min(current.compression_level, max_lvl)
            adj = Gtk.Adjustment(value=val, lower=0, upper=max_lvl, step_increment=1, page_increment=2)
            compression_scale = Gtk.HScale(adjustment=adj)
            compression_scale.set_digits(0)
            compression_scale.set_value_pos(Gtk.PositionType.RIGHT)
            compression_scale.set_size_request(200, -1)
            cl_hbox.pack_start(cl_label, False, False, 0)
            cl_hbox.pack_start(compression_scale, True, True, 0)

            self._options_compression_label = Gtk.Label(label=COMPRESSION_NAMES.get(val, "Custom"))
            self._options_compression_label.set_xalign(0)
            compression_scale.connect('value-changed', lambda s:
                self._options_compression_label.set_text(
                    COMPRESSION_NAMES.get(int(s.get_value()), "Custom")
                )
            )

            cvbox.pack_start(cl_hbox, False, False, 0)
            cvbox.pack_start(self._options_compression_label, False, False, 0)
            frame_compress.add(cvbox)
            frame_compress.set_sensitive(caps['compression'])
            vbox.pack_start(frame_compress, False, False, 0)

            frame_encrypt = Gtk.Frame(label="Encryption")
            frame_encrypt.set_shadow_type(Gtk.ShadowType.ETCHED_IN)
            evbox = Gtk.VBox(spacing=4)
            evbox.set_margin_start(8)
            evbox.set_margin_end(8)
            evbox.set_margin_top(8)
            evbox.set_margin_bottom(8)

            pw_hbox = Gtk.HBox(spacing=8)
            pw_label = Gtk.Label(label="Password:")
            pw_entry = Gtk.Entry()
            pw_entry.set_visibility(False)
            pw_entry.set_placeholder_text("Leave blank for no encryption")
            if current.password:
                pw_entry.set_text(current.password)
            pw_hbox.pack_start(pw_label, False, False, 0)
            pw_hbox.pack_start(pw_entry, True, True, 0)
            evbox.pack_start(pw_hbox, False, False, 0)

            pw_visible = Gtk.CheckButton(label="Show password")
            pw_visible.connect('toggled', lambda c: pw_entry.set_visibility(c.get_active()))
            evbox.pack_start(pw_visible, False, False, 0)

            meth_hbox = Gtk.HBox(spacing=8)
            meth_label = Gtk.Label(label="Method:")
            meth_combo = Gtk.ComboBoxText()
            for m in caps['methods']:
                meth_combo.append_text("ZipCrypto (legacy)" if m == 'zipcrypto' else "AES-256 (strong)")
            meth_combo.set_active(0)
            if 'aes256' in caps['methods'] and current.encryption_method == 'aes256':
                meth_combo.set_active(caps['methods'].index('aes256'))
            meth_hbox.pack_start(meth_label, False, False, 0)
            meth_hbox.pack_start(meth_combo, True, True, 0)
            meth_hbox.set_sensitive(len(caps['methods']) > 1)
            evbox.pack_start(meth_hbox, False, False, 0)

            fn_cb = Gtk.CheckButton(label="Encrypt file names (RAR/7z header encryption)")
            fn_cb.set_active(current.encrypt_filenames)
            fn_cb.set_sensitive(caps['encrypt_filenames'])
            evbox.pack_start(fn_cb, False, False, 0)

            frame_encrypt.add(evbox)
            frame_encrypt.set_sensitive(caps['encryption'])
            vbox.pack_start(frame_encrypt, False, False, 0)

            frame_advanced = Gtk.Frame(label="Advanced")
            frame_advanced.set_shadow_type(Gtk.ShadowType.ETCHED_IN)
            avbox = Gtk.VBox(spacing=4)
            avbox.set_margin_start(8)
            avbox.set_margin_end(8)
            avbox.set_margin_top(8)
            avbox.set_margin_bottom(8)

            solid_cb = Gtk.CheckButton(label="Solid archive (better compression, 7z/RAR)")
            solid_cb.set_active(current.solid)
            solid_cb.set_sensitive(caps['solid'])
            avbox.pack_start(solid_cb, False, False, 0)

            rr_cb = Gtk.CheckButton(label="Add recovery record (RAR only)")
            rr_cb.set_active(current.recovery_record)
            rr_cb.set_sensitive(caps['recovery_record'])
            avbox.pack_start(rr_cb, False, False, 0)

            rr_hbox = Gtk.HBox(spacing=8)
            rr_hbox.set_sensitive(False)
            rr_cb.connect('toggled', lambda c: rr_hbox.set_sensitive(c.get_active()))
            rr_label = Gtk.Label(label="Recovery record size:")
            rr_adj = Gtk.Adjustment(value=current.recovery_record_pct, lower=1, upper=100, step_increment=1)
            rr_scale = Gtk.HScale(adjustment=rr_adj)
            rr_scale.set_digits(0)
            rr_scale.set_value_pos(Gtk.PositionType.RIGHT)
            rr_scale.set_size_request(120, -1)
            rr_pct_label = Gtk.Label(label=f"{current.recovery_record_pct}%")
            rr_scale.connect('value-changed', lambda s: rr_pct_label.set_text(f"{int(s.get_value())}%"))
            rr_hbox.pack_start(rr_label, False, False, 0)
            rr_hbox.pack_start(rr_scale, True, True, 0)
            rr_hbox.pack_start(rr_pct_label, False, False, 0)
            avbox.pack_start(rr_hbox, False, False, 0)

            split_cb = Gtk.CheckButton(label="Split into volumes")
            split_cb.set_active(current.split_volumes)
            split_cb.set_sensitive(caps['split_volumes'])
            avbox.pack_start(split_cb, False, False, 0)

            vol_hbox = Gtk.HBox(spacing=8)
            vol_hbox.set_sensitive(current.split_volumes and caps['split_volumes'])
            split_cb.connect('toggled', lambda c: vol_hbox.set_sensitive(c.get_active() and caps['split_volumes']))

            vol_size = current.volume_size or 10
            vol_adj = Gtk.Adjustment(value=vol_size, lower=1, upper=65536, step_increment=1)
            vol_scale = Gtk.HScale(adjustment=vol_adj)
            vol_scale.set_digits(0)
            vol_scale.set_size_request(120, -1)
            vol_hbox.pack_start(vol_scale, True, True, 0)

            vol_spin = Gtk.SpinButton(adjustment=vol_adj)
            vol_spin.set_digits(0)
            vol_hbox.pack_start(vol_spin, False, False, 0)

            vol_units = ["B", "KB", "MB", "GB"]
            vol_unit_combo = Gtk.ComboBoxText()
            for u in vol_units:
                vol_unit_combo.append_text(u)
            unit_index = vol_units.index(current.volume_unit) if current.volume_unit in vol_units else 2
            vol_unit_combo.set_active(unit_index)
            vol_hbox.pack_start(vol_unit_combo, False, False, 0)

            avbox.pack_start(vol_hbox, False, False, 0)

            frame_advanced.add(avbox)
            vbox.pack_start(frame_advanced, False, False, 0)

            dialog.show_all()

            if dialog.run() == Gtk.ResponseType.OK:
                opts = ArchiveOptions()
                if caps['compression']:
                    opts.compression_level = int(compression_scale.get_value())
                if caps['encryption']:
                    pw = pw_entry.get_text()
                    if pw:
                        opts.password = pw
                    if caps['methods']:
                        selected_method = caps['methods'][meth_combo.get_active()]
                        opts.encryption_method = selected_method
                    opts.encrypt_filenames = fn_cb.get_active()
                if caps['solid']:
                    opts.solid = solid_cb.get_active()
                if caps['recovery_record']:
                    opts.recovery_record = rr_cb.get_active()
                    opts.recovery_record_pct = int(rr_scale.get_value())
                if caps['split_volumes']:
                    opts.split_volumes = split_cb.get_active()
                    opts.volume_size = int(vol_spin.get_value())
                    opts.volume_unit = vol_unit_combo.get_active_text()
                dialog.destroy()
                return opts

            dialog.destroy()
            return None
        except Exception as e:
            logger.error(f"_show_archive_options_dialog failed: {e}", exc_info=True)
            return None

    def _show_extract_options_dialog(self):
        logger.debug("_show_extract_options_dialog called")
        dialog = Gtk.Dialog(
            title="Extract Options",
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_EXTRACT, Gtk.ResponseType.OK)
        dialog.set_default_size(380, 200)

        vbox = dialog.get_content_area()
        vbox.set_margin_start(12)
        vbox.set_margin_end(12)
        vbox.set_margin_top(12)
        vbox.set_margin_bottom(12)
        vbox.set_spacing(8)

        overwrite_cb = Gtk.CheckButton(label="Overwrite existing files")
        overwrite_cb.set_active(True)
        vbox.pack_start(overwrite_cb, False, False, 0)

        pw_hbox = Gtk.HBox(spacing=8)
        pw_label = Gtk.Label(label="Password:")
        pw_entry = Gtk.Entry()
        pw_entry.set_visibility(False)
        pw_entry.set_placeholder_text("Password if encrypted")
        if self._archive_password:
            pw_entry.set_text(self._archive_password)
            pw_entry.set_placeholder_text("Using archive password")
        pw_hbox.pack_start(pw_label, False, False, 0)
        pw_hbox.pack_start(pw_entry, True, True, 0)
        vbox.pack_start(pw_hbox, False, False, 0)

        dialog.show_all()
        dialog.present()

        if dialog.run() == Gtk.ResponseType.OK:
            opts = ArchiveOptions()
            opts.overwrite = overwrite_cb.get_active()
            pw = pw_entry.get_text()
            if pw:
                opts.password = pw
            dialog.destroy()
            return opts

        dialog.destroy()
        return None

    def run_operation_threaded(self, target, args=(), kwargs=None, callback=None):
        def wrapper():
            try:
                result = target(*args, **(kwargs or {}))
                if callback:
                    GLib.idle_add(callback, True, result)
            except Exception as e:
                GLib.idle_add(callback, False, str(e)) if callback else None

        thread = threading.Thread(target=wrapper, daemon=True)
        thread.start()
        return thread

    def on_open_archive(self, widget=None):
        dialog = Gtk.FileChooserDialog(
            title="Open Archive",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

        filt = Gtk.FileFilter()
        filt.set_name("All supported archives")
        for ext_list in [ARCHIVE_FORMATS[f]['extensions'] for f in ARCHIVE_FORMATS]:
            for ext in ext_list:
                filt.add_pattern(f"*{ext}")
        dialog.add_filter(filt)

        filt_all = Gtk.FileFilter()
        filt_all.set_name("All files")
        filt_all.add_pattern("*")
        dialog.add_filter(filt_all)

        if dialog.run() == Gtk.ResponseType.OK:
            path = dialog.get_filename()
            dialog.destroy()
            logger.info(f"Open archive: {path}")
            self.load_archive(path)
        else:
            dialog.destroy()

    def _on_enter_recompress(self):
        if not self.archive_path or self._pending_archive or not self.archive_entries:
            return
        self._recompress_pending = True
        self._pending_options = self._last_create_options or ArchiveOptions()
        name = os.path.basename(self.archive_path)
        self.set_title(f"Stuffed Beaver - {name} (recompress pending)")
        self._set_status("Options changed — Commit to recompress archive")
        self._update_ui_state()

    def _on_enter_delete(self, names):
        if not self.archive_path or not names:
            return
        self._pending_deletions = set(names)
        self._deletions_pending = True
        for row in self.file_store:
            if row[0] in self._pending_deletions:
                row[5] = "DELETE"
                row[6] = "pending"
        name = os.path.basename(self.archive_path)
        self.set_title(f"Stuffed Beaver - {name} (delete pending)")
        self._set_status(f"{len(names)} file(s) marked for deletion \u2014 Commit to apply")
        self._update_ui_state()

    def _on_create_options_menu(self, widget=None):
        logger.debug("_on_create_options_menu called")
        opts = self._show_archive_options_dialog("Create Archive Options")
        if opts:
            self._last_create_options = opts
            if self._pending_archive:
                self._pending_options = opts
                self._set_status("Create options saved")
            else:
                self._on_enter_recompress()
            self._save_settings()

    def on_new_archive(self, widget=None):
        logger.debug("New archive requested")
        if self._pending_archive or self.archive_path:
            logger.debug("Closing current archive/pending before new")
            msg = "Discard current archive and create a new one?"
            if not self._show_question("New Archive", msg):
                logger.debug("New archive cancelled by user")
                return
            self.on_close_archive(None)

        options = self._last_create_options or ArchiveOptions()

        dialog = Gtk.FileChooserDialog(
            title="New Archive",
            transient_for=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_SAVE, Gtk.ResponseType.OK)
        dialog.set_do_overwrite_confirmation(True)

        filter_map = {}
        ext_map = {}
        for fmt_name, fmt_info in ARCHIVE_FORMATS.items():
            if fmt_info['can_create']:
                filt = Gtk.FileFilter()
                desc = fmt_info['description']
                exts = fmt_info['extensions']
                ext_str = format_extensions_display([f'*{e}' for e in exts])
                filt.set_name(f"{desc} ({ext_str})")
                for ext in exts:
                    filt.add_pattern(f"*{ext}")
                dialog.add_filter(filt)
                filter_map[filt] = exts[0]
                for ext in exts:
                    if ext not in ext_map:
                        ext_map[ext] = filt

        last_ext = self._last_format_ext or '.zip'
        for filt, ext in filter_map.items():
            if ext == last_ext:
                dialog.set_filter(filt)
                break

        dialog.connect("selection-changed", self._on_save_filter_auto, ext_map)

        if dialog.run() == Gtk.ResponseType.OK:
            path = dialog.get_filename()
            selected_filt = dialog.get_filter()
            self._last_format_ext = filter_map.get(selected_filt, '.zip')
            self._save_settings()
            dialog.destroy()

            self.archive_path = path
            self._pending_archive = True
            self._pending_files = []
            self._pending_options = options
            logger.info(f"Pending archive created: path={path}, ext={self._last_format_ext}")

            self._show_pending_ui()
            self._set_status(f"New archive: {os.path.basename(path)} - add files then Commit")
        else:
            logger.debug("New archive cancelled in save dialog")
            dialog.destroy()

    def _on_save_filter_auto(self, dialog, ext_map):
        name = dialog.get_current_name()
        if not name:
            return
        name_lower = name.lower()
        for ext, filt in ext_map.items():
            if name_lower.endswith(ext):
                dialog.set_filter(filt)
                return

    def _on_archive_created(self, success, error):
        self.progress_group.mark_complete(0, success, "Created" if success else error)
        if success:
            self._set_status(f"Created: {os.path.basename(self.archive_path)}")
            pw = self._pending_options.password if self._pending_options else None
            self.load_archive(self.archive_path, password=pw)
        else:
            self._show_error("Creation failed", error)

    def _pick_files_to_add(self):
        dialog = Gtk.FileChooserDialog(
            title="Select files to add",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.set_select_multiple(True)
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

        if dialog.run() == Gtk.ResponseType.OK:
            files = dialog.get_filenames()
            dialog.destroy()
            return files
        dialog.destroy()
        return None

    def load_archive(self, path, password=None):
        logger.info(f"Loading archive: {path}")
        if not os.path.exists(path):
            logger.error(f"Archive file not found: {path}")
            self._show_error("File not found", f"Could not find: {path}")
            return

        self._clear_pending()
        self.archive_path = path
        self._start_spinner()
        self._set_status(f"Loading: {os.path.basename(path)}...")
        self.file_store.clear()

        def do_load(pw):
            try:
                logger.debug(f"Archive load thread started: {path}, password={bool(pw)}")
                logger.debug(f"do_load: getting archive instance for {path}")
                arc = get_archive_for_path(path, password=pw)
                logger.debug(f"do_load: opening archive {path}")
                arc.open()
                logger.debug(f"do_load: listing contents of {path}")
                entries = arc.list_contents()
                logger.debug(f"do_load: closing archive, got {len(entries)} entries")
                arc.close()
                logger.debug(f"do_load: idle_add _on_archive_loaded with {len(entries)} entries, error=None")
                GLib.idle_add(self._on_archive_loaded, entries, None, pw, arc)
            except Exception as e:
                logger.error(f"do_load: exception: {e}", exc_info=True)
                GLib.idle_add(self._on_archive_loaded, None, str(e), pw, None)

        t = threading.Thread(target=do_load, args=(password,), daemon=True)
        t.start()

    def _on_archive_loaded(self, entries, error, password_used=None, arc=None):
        try:
            logger.debug(f"_on_archive_loaded: entered, entries={type(entries).__name__}, error={error!r}, pw={bool(password_used)}")
            self._stop_spinner()
            if error:
                logger.error(f"Failed to load archive: {error}")
                self._show_error("Failed to load archive", error)
                self._set_status("Error loading archive")
                return

            if not entries and not password_used and self._archive_supports_encryption():
                logger.info("Empty archive with encryption-capable format — prompting for password")
                pw = self._prompt_password()
                if pw:
                    self._archive_password = pw
                    self.load_archive(self.archive_path, password=pw)
                    return

            if password_used:
                self._archive_password = password_used

            self.archive_entries = entries
            logger.debug(f"_on_archive_loaded: {len(entries)} entries, path={self.archive_path}")

            self.file_store.clear()

            total_size = 0
            total_compressed = 0
            for i, entry in enumerate(entries):
                try:
                    self.file_store.append([
                        entry.name,
                        self._format_size(entry.size),
                        self._format_size(entry.compressed_size),
                        entry.ratio,
                        self._format_time(entry.modified),
                        ZIP_METHOD_NAMES.get(entry.method, str(entry.method)) if entry.method is not None else "-",
                        f"{entry.crc:08X}" if entry.crc is not None else "-",
                        entry.is_dir,
                    ])
                    total_size += entry.size
                    total_compressed += entry.compressed_size or 0
                except Exception as e:
                    logger.error(f"_on_archive_loaded: entry[{i}] failed: {e}", exc_info=True)
                    continue

            if arc is not None and hasattr(arc, '_total_compressed_size') and arc._total_compressed_size is not None:
                total_compressed = arc._total_compressed_size
            self._loaded_total_compressed = total_compressed

            self._update_ui_state()

            name = os.path.basename(self.archive_path)
            count = len(entries)
            ratio = f"{100 * total_compressed / total_size:.1f}%" if total_size else "-"

            self._set_status(
                f"{name} - {count} files, "
                f"size: {self._format_size(total_size)}, "
                f"packed: {self._format_size(total_compressed)}, "
                f"ratio: {ratio}"
            )
            try:
                self.detail_buffer.set_text(
                    f"Archive: {self.archive_path}\n"
                    f"Files: {count}\n"
                    f"Total size: {self._format_size(total_size)}\n"
                    f"Packed size: {self._format_size(total_compressed)}\n"
                    f"Ratio: {ratio}\n"
                    f"Format: {self._identify_format()}"
                )
            except Exception as e:
                logger.error(f"_on_archive_loaded: detail_buffer.set_text failed: {e}", exc_info=True)
            self.set_title(f"Stuffed Beaver - {name}")
            logger.debug(f"_on_archive_loaded: completed successfully, {count} files displayed")
        except Exception as e:
            logger.error(f"_on_archive_loaded: UNCAUGHT exception: {e}", exc_info=True)
            self._set_status(f"Error displaying archive: {e}")

    def on_close_archive(self, widget=None):
        logger.debug("Closing archive / clearing pending state")
        if self._mount_point is not None:
            mp = self._mount_point
            self._mount_point = None
            unmount_archive(mp)
            shutil.rmtree(mp, ignore_errors=True)
        self.archive_path = None
        self.archive_entries = []
        self.file_store.clear()
        self.detail_buffer.set_text("")
        self.set_title("Stuffed Beaver - Archive Manager")
        self._clear_pending()
        self._archive_password = None
        self._set_status("Closed archive")

    def _archive_supports_encryption(self):
        if not self.archive_path:
            return False
        p = self.archive_path.lower()
        return p.endswith(('.rar', '.cbr', '.7z', '.cb7', '.zip', '.cbz'))

    def _prompt_password(self, message=None):
        dialog = Gtk.Dialog(
            title="Password Required",
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OK, Gtk.ResponseType.OK)
        dialog.set_default_size(350, 130)

        vbox = dialog.get_content_area()
        vbox.set_margin_start(12)
        vbox.set_margin_end(12)
        vbox.set_margin_top(12)
        vbox.set_margin_bottom(12)
        vbox.set_spacing(8)

        lbl = Gtk.Label(label=message or f"This archive appears to be encrypted.\nEnter the password:")
        lbl.set_line_wrap(True)
        lbl.set_xalign(0)
        vbox.pack_start(lbl, False, False, 0)

        pw_entry = Gtk.Entry()
        pw_entry.set_visibility(False)
        pw_entry.set_placeholder_text("Enter password")
        vbox.pack_start(pw_entry, False, False, 0)

        cb = Gtk.CheckButton(label="Show password")
        cb.connect('toggled', lambda c: pw_entry.set_visibility(c.get_active()))
        vbox.pack_start(cb, False, False, 0)

        dialog.show_all()

        if dialog.run() == Gtk.ResponseType.OK:
            pw = pw_entry.get_text()
            dialog.destroy()
            return pw
        dialog.destroy()
        return None

    def on_extract(self, widget=None):
        logger.debug("on_extract called")
        if not self.archive_path:
            logger.debug("on_extract: no archive_path")
            self._show_error("No archive", "Open an archive first")
            return

        archive_dir = os.path.dirname(self.archive_path)
        archive_base = os.path.splitext(os.path.basename(self.archive_path))[0]
        default_dest = os.path.join(archive_dir, archive_base)

        logger.debug(f"on_extract: creating dialog, dir={archive_dir}, default={default_dest}")
        try:
            dialog = Gtk.FileChooserDialog(
                title=f"Extract {archive_base} to...",
                transient_for=self,
                action=Gtk.FileChooserAction.SELECT_FOLDER,
            )
            dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
            dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
            if os.path.isdir(default_dest):
                dialog.set_filename(default_dest)
            else:
                dialog.set_current_folder(archive_dir)
            dialog.set_create_folders(True)
            logger.debug("on_extract: dialog created, about to show")

            dialog.show_all()
            response = dialog.run()
            logger.debug(f"on_extract: dialog run returned {response}")

            if response == Gtk.ResponseType.OK:
                dest = dialog.get_filename()
                dialog.destroy()
                logger.debug(f"on_extract: dest={dest}")
                opts = ArchiveOptions()
                if self._archive_password:
                    opts.password = self._archive_password
                self._do_extract(dest, options=opts)
            else:
                dialog.destroy()
        except Exception as e:
            logger.error(f"on_extract dialog failed: {e}", exc_info=True)
            self._show_error("Extract error", str(e))

    def on_extract_to(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return
        archive_dir = os.path.dirname(self.archive_path)
        archive_base = os.path.splitext(os.path.basename(self.archive_path))[0]
        default_dest = os.path.join(archive_dir, archive_base)
        dialog = Gtk.FileChooserDialog(
            title=f"Extract {archive_base} to...",
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
        if os.path.isdir(default_dest):
            dialog.set_filename(default_dest)
        else:
            dialog.set_current_folder(archive_dir)
        dialog.set_create_folders(True)

        if dialog.run() == Gtk.ResponseType.OK:
            dest = dialog.get_filename()
            dialog.destroy()
            opts = ArchiveOptions()
            if self._archive_password:
                opts.password = self._archive_password
            self._do_extract(dest, options=opts)
        else:
            dialog.destroy()

    def _do_extract(self, dest, options=None):
        opts = options or ArchiveOptions()
        if not opts.password and self._archive_password:
            opts.password = self._archive_password
        logger.debug(f"_do_extract: dest={dest}, password={bool(opts.password)}, "
                     f"archive_path={self.archive_path}")

        sel = self.file_view.get_selection()
        model, paths = sel.get_selected_rows()
        members = None
        if paths:
            members = [model[p][0] for p in paths]

        if self.dise_cb.get_active():
            est = self._estimate_extract_space(members)
            if not self._dise_check(est, dest, "Extract"):
                return
            dest = self._dise_get_dest_dir(dest)

        self._start_spinner()
        self._set_title_unstuffing()
        self.progress_group.show_operation("Extracting...", num_tasks=1, task_labels=["Extracting files"])
        self._show_progress_window()

        logger.debug(f"_do_extract: members={members}")

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())
        self.progress_group.set_force_cancel_callback(lambda: cancel_event.set())

        def do_extract():
            try:
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                logger.debug(f"_do_extract thread: starting, password={bool(opts.password)}")
                arc = get_archive_for_path(self.archive_path, password=opts.password)
                arc.open()

                all_members = members or [e.name for e in arc.list_contents()]
                total = len(all_members)
                to_process = members if members else all_members

                def cb(c, t, msg):
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    GLib.idle_add(self.progress_group.update_task, 0, c, t, msg)
                    GLib.idle_add(self.progress_group.update_overall, c, t, f"Extracting to: {dest}")

                if self.damm_cb.get_active() and len(to_process) > 1:
                    from damm import parallel_extract_members
                    arc.close()
                    parallel_extract_members(
                        self.archive_path, to_process, dest,
                        password=opts.password,
                        progress_cb=cb, cancel_event=cancel_event,
                    )
                else:
                    arc.extract(members=to_process, dest=dest, progress_cb=cb)
                    arc.close()
                GLib.idle_add(self._on_extract_done, True, dest)
            except RuntimeError as e:
                if "Cancelled" in str(e):
                    logger.info("Extract cancelled by user")
                    GLib.idle_add(self._on_extract_done, False, "Cancelled")
                else:
                    GLib.idle_add(self._on_extract_done, False, str(e))
            except Exception as e:
                GLib.idle_add(self._on_extract_done, False, str(e))

        t = threading.Thread(target=do_extract, daemon=True)
        t.start()

    def _on_extract_done(self, success, result):
        self.progress_group.set_cancel_callback(None)
        self._restore_title()
        if success:
            self.progress_group.mark_complete(0, True, f"Extracted to: {result}")
            self._set_status(f"Extracted to: {result}")
            self._show_info("Extraction complete", f"Files extracted to:\n{result}")
        else:
            self.progress_group.mark_complete(0, False, result)
            if result != "Cancelled":
                self._show_error("Extraction failed", result)

    def on_install_deb(self, widget=None):
        if IS_WINDOWS:
            self._show_info("Not available",
                "Installing .deb packages is a Linux feature.\n"
                "On Windows, extract the .deb and run its contents manually.")
            return
        if not self.archive_path or not self.archive_path.lower().endswith('.deb'):
            return
        if not self._show_question("Install Package",
                f"Install {os.path.basename(self.archive_path)}?\n\n"
                "This will run dpkg with administrator privileges."):
            return
        self._start_spinner()
        self.progress_group.show_operation("Installing DEB package...", num_tasks=1, task_labels=["Installing package"])
        self._show_progress_window()
        self._set_status("Installing...")
        path = self.archive_path

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())
        proc_holder = [None]

        def force_cancel():
            cancel_event.set()
            p = proc_holder[0]
            if p and p.poll() is None:
                p.terminate()

        self.progress_group.set_force_cancel_callback(force_cancel)

        def run():
            try:
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                if shutil.which('pkexec'):
                    cmd = ['pkexec', 'dpkg', '-i', path]
                elif shutil.which('sudo'):
                    cmd = ['sudo', 'dpkg', '-i', path]
                else:
                    raise RuntimeError("Neither pkexec nor sudo found — cannot elevate privileges")
                proc_holder[0] = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self._track_subprocess_pid(proc_holder[0].pid)
                try:
                    stdout, stderr = proc_holder[0].communicate(timeout=300)
                    ret = proc_holder[0].returncode
                finally:
                    if proc_holder[0]:
                        self._untrack_subprocess_pid(proc_holder[0].pid)
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                if ret == 0:
                    GLib.idle_add(self._on_install_deb_done, True, f"Package installed: {os.path.basename(path)}")
                else:
                    err = stderr.strip() or stdout.strip() or f"dpkg failed (rc={ret})"
                    GLib.idle_add(self._on_install_deb_done, False, err)
            except subprocess.TimeoutExpired:
                force_cancel()
                GLib.idle_add(self._on_install_deb_done, False, "Installation timed out (300s)")
            except Exception as e:
                if cancel_event.is_set():
                    GLib.idle_add(self._on_install_deb_done, False, "Cancelled")
                else:
                    GLib.idle_add(self._on_install_deb_done, False, str(e))

        t = threading.Thread(target=run, daemon=True)
        t.start()

    def _on_install_deb_done(self, success, message):
        self._stop_spinner()
        self.progress_group.set_cancel_callback(None)
        if success:
            self.progress_group.mark_complete(0, True, message)
            self._set_status(message)
            self._show_info("Installation Complete", message)
        else:
            self.progress_group.mark_complete(0, False, message)
            self._set_status("Installation failed")
            if message != "Cancelled":
                self._show_error("Installation Failed", message)

    def on_test(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        self._start_spinner()
        self.progress_group.show_operation("Testing archive...", num_tasks=1, task_labels=["Testing integrity"])
        self._show_progress_window()

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())
        self.progress_group.set_force_cancel_callback(lambda: cancel_event.set())

        def do_test():
            try:
                arc = get_archive_for_path(self.archive_path, password=self._archive_password)
                arc.open()
                entries = arc.list_contents()
                total = len(entries)
                for i, entry in enumerate(entries):
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    arc.test(progress_cb=lambda c, t, msg: None)
                    GLib.idle_add(
                        self.progress_group.update_task, 0,
                        i + 1, total, f"Testing: {entry.name}"
                    )
                    GLib.idle_add(
                        self.progress_group.update_overall,
                        i + 1, total
                    )
                    time.sleep(0.02)
                arc.close()
                GLib.idle_add(self._on_test_done, True, None)
            except RuntimeError as e:
                if "Cancelled" in str(e):
                    logger.info("Test cancelled by user")
                    GLib.idle_add(self._on_test_done, False, "Cancelled")
                else:
                    GLib.idle_add(self._on_test_done, False, str(e))
            except Exception as e:
                GLib.idle_add(self._on_test_done, False, str(e))

        t = threading.Thread(target=do_test, daemon=True)
        t.start()

    def _on_test_done(self, success, error):
        self.progress_group.set_cancel_callback(None)
        if success:
            self.progress_group.mark_complete(0, True, "All files verified")
            self._set_status("Archive test: PASSED")
            self._show_info("Test complete", "Archive integrity verified successfully.")
        else:
            self.progress_group.mark_complete(0, False, error)
            if error != "Cancelled":
                self._show_error("Test failed", f"Archive corruption detected:\n{error}")

    def on_repair(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        ext = os.path.splitext(self.archive_path)[1].lower()
        fmt_list = identify_archive(self.archive_path)
        fmt = fmt_list[0][1] if fmt_list else None
        if not fmt or not fmt.get('can_repair'):
            self._show_error("Repair not supported",
                f"Repair is not supported for {ext or 'this'} archive format.\n"
                "Currently only RAR archives with recovery records can be repaired.")
            return

        confirmed = self._show_question("Repair archive",
            f"Repair archive using recovery records?\n\n"
            f"{os.path.basename(self.archive_path)}\n\n"
            "The archive will be reconstructed in place.")
        if not confirmed:
            return

        self._start_spinner()
        self.progress_group.show_operation("Repairing archive...", num_tasks=1, task_labels=["Repairing archive"])
        self._show_progress_window()

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())
        self.progress_group.set_force_cancel_callback(lambda: cancel_event.set())

        def do_repair():
            try:
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                arc = get_archive_for_path(self.archive_path)
                arc.open()
                arc.repair()
                arc.close()
                GLib.idle_add(self._on_repair_done, True, None)
            except RuntimeError as e:
                if "Cancelled" in str(e):
                    logger.info("Repair cancelled by user")
                    GLib.idle_add(self._on_repair_done, False, "Cancelled")
                else:
                    GLib.idle_add(self._on_repair_done, False, str(e))
            except Exception as e:
                GLib.idle_add(self._on_repair_done, False, str(e))

        t = threading.Thread(target=do_repair, daemon=True)
        t.start()

    def _on_repair_done(self, success, error):
        self.progress_group.set_cancel_callback(None)
        if success:
            self.progress_group.mark_complete(0, True, "Repair complete")
            self._set_status("Archive repaired successfully")
            self._show_info("Repair complete", "Archive has been repaired using recovery records.")
            self.load_archive(self.archive_path)
        else:
            self.progress_group.mark_complete(0, False, error)
            if error != "Cancelled":
                self._show_error("Repair failed", error)

    def on_commit(self, widget=None):
        if not self._pending_archive and not self._recompress_pending and not self._deletions_pending and not self._rebuild_pending:
            logger.warning("Commit pressed but nothing pending")
            return

        if self._deletions_pending:
            pass
        elif not self._recompress_pending and not self._rebuild_pending and not self._pending_files:
            logger.warning("Commit pressed but no pending files")
            self._show_info("No files", "Add files before committing")
            return

        if self.dise_cb.get_active():
            est = self._estimate_commit_space()
            dest_dir = os.path.dirname(self.archive_path) if self.archive_path else os.getcwd()
            if not self._dise_check(est, dest_dir, "Commit"):
                return

        self._start_spinner()
        self._set_title_stuffing()
        self._show_progress_window()

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())

        def commit_force_cancel():
            cancel_event.set()
            self._kill_tracked_subprocesses()

        self.progress_group.set_force_cancel_callback(commit_force_cancel)

        path = self.archive_path
        opts = self._pending_options or ArchiveOptions()
        pw = self._archive_password
        is_recompress = self._recompress_pending
        is_deletions = self._deletions_pending
        is_rebuild = self._rebuild_pending
        parallel = self.damm_cb.get_active()

        if is_rebuild:
            self.progress_group.show_operation("Rebuilding archive...", num_tasks=1, task_labels=["Rebuilding archive"])
        else:
            self.progress_group.show_operation("Creating archive...", num_tasks=1, task_labels=["Creating archive"])

        def do_commit():
            tmpdir = None
            tmp_archive = None
            try:
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                if is_recompress:
                    import tempfile, shutil
                    tmpdir = tempfile.mkdtemp()
                    _, orig_ext = os.path.splitext(path)
                    fd, tmp_archive = tempfile.mkstemp(suffix=orig_ext, dir=os.path.dirname(path))
                    os.close(fd)
                    logger.info(f"Recompress: extracting {path} to {tmpdir}")
                    arc = get_archive_for_path(path, password=pw)
                    arc.open()
                    entries = arc.list_contents()
                    total = len(entries)
                    for i, entry in enumerate(entries):
                        if cancel_event.is_set():
                            raise RuntimeError("Cancelled")
                        GLib.idle_add(self.progress_group.update_task, 0, i + 1, total, f"Extracting: {entry.name}")
                        arc.extract(members=[entry.name], dest=tmpdir)
                        GLib.idle_add(self.progress_group.update_overall, i + 1, total)
                    arc.close()
                    files_list = [(os.path.join(tmpdir, e.name), e.name, 0, e.is_dir) for e in entries]
                    name_map = {fp: an for fp, an, sz, d in files_list}
                    self._committed_count = len(files_list)
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    create_archive(
                        tmp_archive,
                        [fp for fp, an, sz, d in files_list],
                        arcname_cb=lambda p: name_map.get(p, os.path.basename(p)),
                        progress_cb=lambda c, t, m: GLib.idle_add(self.progress_group.update_task, 0, c, t, m),
                        options=opts,
                        parallel=parallel,
                    )
                    shutil.move(tmp_archive, path)
                    logger.info(f"Recompress done: {path}")
                elif is_deletions:
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    def cb(c, t, msg):
                        if cancel_event.is_set():
                            raise RuntimeError("Cancelled")
                        GLib.idle_add(self.progress_group.update_task, 0, c, t, msg)
                        GLib.idle_add(self.progress_group.update_overall, c, t)
                    self._execute_deletions(path, cb, cancel_event)
                    logger.info(f"Deletions applied: {path}")
                elif is_rebuild:
                    import tempfile, shutil
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    tmpdir = tempfile.mkdtemp()
                    try:
                        _, orig_ext = os.path.splitext(path)
                        fd, tmp_archive = tempfile.mkstemp(suffix=orig_ext, dir=os.path.dirname(path))
                        os.close(fd)
                        logger.info(f"Rebuild: extracting {path} to {tmpdir}")
                        arc = get_archive_for_path(path, password=pw)
                        arc.open()
                        entries = arc.list_contents()
                        total = len(entries)
                        for i, entry in enumerate(entries):
                            if cancel_event.is_set():
                                raise RuntimeError("Cancelled")
                            GLib.idle_add(self.progress_group.update_task, 0, i + 1, total, f"Extracting: {entry.name}")
                            arc.extract(members=[entry.name], dest=tmpdir)
                            GLib.idle_add(self.progress_group.update_overall, i + 1, total)
                        arc.close()
                        files_list = [(os.path.join(tmpdir, e.name), e.name, 0, e.is_dir) for e in entries]
                        for fp, an, sz, is_dir in self._pending_files:
                            dest_path = os.path.join(tmpdir, an)
                            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                            if os.path.isdir(fp):
                                shutil.copytree(fp, dest_path, dirs_exist_ok=True)
                            else:
                                shutil.copy2(fp, dest_path)
                            files_list.append((dest_path, an, 0, is_dir))
                        all_files = [os.path.join(r, f) for r, _, fs in os.walk(tmpdir) for f in fs]
                        name_map = {fp: an for fp, an, sz, d in files_list}
                        self._committed_count = len(all_files)
                        if cancel_event.is_set():
                            raise RuntimeError("Cancelled")
                        create_archive(
                            tmp_archive,
                            all_files,
                            arcname_cb=lambda p: name_map.get(p, os.path.relpath(p, tmpdir)),
                            progress_cb=lambda c, t, m: GLib.idle_add(self.progress_group.update_task, 0, c, t, m),
                            options=opts,
                            parallel=parallel,
                        )
                        shutil.move(tmp_archive, path)
                        logger.info(f"Rebuild done: {path}")
                    finally:
                        shutil.rmtree(tmpdir, ignore_errors=True)
                else:
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    files_list = list(self._pending_files)
                    self._committed_count = len(files_list)
                    name_map = {fp: an for fp, an, sz, d in files_list}
                    logger.debug(f"Thread starting create_archive: path={path}, total_files={len(files_list)}")
                    create_archive(
                        path,
                        [fp for fp, an, sz, d in files_list],
                        arcname_cb=lambda p: name_map.get(p, os.path.basename(p)),
                        progress_cb=lambda c, t, m: GLib.idle_add(self.progress_group.update_task, 0, c, t, m),
                        options=opts,
                        parallel=parallel,
                    )
                    logger.info(f"create_archive completed successfully: {path}")
                GLib.idle_add(self._on_commit_done, True, None)
            except RuntimeError as e:
                if "Cancelled" in str(e):
                    logger.info("Commit cancelled by user")
                    GLib.idle_add(self._on_commit_done, False, "Cancelled")
                else:
                    logger.error(f"Commit failed: {e}", exc_info=True)
                    GLib.idle_add(self._on_commit_done, False, f"{e}")
            except Exception as e:
                if cancel_event.is_set():
                    logger.info("Commit force-cancelled by user")
                    GLib.idle_add(self._on_commit_done, False, "Cancelled")
                else:
                    logger.error(f"Commit failed: {e}", exc_info=True)
                    GLib.idle_add(self._on_commit_done, False, f"{e}")
            finally:
                if tmpdir:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                if (is_recompress or is_rebuild) and tmp_archive and os.path.exists(tmp_archive) and tmp_archive != path:
                    try:
                        os.unlink(tmp_archive)
                    except Exception:
                        pass

        t = threading.Thread(target=do_commit, daemon=True)
        t.start()

    def _on_commit_done(self, success, error):
        self.progress_group.set_cancel_callback(None)
        self._restore_title()
        if success:
            logger.info(f"Commit done: success, archive={self.archive_path}")
        else:
            logger.error(f"Commit failed: {error}")
        label = "Created" if success else error
        self.progress_group.mark_complete(0, success, label)
        if success:
            pw = self._pending_options.password if self._pending_options else None
            self._archive_password = pw
            self._clear_pending()
            self.load_archive(self.archive_path, password=pw)
        else:
            if error != "Cancelled":
                self._show_error("Operation failed", error)

    def _add_files_to_archive(self, items):
        """items: list of (full_path, archive_name) tuples."""
        logger.debug(f"_add_files_to_archive called: archive={self.archive_path}, items={len(items)}")
        for fp, an in items:
            logger.debug(f"  item: arcname={an!r}, path={fp!r}, exists={os.path.exists(fp)}")
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        self._start_spinner()
        self._set_title_stuffing()
        self.progress_group.show_operation("Adding files...", num_tasks=1, task_labels=["Adding files"])
        self._show_progress_window()

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())
        self.progress_group.set_force_cancel_callback(lambda: cancel_event.set())

        def do_add():
            try:
                if cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                total = len(items)
                import tempfile
                import shutil

                tmp = tempfile.mktemp(suffix='.tmp')
                shutil.copy2(self.archive_path, tmp)

                ext = os.path.splitext(self.archive_path)[1].lower()
                if ext == '.zip':
                    import zipfile
                    with zipfile.ZipFile(tmp, 'a', zipfile.ZIP_DEFLATED) as zf:
                        for i, (fpath, arcname) in enumerate(items):
                            if cancel_event.is_set():
                                raise RuntimeError("Cancelled")
                            zf.write(fpath, arcname)
                            GLib.idle_add(
                                self.progress_group.update_task, 0,
                                i + 1, total, f"Adding: {arcname}"
                            )
                            GLib.idle_add(
                                self.progress_group.update_overall,
                                i + 1, total
                            )
                else:
                    from archiver import get_archive_for_path, create_archive
                    dest_dir = tempfile.mkdtemp()
                    try:
                        GLib.idle_add(
                            self.progress_group.update_task, 0,
                            0, 1, "Extracting existing archive..."
                        )
                        arc = get_archive_for_path(
                            tmp, mode='r', password=self._archive_password
                        )
                        arc.open()
                        arc.extract(members=None, dest=dest_dir)
                        arc.close()
                        for i, (fpath, arcname) in enumerate(items):
                            if cancel_event.is_set():
                                raise RuntimeError("Cancelled")
                            dest_path = os.path.join(dest_dir, arcname)
                            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                            if os.path.isdir(fpath):
                                shutil.copytree(fpath, dest_path, dirs_exist_ok=True)
                            else:
                                shutil.copy2(fpath, dest_path)
                            GLib.idle_add(
                                self.progress_group.update_task, 0,
                                i + 1, total, f"Adding: {arcname}"
                            )
                        all_files = [
                            os.path.join(r, f)
                            for r, _, fs in os.walk(dest_dir) for f in fs
                        ]
                        new_tmp = tempfile.mktemp(suffix=ext)
                        create_archive(
                            new_tmp, all_files,
                            arcname_cb=lambda f: os.path.relpath(f, dest_dir),
                            progress_cb=lambda c, t, s: GLib.idle_add(
                                self.progress_group.update_task, 0, c, t, s
                            ),
                            password=self._archive_password,
                        )
                        shutil.move(new_tmp, tmp)
                    finally:
                        shutil.rmtree(dest_dir, ignore_errors=True)

                if not cancel_event.is_set():
                    shutil.move(tmp, self.archive_path)
                    GLib.idle_add(self._on_add_done, True, None)
                else:
                    os.unlink(tmp)
                    raise RuntimeError("Cancelled")
            except RuntimeError as e:
                if "Cancelled" in str(e):
                    logger.info("Add files cancelled by user")
                    GLib.idle_add(self._on_add_done, False, "Cancelled")
                else:
                    logger.error(f"_add_files_to_archive failed: {e}", exc_info=True)
                    GLib.idle_add(self._on_add_done, False, str(e))
            except Exception as e:
                logger.error(f"_add_files_to_archive failed: {e}", exc_info=True)
                GLib.idle_add(self._on_add_done, False, str(e))

        t = threading.Thread(target=do_add, daemon=True)
        t.start()

    def on_add_files(self, widget=None):
        if self._pending_archive:
            paths = self._pick_files_to_add()
            if not paths:
                logger.debug("Add files cancelled (no paths selected)")
                return
            added = 0
            for path in paths:
                if os.path.isdir(path):
                    base = os.path.basename(path)
                    for dirpath, dirnames, filenames in os.walk(path):
                        for fn in filenames:
                            full = os.path.join(dirpath, fn)
                            rel = os.path.join(base, os.path.relpath(full, path))
                            sz = self._safe_getsize(full)
                            if sz or os.path.exists(full):
                                self._pending_files.append((full, rel, sz, False))
                                added += 1
                            else:
                                logger.debug(f"Skipped missing file during dir walk: {full}")
                else:
                    sz = self._safe_getsize(path)
                    if sz or os.path.exists(path):
                        self._pending_files.append((path, os.path.basename(path), sz, False))
                        added += 1
                    else:
                        logger.debug(f"Skipped missing file: {path}")
            logger.info(f"Queued {added} files from add-files dialog (total pending: {len(self._pending_files)})")
            self._show_pending_ui()
            self._set_status(f"{len(self._pending_files)} files queued for new archive")
            return

        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        paths = self._pick_files_to_add()
        if not paths:
            return

        self._rebuild_pending = True
        added = 0
        for path in paths:
            if os.path.isdir(path):
                base = os.path.basename(path)
                for dirpath, dirnames, filenames in os.walk(path):
                    for fn in filenames:
                        full = os.path.join(dirpath, fn)
                        rel = os.path.join(base, os.path.relpath(full, path))
                        sz = self._safe_getsize(full)
                        if sz or os.path.exists(full):
                            self._pending_files.append((full, rel, sz, False))
                            added += 1
            else:
                sz = self._safe_getsize(path)
                if sz or os.path.exists(path):
                    self._pending_files.append((path, os.path.basename(path), sz, False))
                    added += 1
        logger.info(f"Queued {added} files for adding to existing archive (total pending: {len(self._pending_files)})")
        self._show_pending_ui()
        self._set_status(f"{len(self._pending_files)} files queued for adding to archive")

    def on_add_folder(self, widget=None):
        if self._pending_archive:
            dialog = Gtk.FileChooserDialog(
                title="Select folder to add",
                transient_for=self,
                action=Gtk.FileChooserAction.SELECT_FOLDER,
            )
            dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
            dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

            if dialog.run() == Gtk.ResponseType.OK:
                root = dialog.get_filename()
                dialog.destroy()
                if not root or not os.path.isdir(root):
                    logger.warning(f"Invalid folder selected: {root}")
                    self._show_error("Invalid selection", "Please select a valid directory.")
                    return
                logger.debug(f"Adding folder contents: root={root}")
                base_name = os.path.basename(root)
                added = 0
                for dirpath, dirnames, filenames in os.walk(root):
                    for fn in filenames:
                        full = os.path.join(dirpath, fn)
                        if not os.path.exists(full):
                            logger.debug(f"Skipped missing file during folder add: {full}")
                            continue
                        rel = os.path.join(base_name, os.path.relpath(full, root))
                        sz = self._safe_getsize(full)
                        if sz or os.path.exists(full):
                            self._pending_files.append((full, rel, sz, False))
                            added += 1
                logger.info(f"Queued {added} files from folder add (root={root}, total pending: {len(self._pending_files)})")
                if not self._pending_files:
                    self._show_info("Empty directory", "The selected folder contains no files.")
                    return
                self._show_pending_ui()
                self._set_status(f"{len(self._pending_files)} files queued for new archive")
            else:
                logger.debug("Add folder cancelled")
                dialog.destroy()
            return

        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        dialog = Gtk.FileChooserDialog(
            title="Select folder to add",
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

        if dialog.run() == Gtk.ResponseType.OK:
            root = dialog.get_filename()
            dialog.destroy()
            if not root or not os.path.isdir(root):
                self._show_error("Invalid selection", "Please select a valid directory.")
                return
            self._rebuild_pending = True
            added = 0
            base_name = os.path.basename(root)
            try:
                for dirpath, dirnames, filenames in os.walk(root):
                    for fn in filenames:
                        full = os.path.join(dirpath, fn)
                        if not os.path.exists(full):
                            continue
                        rel = os.path.join(base_name, os.path.relpath(full, root))
                        sz = self._safe_getsize(full)
                        self._pending_files.append((full, rel, sz, False))
                        added += 1
            except Exception as e:
                self._show_error("Error reading directory", str(e))
                return
            if not added:
                self._show_info("Empty directory", "The selected folder contains no files.")
                return
            logger.info(f"Queued {added} files for adding to existing archive (total pending: {len(self._pending_files)})")
            self._show_pending_ui()
            self._set_status(f"{len(self._pending_files)} files queued for adding to archive")
        else:
            dialog.destroy()

    def _on_add_done(self, success, error):
        self.progress_group.set_cancel_callback(None)
        self._restore_title()
        if success:
            logger.info("Files added to archive successfully")
            self.progress_group.mark_complete(0, True, "Files added")
            self._set_status("Files added to archive")
            self.load_archive(self.archive_path)
        else:
            logger.error(f"Failed to add files to archive: {error}")
            self.progress_group.mark_complete(0, False, error)
            if error != "Cancelled":
                self._show_error("Failed to add files", error)

    def on_delete_files(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        if not self._get_archive_format_name(self.archive_path.lower()):
            self._show_error("Not supported", "Delete is not supported for this archive type")
            return

        sel = self.file_view.get_selection()
        model, paths = sel.get_selected_rows()
        if not paths:
            self._show_info("No selection", "Select files to delete first")
            return

        names = [model[p][0] for p in paths]
        confirmed = self._show_question(
            "Delete files",
            f"Queue {len(names)} file(s) for deletion?\n\n"
            "Deletions will be applied when you press Commit."
        )
        if not confirmed:
            return
        self._on_enter_delete(names)

    def _execute_deletions(self, path, progress_cb, cancel_event=None):
        path_lower = path.lower()
        deletions = self._pending_deletions
        tmp = tempfile.mktemp(suffix='.tmp')

        fmt_name = self._get_archive_format_name(path_lower)
        if not fmt_name:
            raise ValueError("Delete not supported for this archive type")

        try:
            if fmt_name == 'ZIP':
                self._execute_zip_deletions(path, tmp, deletions, progress_cb)
            elif fmt_name.startswith('TAR'):
                self._execute_tar_deletions(path, tmp, deletions, progress_cb, path_lower, cancel_event)
            elif fmt_name == '7Z':
                self._execute_7z_deletions(path, tmp, deletions, progress_cb, cancel_event)
            elif fmt_name.startswith('RAR'):
                self._execute_rar_deletions(path, tmp, deletions, progress_cb, cancel_event)
            else:
                raise ValueError(f"Delete not implemented for {fmt_name}")
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

        shutil.move(tmp, path)

    def _get_archive_format_name(self, path_lower):
        for ext in sorted(FORMAT_BY_EXT, key=len, reverse=True):
            if path_lower.endswith(ext):
                fmt_name, fmt_info = FORMAT_BY_EXT[ext]
                if fmt_info.get('can_delete'):
                    return fmt_name
        return None

    def _execute_zip_deletions(self, path, tmp, deletions, progress_cb):
        with zipfile.ZipFile(path, 'r') as zin:
            with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zout:
                all_items = zin.infolist()
                total = len(all_items)
                for i, item in enumerate(all_items):
                    if item.filename not in deletions:
                        data = zin.read(item.filename)
                        zout.writestr(item, data)
                    progress_cb(i + 1, total, f"{'Keeping' if item.filename not in deletions else 'Removing'}: {item.filename}")

    def _execute_tar_deletions(self, path, tmp, deletions, progress_cb, path_lower, cancel_event=None):
        if path_lower.endswith('.tar.zst'):
            tmpdir = tempfile.mkdtemp()
            try:
                proc = subprocess.Popen(['tar', '--zstd', '-xf', path, '-C', tmpdir])
                self._track_subprocess_pid(proc.pid)
                try:
                    if proc.wait(timeout=900) != 0:
                        raise RuntimeError("tar extract failed")
                finally:
                    self._untrack_subprocess_pid(proc.pid)
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("Cancelled")
                for name in deletions:
                    fp = os.path.join(tmpdir, name)
                    if os.path.exists(fp):
                        if os.path.isdir(fp):
                            shutil.rmtree(fp)
                        else:
                            os.remove(fp)
                proc = subprocess.Popen(['tar', '--zstd', '-cf', tmp, '-C', tmpdir, '.'])
                self._track_subprocess_pid(proc.pid)
                try:
                    if proc.wait(timeout=900) != 0:
                        raise RuntimeError("tar compress failed")
                finally:
                    self._untrack_subprocess_pid(proc.pid)
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("Cancelled")
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
            return

        _write_modes = {
            '.tar': 'w:',
            '.tar.gz': 'w:gz', '.tgz': 'w:gz',
            '.tar.bz2': 'w:bz2', '.tbz2': 'w:bz2', '.tbz': 'w:bz2',
            '.tar.xz': 'w:xz', '.txz': 'w:xz',
        }
        write_mode = 'w:'
        for ext, mode in _write_modes.items():
            if path_lower.endswith(ext):
                write_mode = mode
                break

        with tarfile.open(path, 'r') as tar_in:
            with tarfile.open(tmp, write_mode) as tar_out:
                members = tar_in.getmembers()
                total = len(members)
                for i, member in enumerate(members):
                    if member.name not in deletions:
                        if member.isfile():
                            f = tar_in.extractfile(member)
                            tar_out.addfile(member, f)
                        else:
                            tar_out.addfile(member)
                    progress_cb(i + 1, total, f"{'Keeping' if member.name not in deletions else 'Removing'}: {member.name}")

    def _execute_7z_deletions(self, path, tmp, deletions, progress_cb, cancel_event=None):
        shutil.copy2(path, tmp)
        total = len(deletions)
        for i, name in enumerate(deletions):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Cancelled")
            proc = subprocess.Popen(['7z', 'd', tmp, name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._track_subprocess_pid(proc.pid)
            try:
                proc.wait(timeout=300)
            finally:
                self._untrack_subprocess_pid(proc.pid)
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Cancelled")
            progress_cb(i + 1, total, f"Removed: {name}")

    def _execute_rar_deletions(self, path, tmp, deletions, progress_cb, cancel_event=None):
        shutil.copy2(path, tmp)
        total = len(deletions)
        for i, name in enumerate(deletions):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Cancelled")
            proc = subprocess.Popen(['rar', 'd', tmp, name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._track_subprocess_pid(proc.pid)
            try:
                proc.wait(timeout=300)
            finally:
                self._untrack_subprocess_pid(proc.pid)
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Cancelled")
            progress_cb(i + 1, total, f"Removed: {name}")

    def on_archive_info(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return

        info = (
            f"<b>Archive Information</b>\n\n"
            f"Path: {self.archive_path}\n"
            f"Size: {self._format_size(os.path.getsize(self.archive_path))}\n"
            f"Files: {len(self.archive_entries)}\n"
            f"Format: {self._identify_format()}\n"
            f"Modified: {self._format_time(os.path.getmtime(self.archive_path))}\n"
        )

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
        )
        dialog.set_markup(info)
        dialog.run()
        dialog.destroy()

    def on_archive_properties(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return
        tc = getattr(self, '_loaded_total_compressed', None)
        dialog = ArchivePropertiesDialog(self, self.archive_path, self.archive_entries, total_compressed=tc)
        dialog.run()
        dialog.destroy()

    def on_mount_archive(self, widget=None):
        if IS_WINDOWS:
            self._show_info("Not available",
                "Archive mounting (FUSE) is not available on Windows.\n"
                "Extract the archive to browse its contents instead.")
            return
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return
        if self._mount_point is not None:
            self._show_info("Already mounted", f"Archive is mounted at:\n{self._mount_point}")
            return
        if not archivemount.HAS_FUSE:
            if not self._ensure_dependency('fusepy', 'Python FUSE bindings (fusepy)'):
                return
            import importlib
            import sys
            for mod in list(sys.modules.keys()):
                if 'fuse' in mod:
                    del sys.modules[mod]
            _fuse_loaded = False
            for _mod_name in ('fuse', 'fusepy'):
                try:
                    _fuse_mod = __import__(_mod_name)
                    archivemount._FUSE = _fuse_mod.FUSE
                    archivemount._Operations = _fuse_mod.Operations
                    archivemount._FUSE_ERROR = _fuse_mod.FuseOSError
                    archivemount.HAS_FUSE = True
                    _fuse_loaded = True
                    break
                except ImportError:
                    continue
            if not _fuse_loaded:
                self._show_error("fusepy not loadable",
                    "fusepy installed but not loadable.\n"
                    "Try: pip install fusepy --upgrade")
                return

        self._do_mount()

    def _do_mount(self):
        tmpdir = tempfile.mktemp(prefix="stuffedbeaver_")
        try:
            mount_archive(self.archive_path, tmpdir, password=self._archive_password)
            self._mount_point = tmpdir
            self._set_status(f"Mounted at {tmpdir}")
            self._update_ui_state()
            self._show_info("Mounted",
                f"Archive mounted at:\n{tmpdir}\n\n"
                "Browse it like a regular folder.\n"
                "Click Unmount when done.")
        except Exception as e:
            shutil.rmtree(tmpdir, ignore_errors=True)
            self._show_error("Mount failed", str(e))

    def on_unmount_archive(self, widget=None):
        if self._mount_point is None:
            return
        mp = self._mount_point
        self._mount_point = None
        self._update_ui_state()
        if unmount_archive(mp):
            self._set_status("Unmounted")
            shutil.rmtree(mp, ignore_errors=True)
        else:
            self._mount_point = mp
            self._update_ui_state()
            self._show_error("Unmount failed",
                "Could not unmount. Try: fusermount -u " + mp)

    def on_search_archive(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return
        dialog = SearchDialog(
            self, self.archive_path, self.archive_entries,
            password=self._archive_password
        )
        dialog.run()
        dialog.destroy()

    def on_convert_this_archive(self, widget=None):
        if not self.archive_path:
            self._show_error("No archive", "Open an archive first")
            return
        dialog = BatchConvertDialog(
            self,
            options_callback=self._batch_convert_options_callback,
            prepopulate_archive=self.archive_path,
        )
        if dialog.run() == Gtk.ResponseType.OK:
            config = dialog.get_config()
            dialog.destroy()
            self._run_batch_convert(config)
        else:
            dialog.destroy()

    def on_batch_convert(self, widget=None):
        dialog = BatchConvertDialog(self, options_callback=self._batch_convert_options_callback)
        if dialog.run() == Gtk.ResponseType.OK:
            config = dialog.get_config()
            dialog.destroy()
            self._run_batch_convert(config)
        else:
            dialog.destroy()

    def _batch_convert_options_callback(self, ext, parent=None):
        logger.debug(f"_batch_convert_options_callback: ext={ext!r}, parent={parent}")
        result = self._show_archive_options_dialog("Output Archive Options", ext=ext, parent=parent)
        logger.debug(f"_batch_convert_options_callback: result={result}")
        return result

    def _run_batch_convert(self, config):
        total = len(config['archives'])
        self._start_spinner()
        self._set_title_stuffing()
        self.progress_group.show_operation("Batch format conversion...", num_tasks=1, task_labels=["Converting archives"])
        self._show_progress_window()

        cancel_event = threading.Event()
        self.progress_group.set_cancel_callback(lambda: cancel_event.set())
        self.progress_group.set_force_cancel_callback(lambda: cancel_event.set())

        def progress_cb(current, total, msg):
            if cancel_event.is_set():
                raise RuntimeError("Cancelled")
            self.progress_group.update_overall(current, total, msg)
            self.progress_group.update_task(0, current, total, msg)

        def file_cb(name, cur, tot):
            if cancel_event.is_set():
                raise RuntimeError("Cancelled")
            self.progress_group.update_current_file(name)

        def done_cb(result=None):
            self._stop_spinner()
            self._restore_title()
            if result == "Cancelled":
                self.progress_group.mark_complete(0, False, "Cancelled")
                self._set_status("Batch conversion cancelled")
            else:
                self.progress_group.mark_complete(0, True, "Conversion complete")
                self._set_status("Batch conversion complete")

        if self.damm_cb.get_active() and len(config['archives']) > 1:
            t = threading.Thread(
                target=run_batch_convert_damm,
                args=(config, progress_cb, file_cb, done_cb, cancel_event),
                daemon=True,
            )
        else:
            t = threading.Thread(
                target=run_batch_convert,
                args=(config, progress_cb, file_cb, done_cb, cancel_event),
                daemon=True,
            )
        t.start()

    def on_file_activated(self, view, path, col):
        entry = self.file_store[path]
        name = entry[0]
        for e in self.archive_entries:
            if e.name == name:
                self.detail_buffer.set_text(
                    f"File: {e.name}\n"
                    f"Size: {self._format_size(e.size)}\n"
                    f"Compressed: {self._format_size(e.compressed_size)}\n"
                    f"Ratio: {e.ratio}\n"
                    f"Method: {ZIP_METHOD_NAMES.get(e.method, str(e.method)) if e.method is not None else 'N/A'}\n"
                    f"CRC32: {'N/A' if e.crc is None else format(e.crc, '08X')}"
                )
                break

    def on_about(self, widget=None):
        dialog = Gtk.Dialog(
            title="About Stuffed Beaver",
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
        )
        dialog.set_default_size(520, 480)
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)

        vbox = dialog.get_content_area()
        vbox.set_spacing(6)
        vbox.set_margin_start(16)
        vbox.set_margin_end(16)
        vbox.set_margin_top(16)
        vbox.set_margin_bottom(16)

        title_label = Gtk.Label()
        title_label.set_markup("<b><big>Stuffed Beaver</big></b>")
        vbox.pack_start(title_label, False, False, 0)

        ver_label = Gtk.Label(label='Version 4.5 "Cobra Chicken"')
        vbox.pack_start(ver_label, False, False, 0)

        comment_label = Gtk.Label(label="stuffed to the rim and dripping")
        vbox.pack_start(comment_label, False, False, 0)

        subtitle_label = Gtk.Label(label="Linux Archive Manager")
        vbox.pack_start(subtitle_label, False, False, 0)

        sep = Gtk.HSeparator()
        vbox.pack_start(sep, False, False, 6)

        credits_label = Gtk.Label()
        credits_label.set_markup("<b>Credits</b>")
        vbox.pack_start(credits_label, False, False, 0)

        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(220)
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        buf = Gtk.TextBuffer()
        buf.set_text(
            "Interface\n"
            "  Hakim Industries\n"
            "\n"
            "External Tools\n"
            "  7-Zip (7z, zip, rar, iso, wim, ...) — Igor Pavlov\n"
            "  RAR/UnRAR (rar, cbr) — Eugene Roshal (RARLAB)\n"
            "  GNU tar (tar, tar.gz, tar.bz2, ...) — John Gilmore, David MacKenzie\n"
            "  gzip / pigz (.gz) — Jean-loup Gailly, Mark Adler\n"
            "  bzip2 / pbzip2 (.bz2) — Julian Seward, Jeff Gilchrist\n"
            "  XZ / LZMA (.xz, .lzma) — Lasse Collin, Igor Pavlov\n"
            "  Zstandard (.zst) — Yann Collet (Meta)\n"
            "  LZip (.lz) — Antonio Diaz Diaz\n"
            "  Unix Compress (.Z) — Joe Orost, James Woods, Thomas Fine\n"
            "  CPIO (.cpio) — GNU Project\n"
            "  ARJ (.arj) — ARJ Software\n"
            "  ZOO (.zoo) — Rahul Dhesi\n"
            "  LHA/LZH (.lzh) — Haruyasu Yoshizaki\n"
            "  DEB (.deb) — Ian Jackson (Debian Project)\n"
            "  RPM (.rpm) — Red Hat / RPM Project\n"
            "  ISO (.iso) — Jorg Schilling, Thomas Schleux\n"
            "  SquashFS (.squashfs) — Phillip Lougher\n"
            "  genisoimage — Debian CD Team\n"
            "  xorriso — Thomas Schleux\n"
            "  DMS (.dms) — Fabio Riccardi / Amiga community\n"
            "  FUSE / fusermount — Miklos Szeredi\n"
            "\n"
            "Python Libraries\n"
            "  zipfile, tarfile, gzip, bz2, lzma, zlib — Python Software Foundation\n"
            "  rarfile (.rar) — Mats Viklund, Christian Heimes\n"
            "  patool (fallback) — Thomas Waldmann\n"
            "  pycryptodome (AES) — Helder Egipto (Legrandin)\n"
            "  ncompress (.Z) — ncompress project\n"
            "  pycdlib (ISO) — Chris Lalancette\n"
            "  fusepy (FUSE) — Niklas Sombert\n"
            "  GTK 3 / PyGObject — GTK Project, GNOME Foundation\n"
        )
        tv = Gtk.TextView.new_with_buffer(buf)
        tv.set_editable(False)
        tv.set_cursor_visible(False)
        tv.set_wrap_mode(Gtk.WrapMode.WORD)
        tv.set_margin_start(6)
        tv.set_margin_end(6)
        tv.set_margin_top(6)
        tv.set_margin_bottom(6)
        sw.add(tv)
        vbox.pack_start(sw, True, True, 0)

        copy_label = Gtk.Label(label="\xc2\xa9 2026 Hakim Industries")
        vbox.pack_start(copy_label, False, False, 0)

        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def on_formats(self, widget=None):
        lines = ['<b>Supported Archive Formats</b>\n']
        for fmt_name, fmt_info in ARCHIVE_FORMATS.items():
            exts = ', '.join(fmt_info['extensions'])
            lines.append(f"<b>{fmt_name}</b> ({exts})")
        text = '\n'.join(lines)

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            destroy_with_parent=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
        )
        dialog.set_markup(text)
        dialog.run()
        dialog.destroy()

    def on_quit(self, widget=None, event=None):
        unmount_all()
        Gtk.main_quit()

    def on_mode_standard(self, widget=None):
        self.mode = "standard"
        self.mode_notebook.set_current_page(0)
        self._set_status("Standard mode")
        self.btn_wizard.set_label("Wizard")

    def on_mode_wizard(self, widget=None):
        self.mode = "wizard"
        self.mode_notebook.set_current_page(1)
        self.wizard_notebook.set_current_page(0)
        self.wiz_back.set_sensitive(False)
        self.wiz_next.set_sensitive(True)
        self._set_status("Wizard mode")
        self.btn_wizard.set_label("Standard")
        self.wizard_data = {}
        self.wiz_file_chooser.set_action(Gtk.FileChooserAction.OPEN)
        if self.archive_path:
            self.wiz_file_chooser.set_filename(self.archive_path)
        self.wiz_files_list.clear()

    def on_wizard_back(self, widget=None):
        page = self.wizard_notebook.get_current_page()
        if page > 0:
            prev = page - 1
            if prev == 3 and self.wizard_data.get('operation') == 'repair':
                prev = 2
            self.wizard_notebook.set_current_page(prev)
            self.wiz_next.set_sensitive(True)
            if prev == 0:
                self.wiz_back.set_sensitive(False)

    def on_wizard_next(self, widget=None):
        page = self.wizard_notebook.get_current_page()

        if page == 0:
            self.wizard_notebook.set_current_page(1)
            self.wiz_back.set_sensitive(True)
        elif page == 1:
            if self.wiz_op_extract.get_active():
                self.wizard_data['operation'] = 'extract'
            elif self.wiz_op_create.get_active():
                self.wizard_data['operation'] = 'create'
                self.wiz_file_chooser.set_action(Gtk.FileChooserAction.SAVE)
            elif self.wiz_op_repair.get_active():
                self.wizard_data['operation'] = 'repair'
            else:
                self.wizard_data['operation'] = 'test'
            self.wizard_notebook.set_current_page(2)
        elif page == 2:
            path = self.wiz_file_chooser.get_filename()
            if not path and self.wiz_files_list.iter_n_children(None) == 0:
                self._show_error("No selection", "Please select files or an archive")
                return
            self.wizard_data['path'] = path
            if self.wizard_data.get('operation') == 'repair':
                self.wizard_notebook.set_current_page(4)
                self.wiz_back.set_sensitive(False)
                self.wiz_next.set_sensitive(False)
                self.wiz_cancel.set_sensitive(False)
                self._run_wizard_operation()
            else:
                self._update_wizard_options_ghosting(os.path.splitext(path)[1] if path else None)
                self.wizard_notebook.set_current_page(3)
        elif page == 3:
            self.wizard_data['dest'] = self.wiz_dest_chooser.get_filename()
            self.wizard_data['password'] = self.wiz_password.get_text()
            self.wizard_data['compression_level'] = int(self.wiz_compression.get_value())
            self.wizard_data['encryption_method'] = 'aes256' if self.wiz_encryption.get_active() == 1 else 'zipcrypto'
            self.wizard_data['solid'] = self.wiz_solid.get_active()
            self.wizard_data['split_volumes'] = self.wiz_split.get_active()
            self.wizard_data['volume_size'] = int(self.wiz_vol_spin.get_value())
            self.wizard_data['volume_unit'] = self.wiz_vol_unit.get_active_text()
            self.wizard_data['recovery_record'] = self.wiz_rr.get_active()
            self.wizard_data['recovery_record_pct'] = int(self.wiz_rr_pct.get_value())
            self.wizard_data['overwrite'] = self.wiz_overwrite.get_active()
            self.wizard_data['recurse'] = self.wiz_recurse.get_active()
            self.wizard_notebook.set_current_page(4)
            self.wiz_back.set_sensitive(False)
            self.wiz_next.set_sensitive(False)
            self.wiz_cancel.set_sensitive(False)
            self._run_wizard_operation()
        elif page == 4:
            self.wizard_notebook.set_current_page(5)
            self.wiz_next.set_label("_Finish")
            self.wiz_next.set_sensitive(True)
            self.wiz_back.set_sensitive(True)
        elif page == 5:
            self.on_mode_standard(None)

    def on_wizard_browse(self, widget=None):
        op = self.wizard_data.get('operation', 'extract')
        if op in ('extract', 'test', 'repair'):
            dialog = Gtk.FileChooserDialog(
                title="Select archive",
                transient_for=self,
                action=Gtk.FileChooserAction.OPEN,
            )
            filt = Gtk.FileFilter()
            filt.set_name("Archives")
            for ext in [e for fmt in ARCHIVE_FORMATS.values() for e in fmt['extensions']]:
                filt.add_pattern(f"*{ext}")
            dialog.add_filter(filt)
        else:
            dialog = Gtk.FileChooserDialog(
                title="Save archive as",
                transient_for=self,
                action=Gtk.FileChooserAction.SAVE,
            )

        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OK, Gtk.ResponseType.OK)

        if dialog.run() == Gtk.ResponseType.OK:
            path = dialog.get_filename()
            self.wiz_file_chooser.set_filename(path)
        dialog.destroy()

    def on_wizard_add_files(self, widget=None):
        dialog = Gtk.FileChooserDialog(
            title="Add files",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.set_select_multiple(True)
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

        if dialog.run() == Gtk.ResponseType.OK:
            for f in dialog.get_filenames():
                if not os.path.exists(f):
                    continue
                sz = self._format_size(os.path.getsize(f))
                self.wiz_files_list.append([f, sz])
        dialog.destroy()

    def on_wizard_add_folder(self, widget=None):
        dialog = Gtk.FileChooserDialog(
            title="Add folder contents",
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

        if dialog.run() == Gtk.ResponseType.OK:
            root = dialog.get_filename()
            dialog.destroy()
            for dirpath, dirnames, filenames in os.walk(root):
                for fn in filenames:
                    full = os.path.join(dirpath, fn)
                    if not os.path.exists(full):
                        continue
                    sz = self._format_size(os.path.getsize(full))
                    self.wiz_files_list.append([full, sz])
        else:
            dialog.destroy()

    def _run_wizard_operation(self):
        op = self.wizard_data.get('operation')
        self._start_spinner()
        if op == 'extract':
            self._set_title_unstuffing()
        elif op == 'create':
            self._set_title_stuffing()
        self.wiz_progress.show_operation(f"Wizard: {op.title()}...", num_tasks=1, task_labels=[f"Wizard: {op.title()}"])
        self.wiz_progress.show_all()

        def callback(success, result):
            self._stop_spinner()
            self._restore_title()
            if success:
                self.wiz_progress.mark_complete(0, True, "Done")
                self.wiz_result_label.set_text(f"Operation '{op}' completed successfully!")
                self.wiz_result_detail.set_text(str(result) if result else "")
            else:
                self.wiz_progress.mark_complete(0, False, result)
                self.wiz_result_label.set_text(f"Operation failed!")
                self.wiz_result_detail.set_text(result or "Unknown error")
            self.wiz_next.set_label("_Finish")
            self.wiz_next.set_sensitive(True)
            self.wiz_back.set_sensitive(True)
            self.wiz_cancel.set_sensitive(True)

        if op == 'extract':
            self._wizard_extract(callback)
        elif op == 'create':
            self._wizard_create(callback)
        elif op == 'test':
            self._wizard_test(callback)
        elif op == 'repair':
            self._wizard_repair(callback)

    def _wizard_extract(self, callback):
        path = self.wizard_data.get('path')
        dest = self.wizard_data.get('dest') or os.path.dirname(path)
        pw = self.wizard_data.get('password')

        def do_extract(password):
            try:
                arc = get_archive_for_path(path, password=password)
                arc.open()
                entries = arc.list_contents()
                total = len(entries)
                for i, entry in enumerate(entries):
                    arc.extract(members=[entry.name], dest=dest)
                    GLib.idle_add(
                        self.wiz_progress.update_task, 0,
                        i + 1, total, f"Extracting: {entry.name}"
                    )
                    GLib.idle_add(
                        self.wiz_progress.update_overall,
                        i + 1, total
                    )
                    time.sleep(0.02)
                arc.close()
                GLib.idle_add(callback, True, f"{total} files extracted to {dest}")
            except Exception as e:
                GLib.idle_add(callback, False, str(e))

        def run():
            try:
                actual_pw = pw or None
                if not actual_pw:
                    arc = get_archive_for_path(path)
                    arc.open()
                    entries = arc.list_contents()
                    arc.close()
                    supports_enc = path.lower().endswith(('.rar', '.cbr', '.7z', '.zip', '.cbz'))
                    if not entries and supports_enc:
                        result = []
                        ev = threading.Event()
                        GLib.idle_add(self._prompt_password_and_continue, result, ev)
                        ev.wait()
                        if result:
                            actual_pw = result[0]
                do_extract(actual_pw)
            except Exception as e:
                GLib.idle_add(callback, False, str(e))

        t = threading.Thread(target=run, daemon=True)
        t.start()

    def _prompt_password_and_continue(self, result, event):
        pw = self._prompt_password()
        if pw:
            result.append(pw)
        event.set()
        return False

    def _wizard_create(self, callback):
        files = [self.wiz_files_list[p][0] for p in range(self.wiz_files_list.iter_n_children(None))]
        path = self.wizard_data.get('path')
        opts = ArchiveOptions.from_dict(self.wizard_data)
        parallel = self.damm_cb.get_active()

        def run():
            try:
                total = len(files)
                GLib.idle_add(
                    self.wiz_progress.update_overall, 0, total
                )
                create_archive(
                    path, files,
                    arcname_cb=lambda p: os.path.basename(p),
                    progress_cb=lambda c, t, m: GLib.idle_add(self.wiz_progress.update_task, 0, c, t, m),
                    options=opts,
                    parallel=parallel,
                )
                GLib.idle_add(callback, True, f"Created {path} with {total} files")
            except Exception as e:
                GLib.idle_add(callback, False, str(e))

        t = threading.Thread(target=run, daemon=True)
        t.start()

    def _wizard_test(self, callback):
        path = self.wizard_data.get('path')
        pw = self.wizard_data.get('password')

        def do_test(password):
            try:
                arc = get_archive_for_path(path, password=password)
                arc.open()
                entries = arc.list_contents()
                total = len(entries)
                ok = 0
                for i, entry in enumerate(entries):
                    try:
                        arc.test()
                        ok += 1
                    except Exception:
                        pass
                    GLib.idle_add(
                        self.wiz_progress.update_task, 0,
                        i + 1, total, f"Testing: {entry.name}"
                    )
                    GLib.idle_add(
                        self.wiz_progress.update_overall,
                        i + 1, total
                    )
                    time.sleep(0.02)
                arc.close()
                GLib.idle_add(callback, True, f"{ok}/{total} files OK")
            except Exception as e:
                GLib.idle_add(callback, False, str(e))

        def run():
            try:
                actual_pw = pw or None
                if not actual_pw:
                    arc = get_archive_for_path(path)
                    arc.open()
                    entries = arc.list_contents()
                    arc.close()
                    supports_enc = path.lower().endswith(('.rar', '.cbr', '.7z', '.zip', '.cbz'))
                    if not entries and supports_enc:
                        result = []
                        ev = threading.Event()
                        GLib.idle_add(self._prompt_password_and_continue, result, ev)
                        ev.wait()
                        if result:
                            actual_pw = result[0]
                do_test(actual_pw)
            except Exception as e:
                GLib.idle_add(callback, False, str(e))

        t = threading.Thread(target=run, daemon=True)
        t.start()

    def _wizard_repair(self, callback):
        path = self.wizard_data.get('path')

        def run():
            try:
                arc = get_archive_for_path(path)
                arc.open()
                arc.repair()
                arc.close()
                GLib.idle_add(self.wiz_progress.update_task, 0, 1, 1, "Repair complete")
                GLib.idle_add(callback, True, f"Repaired: {path}")
            except Exception as e:
                GLib.idle_add(callback, False, str(e))

        t = threading.Thread(target=run, daemon=True)
        t.start()

    def on_all_complete(self, progress_group):
        self._stop_spinner()
        self._restore_title()
        GLib.timeout_add(3000, self._hide_progress)

    def _hide_progress(self):
        self._hide_progress_window()
        if self._progress_detached:
            self._attach_progress()
        return False

    def _format_size(self, size):
        if size is None:
            return "-"
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size < 1024:
                return f"{size:.1f} {unit}" if unit != 'B' else f"{size} B"
            size /= 1024
        return f"{size:.1f} PB"

    def _format_time(self, t):
        if t is None:
            return "-"
        if isinstance(t, (int, float)):
            return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(t, tuple):
            return f"{t[0]:04d}-{t[1]:02d}-{t[2]:02d} {t[3]:02d}:{t[4]:02d}:{t[5]:02d}"
        return str(t)

    def _identify_format(self):
        path_lower = self.archive_path.lower()
        for fmt_name, fmt_info in ARCHIVE_FORMATS.items():
            for ext in fmt_info['extensions']:
                if path_lower.endswith(ext):
                    return fmt_name
        return "Unknown"


class ArchivePropertiesDialog(Gtk.Dialog):
    def __init__(self, parent, archive_path, entries, total_compressed=None):
        super().__init__(
            title="Archive Properties",
            transient_for=parent,
            modal=True,
            destroy_with_parent=True,
        )
        self.set_default_size(500, 400)
        self._archive_path = archive_path
        self._parent = parent
        self._comment_changed = False

        self.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        self.add_button(Gtk.STOCK_OK, Gtk.ResponseType.OK)

        vbox = self.get_content_area()
        vbox.set_spacing(8)
        vbox.set_margin_start(12)
        vbox.set_margin_end(12)
        vbox.set_margin_top(12)
        vbox.set_margin_bottom(12)

        info_frame = Gtk.Frame(label="Information")
        info_vbox = Gtk.VBox(spacing=4)
        info_vbox.set_margin_start(8)
        info_vbox.set_margin_end(8)
        info_vbox.set_margin_top(8)
        info_vbox.set_margin_bottom(8)

        path_label = Gtk.Label(label=f"Path: {archive_path}", xalign=0)
        path_label.set_line_wrap(True)
        path_label.set_selectable(True)
        info_vbox.pack_start(path_label, False, False, 0)

        fmt = parent._identify_format()
        total_size = sum(e.size for e in entries)
        if total_compressed is None:
            total_compressed = sum((e.compressed_size or 0) for e in entries)
        info_vbox.pack_start(
            Gtk.Label(label=f"Format: {fmt}", xalign=0), False, False, 0)
        info_vbox.pack_start(
            Gtk.Label(label=f"Files: {len(entries)}", xalign=0), False, False, 0)
        info_vbox.pack_start(
            Gtk.Label(label=f"Size: {parent._format_size(total_size)}", xalign=0), False, False, 0)
        info_vbox.pack_start(
            Gtk.Label(label=f"Packed: {parent._format_size(total_compressed)}", xalign=0), False, False, 0)

        info_frame.add(info_vbox)
        vbox.pack_start(info_frame, False, False, 0)

        comment_frame = Gtk.Frame(label="Comment")
        comment_vbox = Gtk.VBox(spacing=4)
        comment_vbox.set_margin_start(8)
        comment_vbox.set_margin_end(8)
        comment_vbox.set_margin_top(8)
        comment_vbox.set_margin_bottom(8)

        ext = os.path.splitext(archive_path)[1].lower()
        self._supports_comment = ext in ('.zip', '.cbz')

        if self._supports_comment:
            self.comment_buffer = Gtk.TextBuffer()
            try:
                arc = get_archive_for_path(archive_path, password=parent._archive_password)
                arc.open()
                existing = arc.get_comment()
                arc.close()
                self.comment_buffer.set_text(existing or "")
            except Exception:
                self.comment_buffer.set_text("")

            self.comment_view = Gtk.TextView.new_with_buffer(self.comment_buffer)
            self.comment_view.set_wrap_mode(Gtk.WrapMode.WORD)
            self.comment_view.set_margin_start(4)
            self.comment_view.set_margin_end(4)
            self.comment_view.set_margin_top(4)
            self.comment_view.set_margin_bottom(4)

            sw = Gtk.ScrolledWindow()
            sw.set_min_content_height(120)
            sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            sw.add(self.comment_view)
            comment_vbox.pack_start(sw, True, True, 0)

            self.comment_buffer.connect("changed", lambda b: setattr(self, '_comment_changed', True))
        else:
            not_supported = Gtk.Label(
                label="Comments are not supported for this archive format.",
                xalign=0)
            not_supported.set_margin_top(20)
            not_supported.set_margin_bottom(20)
            comment_vbox.pack_start(not_supported, True, True, 0)

        comment_frame.add(comment_vbox)
        vbox.pack_start(comment_frame, True, True, 0)

        self.show_all()

    def _save_comment(self):
        if not self._supports_comment or not self._comment_changed:
            return True
        try:
            import tempfile, shutil
            tmp = tempfile.mktemp(suffix='.zip')
            shutil.copy2(self._archive_path, tmp)
            with zipfile.ZipFile(tmp, 'a') as zf:
                text = self.comment_buffer.get_text(
                    self.comment_buffer.get_start_iter(),
                    self.comment_buffer.get_end_iter(),
                    include_hidden_chars=False,
                )
                zf.comment = text.encode('utf-8') if text else b''
            shutil.move(tmp, self._archive_path)
            return True
        except Exception as e:
            self._parent._show_error("Failed to save comment", str(e))
            return False

    def run(self):
        response = super().run()
        if response == Gtk.ResponseType.OK:
            self._save_comment()
        self.destroy()


def setup_logging(debug=False, log_file=None):
    log_dir = os.path.expanduser("~/.config/arcman")
    os.makedirs(log_dir, exist_ok=True)
    log_path = log_file or os.path.join(log_dir, "debug.log")

    level = logging.DEBUG if debug else logging.WARNING
    handlers = [logging.FileHandler(log_path, mode='w')]
    if debug:
        handlers.append(logging.StreamHandler(sys.stderr))

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s.%(funcName)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )

    if debug:
        logger.info("=" * 60)
        logger.info("Stuffed Beaver debug logging started (level=DEBUG)")
        logger.info(f"Log file: {log_path}")
        logger.info(f"Python: {sys.version}")
        logger.info("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Stuffed Beaver - Archive Manager")
    parser.add_argument('-d', '--debug', action='store_true', help='Enable debug logging')
    parser.add_argument('--log-file', help='Path to log file (default: ~/.config/arcman/debug.log)')
    args = parser.parse_args()
    setup_logging(debug=args.debug, log_file=args.log_file)

    if not IS_WINDOWS and not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
        logger.error("No display server found")
        print("No display server found. Stuffed Beaver requires a graphical environment.")
        print("Run with: python3 arcman.py")
        sys.exit(1)

    logger.info("Starting Stuffed Beaver")
    try:
        app = ArchiveManager()
        app.show_all()
        Gtk.main()
    except KeyboardInterrupt:
        logger.info("Stuffed Beaver terminated by user")
        pass
    except Exception:
        logger.critical("Unhandled exception", exc_info=True)
        raise


if __name__ == "__main__":
    main()
