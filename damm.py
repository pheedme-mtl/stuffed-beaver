"""
D.A.M.M. - Distributed Asynchronous Multi-core Manager

Manages parallel archive operations across available CPU cores to maximise
throughput on high-core-count workstations and servers.
"""

import os
import logging
import threading
import queue
import time
import traceback

logger = logging.getLogger(__name__)


class DAMMQueue:
    """FIFO job queue that dispatches work to N parallel worker threads."""

    def __init__(self, max_workers=None, name="DAMM"):
        cpu_count = os.cpu_count() or 4
        self.max_workers = max_workers or max(1, cpu_count)
        self.name = name
        self._job_queue = queue.Queue()
        self._active = {}
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._workers = []
        self._running = False

    @property
    def active_count(self):
        with self._lock:
            return len(self._active)

    @property
    def pending_count(self):
        return self._job_queue.qsize()

    @property
    def is_running(self):
        return self._running

    def enqueue(self, fn, done_cb=None, job_id=None):
        """Add a job to the queue.

        fn(cancel_event) -- the work function, called from a worker thread.
        done_cb(job_id, error) -- called on completion (error=None if success).
        """
        if job_id is None:
            job_id = f"job_{id(fn)}"
        self._job_queue.put((job_id, fn, done_cb))

    def start(self):
        if self._running:
            return
        self._running = True
        self._cancel.clear()
        self._workers = []
        for i in range(self.max_workers):
            t = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name=f"{self.name}-worker-{i}",
            )
            t.start()
            self._workers.append(t)
        logger.info(
            "DAMMQueue %s started with %d workers", self.name, self.max_workers
        )

    def stop(self, wait=True, cancel_pending=True):
        self._running = False
        self._cancel.set()
        for _ in self._workers:
            self._job_queue.put(None)
        if wait:
            for t in self._workers:
                t.join(timeout=10)
        self._workers.clear()
        if cancel_pending:
            while not self._job_queue.empty():
                try:
                    self._job_queue.get_nowait()
                except queue.Empty:
                    break
        logger.info("DAMMQueue %s stopped", self.name)

    def cancel_all(self):
        self._cancel.set()
        with self._lock:
            self._active.clear()
        logger.info("DAMMQueue %s cancelled all jobs", self.name)

    def wait_for_all(self, timeout=None):
        deadline = time.time() + timeout if timeout else None
        while self._running:
            if self._job_queue.empty() and self.active_count == 0:
                break
            if deadline and time.time() > deadline:
                break
            time.sleep(0.1)

    def _worker_loop(self):
        while not self._cancel.is_set():
            try:
                item = self._job_queue.get(timeout=0.5)
            except queue.Empty:
                if not self._running:
                    break
                continue
            if item is None:
                break
            job_id, fn, done_cb = item
            with self._lock:
                self._active[job_id] = True
            try:
                fn(cancel_event=self._cancel)
                if done_cb:
                    done_cb(job_id, None)
            except Exception as e:
                logger.error(
                    "DAMM job %s failed: %s\n%s",
                    job_id, e, traceback.format_exc(),
                )
                if done_cb:
                    done_cb(job_id, e)
            with self._lock:
                self._active.pop(job_id, None)


def parallel_stage_files(files, tmpdir, arcname_cb=None, progress_cb=None,
                         max_workers=None, cancel_event=None):
    """Copy files to a staging directory using a thread pool for parallel I/O.

    Returns the list of successfully staged destination paths.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import shutil

    max_workers = max_workers or max(1, (os.cpu_count() or 4))
    total = len(files)
    staged = []
    staged_lock = threading.Lock()
    completed = [0]

    def stage_one(fpath):
        try:
            if cancel_event and cancel_event.is_set():
                return None
            if not os.path.exists(fpath):
                logger.warning(f"parallel_stage: file missing, skipping: {fpath!r}")
                return None
            arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
            dest = os.path.join(tmpdir, arcname)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if os.path.isdir(fpath):
                shutil.copytree(fpath, dest)
            else:
                shutil.copy2(fpath, dest)
            return dest
        except Exception as e:
            logger.error(f"parallel_stage: failed to stage {fpath!r}: {e}")
            return None

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(stage_one, fpath): fpath for fpath in files}
        for future in as_completed(futures):
            if cancel_event and cancel_event.is_set():
                executor.shutdown(wait=False)
                break
            try:
                result = future.result(timeout=120)
            except Exception as e:
                logger.error(f"parallel_stage: worker failed: {e}")
                with staged_lock:
                    completed[0] += 1
                continue
            with staged_lock:
                if result is not None:
                    staged.append(result)
                completed[0] += 1
                if progress_cb:
                    progress_cb(completed[0], total,
                                f"Staging: {os.path.basename(futures[future])}")

    return staged


def parallel_extract_members(archive_path, members, dest, password=None,
                             max_workers=None, progress_cb=None, cancel_event=None):
    """Extract archive members using multiple threads, each with its own archive handle."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from archiver import get_archive_for_path

    max_workers = max_workers or max(1, (os.cpu_count() or 4))
    total = len(members)

    chunk_size = max(1, total // max_workers)
    chunks = [members[i:i + chunk_size] for i in range(0, total, chunk_size)]

    completed = [0]
    completed_lock = threading.Lock()

    def extract_chunk(chunk):
        arc = get_archive_for_path(archive_path, password=password)
        arc.open()
        try:
            for m in chunk:
                if cancel_event and cancel_event.is_set():
                    return
                arc.extract(members=[m], dest=dest)
                with completed_lock:
                    completed[0] += 1
                    if progress_cb:
                        progress_cb(completed[0], total, f"Extracting: {m}")
        finally:
            arc.close()

    with ThreadPoolExecutor(max_workers=len(chunks)) as executor:
        futures = [executor.submit(extract_chunk, chunk) for chunk in chunks]
        for future in as_completed(futures):
            if cancel_event and cancel_event.is_set():
                break
            exc = future.exception()
            if exc:
                raise exc
