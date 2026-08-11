import gi

gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib, GObject

import threading


class ProgressBarGroup(Gtk.VBox):
    __gsignals__ = {
        'all-complete': (GObject.SignalFlags.RUN_LAST, None, ()),
        'detach-clicked': (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self, max_bars=2):
        super().__init__(spacing=4)
        self.set_margin_start(8)
        self.set_margin_end(8)
        self.set_margin_top(4)
        self.set_margin_bottom(4)

        self.progress_bars = []
        self.max_bars = max_bars
        self.active_count = 0
        self._lock = threading.Lock()
        self._total_operations = 0
        self._completed_operations = 0
        self._current_file = ""
        self._file_speed = 0.0
        self._cancel_cb = None
        self._force_cancel_cb = None
        self._force_timer_id = None

        self._build_ui()

    def _build_ui(self):
        self.overall_frame = Gtk.Frame(label="Overall Progress")
        self.overall_frame.set_shadow_type(Gtk.ShadowType.ETCHED_IN)
        overall_vbox = Gtk.VBox(spacing=2)
        overall_vbox.set_margin_start(6)
        overall_vbox.set_margin_end(6)
        overall_vbox.set_margin_top(6)
        overall_vbox.set_margin_bottom(6)

        self.overall_bar = Gtk.ProgressBar()
        self.overall_bar.set_show_text(True)
        overall_vbox.pack_start(self.overall_bar, True, True, 0)

        self.overall_label = Gtk.Label(label="Ready")
        self.overall_label.set_xalign(0)
        overall_vbox.pack_start(self.overall_label, False, False, 0)

        self.file_label = Gtk.Label(label="")
        self.file_label.set_xalign(0)
        self.file_label.set_ellipsize(3)
        overall_vbox.pack_start(self.file_label, False, False, 0)

        info_hbox = Gtk.HBox(spacing=12)
        self.overall_speed_label = Gtk.Label(label="")
        self.overall_speed_label.set_xalign(0)
        info_hbox.pack_start(self.overall_speed_label, False, False, 0)

        self.file_speed_label = Gtk.Label(label="")
        self.file_speed_label.set_xalign(0)
        info_hbox.pack_start(self.file_speed_label, False, False, 0)

        self.overall_eta_label = Gtk.Label(label="")
        self.overall_eta_label.set_xalign(1)
        info_hbox.pack_end(self.overall_eta_label, False, False, 0)

        self.detach_btn = Gtk.Button(label="Detach")
        self.detach_btn.set_no_show_all(True)
        self.detach_btn.set_visible(False)
        self.detach_btn.connect("clicked", self._on_detach)
        info_hbox.pack_end(self.detach_btn, False, False, 0)

        self.cancel_btn = Gtk.Button(label="_Cancel")
        self.cancel_btn.set_use_underline(True)
        self.cancel_btn.set_no_show_all(True)
        self.cancel_btn.set_visible(False)
        self.cancel_btn.connect("clicked", self._on_cancel)
        info_hbox.pack_end(self.cancel_btn, False, False, 0)

        overall_vbox.pack_start(info_hbox, False, False, 0)

        self.overall_frame.add(overall_vbox)
        self.pack_start(self.overall_frame, False, False, 0)

        self._task_container = Gtk.VBox(spacing=3)
        self._task_container.set_margin_start(6)
        self._task_container.set_margin_end(6)
        self._task_container.set_margin_top(2)
        self._task_container.set_margin_bottom(2)
        self.pack_start(self._task_container, False, False, 0)

    def _ensure_bars(self, count):
        while len(self.progress_bars) < count:
            idx = len(self.progress_bars)
            item = self._create_bar_item(idx)
            self.progress_bars.append(item)
            if idx > 0:
                self._task_container.pack_start(Gtk.HSeparator(), False, False, 2)
            self._task_container.pack_start(item['box'], False, False, 0)

    def _create_bar_item(self, index):
        box = Gtk.VBox(spacing=1)

        label_box = Gtk.HBox(spacing=4)
        icon = Gtk.Image.new_from_icon_name("emblem-synchronizing", Gtk.IconSize.MENU)
        label = Gtk.Label(label=f"Task {index + 1}")
        label.set_xalign(0)
        label_box.pack_start(icon, False, False, 0)
        label_box.pack_start(label, True, True, 0)
        box.pack_start(label_box, False, False, 0)

        bar = Gtk.ProgressBar()
        bar.set_show_text(True)
        box.pack_start(bar, False, False, 0)

        status = Gtk.Label(label="")
        status.set_xalign(0)
        status.set_ellipsize(3)
        box.pack_start(status, False, False, 0)

        return {
            'box': box,
            'icon': icon,
            'label': label,
            'bar': bar,
            'status': status,
            'active': False,
        }

    def _hide_all_task_bars(self):
        for item in self.progress_bars:
            item['box'].set_visible(False)
            item['active'] = False

    def set_cancel_callback(self, cb):
        self._cancel_cb = cb
        self.cancel_btn.set_visible(cb is not None)
        self.cancel_btn.set_label("_Cancel")
        self.cancel_btn.set_sensitive(True)
        try:
            self.cancel_btn.disconnect_by_func(self._on_cancel)
        except TypeError:
            pass
        try:
            self.cancel_btn.disconnect_by_func(self._on_force_cancel)
        except TypeError:
            pass
        self.cancel_btn.connect("clicked", self._on_cancel)
        style = self.cancel_btn.get_style_context()
        style.remove_class("destructive-action")
        if self._force_timer_id:
            GLib.source_remove(self._force_timer_id)
            self._force_timer_id = None

    def set_detach_visible(self, visible):
        self.detach_btn.set_visible(visible)

    def _on_detach(self, widget):
        self.emit('detach-clicked')

    def set_force_cancel_callback(self, cb):
        self._force_cancel_cb = cb

    def _on_cancel(self, widget):
        self.cancel_btn.set_sensitive(False)
        self.cancel_btn.set_label("Stopping...")
        if self._cancel_cb:
            self._cancel_cb()
        self._force_timer_id = GLib.timeout_add(5000, self._show_force_cancel)

    def _show_force_cancel(self):
        self.cancel_btn.set_label("Force Stop")
        context = self.cancel_btn.get_style_context()
        context.add_class("destructive-action")
        self.cancel_btn.set_sensitive(True)
        self.cancel_btn.disconnect_by_func(self._on_cancel)
        self.cancel_btn.connect("clicked", self._on_force_cancel)
        self._force_timer_id = None
        return False

    def _on_force_cancel(self, widget):
        self.cancel_btn.set_sensitive(False)
        self.cancel_btn.set_label("Stopping...")
        if self._force_cancel_cb:
            self._force_cancel_cb()

    def show_operation(self, title, num_tasks=1, task_labels=None):
        self._total_operations += 1
        self.overall_label.set_text(title)
        self.overall_bar.set_fraction(0.0)
        self.overall_bar.set_text(f"0 / {num_tasks}")
        self.file_label.set_text("")
        self.overall_speed_label.set_text("")
        self.file_speed_label.set_text("")
        self.overall_eta_label.set_text("")
        self.cancel_btn.set_label("_Cancel")
        self.cancel_btn.set_sensitive(True)
        self.detach_btn.set_visible(True)

        with self._lock:
            self.active_count = min(num_tasks, self.max_bars)

        need = min(num_tasks, self.max_bars)
        self._ensure_bars(need)
        self._hide_all_task_bars()

        for i in range(need):
            item = self.progress_bars[i]
            item['box'].set_visible(True)
            item['bar'].set_fraction(0.0)
            item['bar'].set_text("")
            item['status'].set_text("Waiting...")
            label = task_labels[i] if task_labels and i < len(task_labels) else f"Task {i + 1}"
            item['label'].set_text(label)
            item['active'] = True

        self._task_container.set_visible(num_tasks > 1)

        GLib.idle_add(self._refresh_ui)

    def update_task(self, task_idx, current, total, message=""):
        if task_idx >= len(self.progress_bars):
            return
        item = self.progress_bars[task_idx]
        if not item['active']:
            return

        fraction = current / total if total > 0 else 0
        pct = int(fraction * 100)
        item['bar'].set_fraction(fraction)
        item['bar'].set_text(f"{pct}% ({current}/{total})")
        if message:
            item['status'].set_text(message)

        GLib.idle_add(self._refresh_ui)

    def update_overall(self, current, total, message=""):
        fraction = current / total if total > 0 else 0
        pct = int(fraction * 100)
        self.overall_bar.set_fraction(fraction)
        self.overall_bar.set_text(f"{pct}% ({current}/{total})")
        if message:
            self.overall_label.set_text(message)
        else:
            self.overall_label.set_text(f"Processing... {current}/{total}")

        GLib.idle_add(self._refresh_ui)

    def update_speed(self, bytes_per_sec):
        if bytes_per_sec >= 1_000_000_000:
            speed = f"{bytes_per_sec / 1_000_000_000:.2f} GB/s"
        elif bytes_per_sec >= 1_000_000:
            speed = f"{bytes_per_sec / 1_000_000:.2f} MB/s"
        elif bytes_per_sec >= 1_000:
            speed = f"{bytes_per_sec / 1_000:.2f} KB/s"
        else:
            speed = f"{bytes_per_sec} B/s"

        def _update():
            self.overall_speed_label.set_text(f"Speed: {speed}")
        GLib.idle_add(_update)

    def update_eta(self, seconds):
        if seconds < 60:
            eta = f"{seconds:.0f}s"
        elif seconds < 3600:
            eta = f"{seconds // 60:.0f}m {seconds % 60:.0f}s"
        else:
            eta = f"{seconds // 3600:.0f}h {(seconds % 3600) // 60:.0f}m"

        def _update():
            self.overall_eta_label.set_text(f"ETA: {eta}")
        GLib.idle_add(_update)

    def mark_complete(self, task_idx, success=True, message=""):
        if task_idx >= len(self.progress_bars):
            return
        item = self.progress_bars[task_idx]
        if not item['active']:
            return

        if success:
            item['bar'].set_fraction(1.0)
            item['bar'].set_text("100% Done")
            item['icon'].set_from_icon_name("emblem-ok", Gtk.IconSize.MENU)
            item['status'].set_text(message or "Completed successfully")
        else:
            item['bar'].set_fraction(0.0)
            item['icon'].set_from_icon_name("dialog-error", Gtk.IconSize.MENU)
            item['status'].set_text(message or "Failed")

        with self._lock:
            self._completed_operations += 1

        if self._completed_operations >= self._total_operations:
            self.overall_bar.set_fraction(1.0)
            self.overall_bar.set_text("All tasks complete")
            self.overall_label.set_text("Done")
            self.emit('all-complete')

        self.cancel_btn.set_visible(False)
        self.cancel_btn.set_label("_Cancel")
        self.cancel_btn.set_sensitive(True)
        GLib.idle_add(self._refresh_ui)

    def update_current_file(self, name):
        self._current_file = name
        def _update():
            self.file_label.set_text(f"File: {name}")
        GLib.idle_add(_update)

    def update_file_speed(self, bytes_per_sec):
        self._file_speed = bytes_per_sec
        if bytes_per_sec >= 1_000_000_000:
            text = f"File: {bytes_per_sec / 1_000_000_000:.2f} GB/s"
        elif bytes_per_sec >= 1_000_000:
            text = f"File: {bytes_per_sec / 1_000_000:.2f} MB/s"
        elif bytes_per_sec >= 1_000:
            text = f"File: {bytes_per_sec / 1_000:.2f} KB/s"
        elif bytes_per_sec > 0:
            text = f"File: {bytes_per_sec} B/s"
        else:
            text = ""
        def _update():
            self.file_speed_label.set_text(text)
        GLib.idle_add(_update)

    def reset(self):
        self._total_operations = 0
        self._completed_operations = 0
        with self._lock:
            self.active_count = 0
        self.overall_bar.set_fraction(0.0)
        self.overall_bar.set_text("")
        self.overall_label.set_text("Ready")
        self.file_label.set_text("")
        self.overall_speed_label.set_text("")
        self.file_speed_label.set_text("")
        self.overall_eta_label.set_text("")
        self.cancel_btn.set_visible(False)
        self.cancel_btn.set_label("_Cancel")
        self.cancel_btn.set_sensitive(True)
        self.detach_btn.set_visible(False)
        self._cancel_cb = None
        for item in self.progress_bars:
            item['box'].set_visible(False)
            item['active'] = False
        self._task_container.set_visible(False)
        GLib.idle_add(self._refresh_ui)

    def _refresh_ui(self):
        while Gtk.events_pending():
            Gtk.main_iteration()

    def set_overall_text(self, text):
        def _update():
            self.overall_label.set_text(text)
        GLib.idle_add(_update)

    def set_task_label(self, task_idx, text):
        if task_idx < len(self.progress_bars):
            def _update():
                self.progress_bars[task_idx]['label'].set_text(text)
            GLib.idle_add(_update)

    def set_task_status(self, task_idx, text):
        if task_idx < len(self.progress_bars):
            def _update():
                self.progress_bars[task_idx]['status'].set_text(text)
            GLib.idle_add(_update)
