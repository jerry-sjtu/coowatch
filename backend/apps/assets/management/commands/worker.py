import signal
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
from threading import Event, current_thread, main_thread

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections, connections

from apps.ai_push.services import work_ai_push
from apps.assets.services import process_one
from apps.studio.jobs import work

QUEUES = {
    "uploads": process_one,
    "generation": partial(work, ("preview", "upscale")),
    "checks": partial(work, ("check",)),
    "compile": partial(work, ("compile",)),
    "ai_push": work_ai_push,
}
COMPOSITE_QUEUES = {
    "compiler": ("compile", "ai_push"),
}


def _has_active_transaction():
    return any(
        conn.in_atomic_block for conn in connections.all(initialized_only=True)
    )


def consume(take, once, stop):
    try:
        while not stop.is_set():
            if not _has_active_transaction():
                close_old_connections()
            worked = take()
            if once:
                return
            if not worked:
                stop.wait(1)
    finally:
        if not _has_active_transaction():
            connections.close_all()


class Command(BaseCommand):
    help = "Run independent upload, generation and preflight consumers"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument(
            "--queue", choices=["all", *QUEUES, *COMPOSITE_QUEUES], default="all"
        )

    def handle(self, once, queue, **kwargs):
        stop = Event()
        previous = {}
        try:
            if current_thread() is main_thread():
                def shutdown(signum, frame):
                    stop.set()

                for sig in (signal.SIGTERM, signal.SIGINT):
                    previous[sig] = signal.signal(sig, shutdown)
            if queue in COMPOSITE_QUEUES:
                selected = [
                    QUEUES[name] for name in COMPOSITE_QUEUES[queue] if name in QUEUES
                ]
            elif queue != "all":
                return consume(QUEUES[queue], once, stop)
            else:
                selected = [
                    take
                    for name, take in QUEUES.items()
                    if name not in ("compile", "ai_push") or settings.COMPILER_ENABLED
                ]
            with ThreadPoolExecutor(max_workers=len(selected)) as pool:
                tasks = [pool.submit(consume, take, once, stop) for take in selected]
                try:
                    if not once:
                        wait(tasks, return_when=FIRST_COMPLETED)
                        stop.set()
                    for task in tasks:
                        task.result()
                finally:
                    stop.set()
        finally:
            stop.set()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
