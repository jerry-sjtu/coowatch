import signal
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
from threading import Event, current_thread, main_thread

from django.core.management.base import BaseCommand
from django.db import close_old_connections, connections

from apps.assets.services import process_one
from apps.studio.jobs import work

QUEUES = {
    "uploads": process_one,
    "generation": partial(work, ("preview", "upscale")),
    "checks": partial(work, ("check",)),
}


def consume(take, once, stop):
    try:
        while not stop.is_set():
            close_old_connections()
            worked = take()
            if once:
                return
            if not worked:
                stop.wait(1)
    finally:
        connections.close_all()


class Command(BaseCommand):
    help = "Run independent upload, generation and preflight consumers"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--queue", choices=["all", *QUEUES], default="all")

    def handle(self, once, queue, **kwargs):
        stop = Event()
        previous = {}
        try:
            if current_thread() is main_thread():
                def shutdown(signum, frame):
                    stop.set()

                for sig in (signal.SIGTERM, signal.SIGINT):
                    previous[sig] = signal.signal(sig, shutdown)
            if queue != "all":
                return consume(QUEUES[queue], once, stop)
            with ThreadPoolExecutor(max_workers=len(QUEUES)) as pool:
                tasks = [
                    pool.submit(consume, take, once, stop)
                    for take in QUEUES.values()
                ]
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
