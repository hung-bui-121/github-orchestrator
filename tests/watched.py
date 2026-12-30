"""One command of the plugin, watched: python watched.py NOTES SECONDS SCRIPT [args]

It runs as `python SCRIPT args` would. Every so many SECONDS all its threads are written down in the file NOTES, so that a
test that gives up on it can say where it was: at one place all the time, or slowly on its way. See `helpers.start_command`."""
import faulthandler
import os
import runpy
import sys

if __name__ == "__main__":
    notes, seconds = open(sys.argv[1], "w", encoding="utf-8"), float(sys.argv[2])
    del sys.argv[:3]
    sys.path[0] = os.path.dirname(os.path.abspath(sys.argv[0]))
    faulthandler.dump_traceback_later(seconds, repeat=True, file=notes)
    runpy.run_path(sys.argv[0], run_name="__main__")
