import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib

import os
import sys
import logging
import threading
import tempfile
import shutil
import time

logger = logging.getLogger(__name__)

from archiver import create_archive, get_archive_for_path, ArchiveOptions
from formats import ARCHIVE_FORMATS, format_extensions_display


class BatchConvertDialog(Gtk.Dialog):
    def __init__(self, parent, options_callback=None, prepopulate_archive=None):
        super().__init__(
            title="Batch Format Conversion",
            transient_for=parent,
            modal=True,
            destroy_with_parent=True,
        )
        self.set_default_size(600, 550)
        self._parent = parent
        self._options_callback = options_callback
        self._options = ArchiveOptions()

        self.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        self.add_button(Gtk.STOCK_OK, Gtk.ResponseType.OK)
        ok_btn = self.get_widget_for_response(Gtk.ResponseType.OK)
        ok_btn.set_label("Convert")
        ok_btn.set_sensitive(False)

        vbox = self.get_content_area()
        vbox.set_spacing(6)
        vbox.set_margin_start(10)
        vbox.set_margin_end(10)
        vbox.set_margin_top(10)
        vbox.set_margin_bottom(10)

        src_frame = Gtk.Frame(label="Source Archives")
        src_vbox = Gtk.VBox(spacing=4)
        src_vbox.set_margin_start(6)
        src_vbox.set_margin_end(6)
        src_vbox.set_margin_top(6)
        src_vbox.set_margin_bottom(6)

        self.src_store = Gtk.ListStore(str, str, str)
        self.src_view = Gtk.TreeView(model=self.src_store)
        cols = [
            ("Archive", 0, 300),
            ("Size", 1, 80),
            ("Format", 2, 100),
        ]
        for title, col_idx, width in cols:
            renderer = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(title, renderer, text=col_idx)
            col.set_resizable(True)
            col.set_min_width(width)
            self.src_view.append_column(col)

        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(150)
        sw.add(self.src_view)
        src_vbox.pack_start(sw, True, True, 0)

        btn_hbox = Gtk.HBox(spacing=4)
        add_btn = Gtk.Button(label="Add Archives...")
        add_btn.connect("clicked", self._on_add)
        clear_btn = Gtk.Button(label="Clear All")
        clear_btn.connect("clicked", lambda w: self.src_store.clear())
        btn_hbox.pack_start(add_btn, False, False, 0)
        btn_hbox.pack_start(clear_btn, False, False, 0)
        src_vbox.pack_start(btn_hbox, False, False, 0)

        src_frame.add(src_vbox)
        vbox.pack_start(src_frame, True, True, 0)

        opt_frame = Gtk.Frame(label="Output Options")
        opt_vbox = Gtk.VBox(spacing=4)
        opt_vbox.set_margin_start(6)
        opt_vbox.set_margin_end(6)
        opt_vbox.set_margin_top(6)
        opt_vbox.set_margin_bottom(6)

        fmt_hbox = Gtk.HBox(spacing=8)
        fmt_hbox.pack_start(Gtk.Label(label="Output format:"), False, False, 0)
        self.fmt_combo = Gtk.ComboBoxText()
        self._fmt_map = []
        for fmt_name, fmt_info in ARCHIVE_FORMATS.items():
            if fmt_info.get('can_create'):
                desc = fmt_info['description']
                exts = format_extensions_display(fmt_info['extensions'])
                label = f"{desc} ({exts})"
                self.fmt_combo.append_text(label)
                self._fmt_map.append((fmt_name, fmt_info['extensions'][0]))
        self.fmt_combo.set_active(0)
        fmt_hbox.pack_start(self.fmt_combo, True, True, 0)
        opt_vbox.pack_start(fmt_hbox, False, False, 0)

        dst_hbox = Gtk.HBox(spacing=8)
        dst_hbox.pack_start(Gtk.Label(label="Destination:"), False, False, 0)
        self.dst_chooser = Gtk.FileChooserButton(
            title="Destination folder",
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        self.dst_chooser.set_current_folder(os.path.expanduser("~"))
        dst_hbox.pack_start(self.dst_chooser, True, True, 0)
        opt_vbox.pack_start(dst_hbox, False, False, 0)

        self.overwrite_cb = Gtk.CheckButton(label="Overwrite existing files")
        self.overwrite_cb.set_active(True)
        opt_vbox.pack_start(self.overwrite_cb, False, False, 0)

        opts_hbox = Gtk.HBox(spacing=8)
        self.options_btn = Gtk.Button(label="Options...")
        self.options_btn.set_tooltip_text("Configure compression, encryption, and advanced settings")
        self.options_btn.connect("clicked", self._on_options)
        self.options_label = Gtk.Label(label="Default options")
        self.options_label.set_xalign(0)
        opts_hbox.pack_start(self.options_btn, False, False, 0)
        opts_hbox.pack_start(self.options_label, True, True, 0)
        opt_vbox.pack_start(opts_hbox, False, False, 0)

        opt_frame.add(opt_vbox)
        vbox.pack_start(opt_frame, False, False, 0)

        self.src_store.connect("row-inserted", lambda *a: self._update_ok())
        self.src_store.connect("row-deleted", lambda *a: self._update_ok())

        if prepopulate_archive:
            self._add_single_archive(prepopulate_archive)

        self.show_all()

    def _add_single_archive(self, path):
        if os.path.exists(path):
            existing = set()
            for row in self.src_store:
                existing.add(row[0])
            if path not in existing:
                sz = self._format_size(os.path.getsize(path))
                fmt = self._identify_format(path)
                self.src_store.append([path, sz, fmt])

    def _update_ok(self):
        ok = self.src_store.iter_n_children(None) > 0
        ok_btn = self.get_widget_for_response(Gtk.ResponseType.OK)
        if ok_btn:
            ok_btn.set_sensitive(ok)

    def _on_add(self, widget):
        dialog = Gtk.FileChooserDialog(
            title="Select archives to convert",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.set_select_multiple(True)
        dialog.add_button(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL)
        dialog.add_button(Gtk.STOCK_OPEN, Gtk.ResponseType.OK)

        filt = Gtk.FileFilter()
        filt.set_name("All supported archives")
        from formats import get_extensions_list
        for ext in get_extensions_list():
            filt.add_pattern(f"*{ext}")
        dialog.add_filter(filt)

        filt_all = Gtk.FileFilter()
        filt_all.set_name("All files")
        filt_all.add_pattern("*")
        dialog.add_filter(filt_all)

        if dialog.run() == Gtk.ResponseType.OK:
            existing = set()
            for row in self.src_store:
                existing.add(row[0])
            for f in dialog.get_filenames():
                if f not in existing:
                    sz = self._format_size(os.path.getsize(f))
                    fmt = self._identify_format(f)
                    self.src_store.append([f, sz, fmt])
        dialog.destroy()

    def _format_size(self, size):
        if size is None:
            return "-"
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size < 1024:
                return f"{size:.1f} {unit}" if unit != 'B' else f"{size} B"
            size /= 1024
        return f"{size:.1f} TB"

    def _identify_format(self, path):
        path_lower = path.lower()
        for fmt_name, fmt_info in ARCHIVE_FORMATS.items():
            for ext in fmt_info['extensions']:
                if path_lower.endswith(ext):
                    return fmt_name
        return "Unknown"

    def _on_options(self, widget):
        logger.debug("BatchConvertDialog._on_options called")
        if not self._options_callback:
            logger.warning("_on_options: no options_callback set")
            return
        sel = self.fmt_combo.get_active()
        logger.debug(f"_on_options: combo sel={sel}, fmt_map len={len(self._fmt_map)}")
        if sel < 0:
            logger.warning("_on_options: no format selected")
            return
        _, out_ext = self._fmt_map[sel]
        logger.debug(f"_on_options: ext={out_ext}, calling callback")
        try:
            opts = self._options_callback(out_ext, parent=self)
            logger.debug(f"_on_options: callback returned {type(opts).__name__ if opts else None}")
        except Exception as e:
            logger.error(f"_on_options: callback failed: {e}", exc_info=True)
            return
        if opts:
            self._options = opts
            summary = []
            if opts.compression_level != 5:
                summary.append(f"level {opts.compression_level}")
            if opts.password:
                summary.append("encrypted")
            if opts.solid:
                summary.append("solid")
            if opts.split_volumes:
                summary.append(f"volumes ({opts.volume_size} {opts.volume_unit})")
            if opts.recovery_record:
                summary.append("recovery")
            label = ", ".join(summary) if summary else "Custom options"
            self.options_label.set_text(label)
        else:
            logger.debug("_on_options: user cancelled options dialog")

    def get_config(self):
        sel = self.fmt_combo.get_active()
        _, out_ext = self._fmt_map[sel]
        out_name, _ = self._fmt_map[sel]
        dest = self.dst_chooser.get_filename() or os.path.expanduser("~")
        archives = [row[0] for row in self.src_store]
        return {
            'archives': archives,
            'output_format_name': out_name,
            'output_ext': out_ext,
            'dest': dest,
            'overwrite': self.overwrite_cb.get_active(),
            'options': self._options,
        }


def run_batch_convert_damm(config, progress_cb, file_cb, done_cb, cancel_event=None, max_workers=None):
    """Parallel batch convert using DAMM queue for multi-core throughput."""
    if cancel_event is None:
        cancel_event = threading.Event()
    archives = config['archives']
    out_ext = config['output_ext']
    dest = config['dest']
    overwrite = config.get('overwrite', True)
    total = len(archives)

    if total <= 1:
        run_batch_convert(config, progress_cb, file_cb, done_cb, cancel_event)
        return

    from damm import DAMMQueue

    cancelled = [False]
    damm = DAMMQueue(max_workers=max_workers)
    results_lock = threading.Lock()
    completed = [0]
    failed = [0]

    def make_work_fn(idx, src_path):
        def work_fn(cancel_event=None):
            if cancel_event and cancel_event.is_set():
                cancelled[0] = True
                return
            src_base = os.path.splitext(os.path.basename(src_path))[0]
            out_path = os.path.join(dest, src_base + out_ext)

            GLib.idle_add(progress_cb, idx, total,
                          f"Converting: {os.path.basename(src_path)}")

            if os.path.exists(out_path) and not overwrite:
                base = src_base
                counter = 1
                while os.path.exists(os.path.join(dest, base + out_ext)):
                    base = f"{src_base}_{counter}"
                    counter += 1
                out_path = os.path.join(dest, base + out_ext)

            tmpdir = None
            try:
                tmpdir = tempfile.mkdtemp(prefix="batchconv_")
                arc = get_archive_for_path(src_path)
                arc.open()
                entries = arc.list_contents()
                arc.close()

                extract_dir = os.path.join(tmpdir, "extracted")
                os.makedirs(extract_dir, exist_ok=True)
                arc2 = get_archive_for_path(src_path)
                arc2.open()
                all_names = [e.name for e in entries]
                for i, name in enumerate(all_names):
                    if cancel_event and cancel_event.is_set():
                        cancelled[0] = True
                        return
                    arc2.extract(members=[name], dest=extract_dir)
                    GLib.idle_add(file_cb, name, i + 1, len(all_names))
                arc2.close()

                files_to_add = []
                for dirpath, dirnames, filenames in os.walk(extract_dir):
                    for fn in filenames:
                        full = os.path.join(dirpath, fn)
                        rel = os.path.relpath(full, extract_dir)
                        files_to_add.append((full, rel))
                if not files_to_add:
                    raise RuntimeError(f"No files extracted from {src_path}")

                def arcname_cb(p):
                    for fp, an in files_to_add:
                        if fp == p:
                            return an
                    return os.path.basename(p)

                create_archive(
                    out_path,
                    [fp for fp, an in files_to_add],
                    arcname_cb=arcname_cb,
                    options=config.get('options'),
                    parallel=True,
                )

                with results_lock:
                    completed[0] += 1
                    cur_done = completed[0]
                GLib.idle_add(progress_cb, cur_done, total,
                              f"Done: {os.path.basename(src_path)} -> {os.path.basename(out_path)}")
            except Exception as e:
                with results_lock:
                    failed[0] += 1
                    cur_done = completed[0] + failed[0]
                if not (isinstance(e, RuntimeError) and str(e) == "Cancelled"):
                    logger.error(f"DAMM batch convert failed for {src_path}: {e}")
                GLib.idle_add(progress_cb, cur_done, total,
                              f"FAILED: {os.path.basename(src_path)}: {e}")
            finally:
                if tmpdir:
                    shutil.rmtree(tmpdir, ignore_errors=True)
        return work_fn

    for idx, src_path in enumerate(archives):
        damm.enqueue(make_work_fn(idx, src_path))

    damm.start()
    damm.wait_for_all()
    damm.stop()

    if cancel_event.is_set() or cancelled[0]:
        GLib.idle_add(done_cb, "Cancelled")
    else:
        GLib.idle_add(done_cb, None)


def run_batch_convert(config, progress_cb, file_cb, done_cb, cancel_event=None):
    if cancel_event is None:
        cancel_event = threading.Event()
    archives = config['archives']
    out_ext = config['output_ext']
    dest = config['dest']
    overwrite = config.get('overwrite', True)
    total = len(archives)

    for idx, src_path in enumerate(archives):
        if cancel_event.is_set():
            GLib.idle_add(done_cb, "Cancelled")
            return
        src_base = os.path.splitext(os.path.basename(src_path))[0]
        out_path = os.path.join(dest, src_base + out_ext)
        GLib.idle_add(progress_cb, idx, total, f"Converting: {os.path.basename(src_path)}")

        if os.path.exists(out_path) and not overwrite:
            base = src_base
            counter = 1
            while os.path.exists(os.path.join(dest, base + out_ext)):
                base = f"{src_base}_{counter}"
                counter += 1
            out_path = os.path.join(dest, base + out_ext)

        tmpdir = None
        try:
            tmpdir = tempfile.mkdtemp(prefix="bulkconv_")

            arc = get_archive_for_path(src_path)
            arc.open()
            entries = arc.list_contents()
            arc.close()

            extract_dir = os.path.join(tmpdir, "extracted")
            os.makedirs(extract_dir, exist_ok=True)
            arc2 = get_archive_for_path(src_path)
            arc2.open()
            all_names = [e.name for e in entries]
            for i, name in enumerate(all_names):
                arc2.extract(members=[name], dest=extract_dir)
                GLib.idle_add(file_cb, name, i + 1, len(all_names))
            arc2.close()

            files_to_add = []
            for dirpath, dirnames, filenames in os.walk(extract_dir):
                for fn in filenames:
                    full = os.path.join(dirpath, fn)
                    rel = os.path.relpath(full, extract_dir)
                    files_to_add.append((full, rel))
            if not files_to_add:
                raise RuntimeError(f"No files extracted from {src_path}")

            def arcname_cb(p):
                for fp, an in files_to_add:
                    if fp == p:
                        return an
                return os.path.basename(p)

            create_archive(
                out_path,
                [fp for fp, an in files_to_add],
                arcname_cb=arcname_cb,
                options=config.get('options'),
            )

            GLib.idle_add(progress_cb, idx + 1, total,
                          f"Done: {os.path.basename(src_path)} -> {os.path.basename(out_path)}")
        except Exception as e:
            logger.error(f"Batch convert failed for {src_path}: {e}")
            GLib.idle_add(progress_cb, idx + 1, total,
                          f"FAILED: {os.path.basename(src_path)}: {e}")
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    GLib.idle_add(done_cb, None)
