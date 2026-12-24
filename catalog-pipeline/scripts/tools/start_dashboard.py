import subprocess, sys, time, webbrowser
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "dashboard" / "dashboard.py"
print("Starting Anihosts Manga Dashboard on http://127.0.0.1:8787/")
print("Script:", script)
proc = subprocess.Popen([sys.executable, "-u", str(script), "--host", "127.0.0.1", "--port", "8787"])
time.sleep(5)
if proc.poll() is None:
    print("Dashboard is running! Opening browser...")
    webbrowser.open("http://127.0.0.1:8787/")
    print("Press Ctrl+C to stop the dashboard.")
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        print("\nDashboard stopped.")
else:
    print("Dashboard failed to start. Check output above.")