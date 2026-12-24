import os
import subprocess
import sys

chdir = os.path.dirname(os.path.abspath(__file__))
wsgi_app = "config.wsgi"
bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
workers = os.cpu_count()
threads = 4
control_socket_disable = True  # Not used, and it would write a file in the home directory.


def when_ready(server):
    """Runs once: after the port is taken, before any worker starts. If it fails, the server does not start.

    Holding the port first matters: when an older server is still selling, this one stops there and leaves Redis alone.
    """
    subprocess.run([sys.executable, "manage.py", "prepare"], check=True)
