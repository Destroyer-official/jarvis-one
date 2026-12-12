import subprocess
import time
from pywinauto import Application

def open_ms_paint():
    subprocess.Popen("mspaint")
    time.sleep(2)  # Allow time for the app to start
    app = Application(backend="uia").connect(title_re=".*Paint")
    return app

def draw_in_paint(app):
    try:
        paint = app.window(title_re=".*Paint")
        paint.click_input(coords=(200, 200))
        paint.click_input(coords=(250, 250))
        print("Simulated drawing in MS Paint.")
    except Exception as e:
        print("Error interacting with MS Paint:", e)