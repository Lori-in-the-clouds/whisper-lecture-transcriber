import os
import signal
import sys
import threading

from werkzeug.serving import make_server

from app import app


def exit_when_window_closes() -> None:
    # The window owns the other end of this pipe. EOF also covers a crashed app.
    sys.stdin.buffer.read(1)
    # A paused FFmpeg child needs to resume before it can terminate.
    os.killpg(os.getpgrp(), signal.SIGCONT)
    os.killpg(os.getpgrp(), signal.SIGTERM)


if __name__ == "__main__":
    os.setpgrp()
    threading.Thread(target=exit_when_window_closes, daemon=True).start()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    print(f"TRANSCRIBO_PORT={server.server_port}", flush=True)
    server.serve_forever()
