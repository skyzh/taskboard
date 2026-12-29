"""Optional revision-only socket for the portal reader."""

from contextlib import ExitStack
from time import monotonic

from flask import request
from flask_sock import Sock
from gunicorn.app.base import BaseApplication


def register_revision_socket(app, origin, authorize, read_revision):
    @app.before_request
    def authorize_upgrade():
        if request.path != "/api/v1/revisions":
            return None
        if request.headers.get("Origin") != origin:
            return {"error": "Connect from the board origin."}, 403
        authorize()
        return None

    @Sock(app).route("/api/v1/revisions")
    def revision_socket(stream):
        previous = None
        # A fresh handshake periodically rechecks the portal admission.
        deadline = monotonic() + 120
        while stream.connected and monotonic() < deadline:
            message = read_revision()
            if message != previous:
                stream.send(message)
                previous = message
            if stream.receive(timeout=1) is not None:
                stream.close(reason=1008, message="Revision stream is read-only")
                return


def serve_revision_socket(app, listener, *, witness=None, runtime_stage_probe=None, jobs=None, check_policy=None,
                          private_worker=None, retained_worker_validated=None):
    socket_fd = listener.detach()

    class Application(BaseApplication):
        def load_config(self):
            self.cfg.set("bind", [f"fd://{socket_fd}"])
            self.cfg.set("worker_class", "gthread")
            self.cfg.set("workers", 1)
            self.cfg.set("threads", 16)
            self.cfg.set("control_socket_disable", True)
            if witness is not None:
                self.cfg.set("when_ready", witness.begin)
                self.cfg.set("on_exit", witness.end)
            if private_worker or check_policy is not None or runtime_stage_probe is not None or jobs or "postgres_worker" in app.extensions:
                self.cfg.set("post_worker_init", self.start_worker)
                self.cfg.set("worker_exit", self.stop_worker)

        @staticmethod
        def start_worker(worker):
            # Recheck retained policy and stores after every fork, before jobs or request acceptance.
            if "postgres_worker" in app.extensions:
                app.extensions["postgres_worker"]()
            if check_policy is not None:
                check_policy()
                if retained_worker_validated is not None:
                    retained_worker_validated()
            # A replacement cannot inherit the first attempt, even if it died before arm.
            if runtime_stage_probe is not None and (
                not getattr(runtime_stage_probe, "first_worker_only", False) or worker.age == 1
            ):
                runtime_stage_probe.arm(app.logger)
            with ExitStack() as resources:
                if private_worker:
                    resources.enter_context(private_worker())
                if jobs:
                    resources.enter_context(jobs.running())
                worker.board_jobs = resources.pop_all()

        @staticmethod
        def stop_worker(server, worker):
            if getattr(worker, "board_jobs", None):
                worker.board_jobs.close()
            if runtime_stage_probe is not None:
                runtime_stage_probe.stop()
            if "postgres_stop" in app.extensions:
                app.extensions["postgres_stop"]()

        def load(self):
            return app

    Application().run()
