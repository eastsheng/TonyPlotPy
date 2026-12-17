"""Show a responsive startup window before importing the plotting stack."""
import importlib
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import messagebox

from .ui_settings import load_settings, THEMES
from .version import APP_VERSION, GITHUB_ACCOUNT


def launch():
    settings = load_settings()
    english = settings["language"] == "English"
    palette = THEMES[settings["theme"]]
    splash = tk.Tk()
    splash.title("TonyPlotPy")
    splash.resizable(False, False)
    splash.configure(background=palette["bg"])
    width, height = 410, 185
    splash.geometry(f"{width}x{height}+{max(0, (splash.winfo_screenwidth() - width) // 2)}"
                    f"+{max(0, (splash.winfo_screenheight() - height) // 2)}")
    icon = Path(__file__).resolve().parent.parent / "imgs" / "tonyplotpy.ico"
    if icon.exists():
        splash.iconbitmap(str(icon))
    body = tk.Frame(splash, background=palette["bg"], padx=28, pady=22)
    body.pack(fill="both", expand=True)
    tk.Label(body, text="TonyPlotPy", font=("Segoe UI", 23, "bold"),
             fg=palette["accent"], bg=palette["bg"]).pack(anchor="w")
    tk.Label(body, text=f"v{APP_VERSION}  ·  GitHub @{GITHUB_ACCOUNT}",
             fg="#475569", bg=palette["bg"], font=("Segoe UI", 10)).pack(anchor="w", pady=(3, 18))
    status = tk.StringVar(master=splash, value="Starting…" if english else "正在启动…")
    tk.Label(body, textvariable=status, fg="#334155", bg=palette["bg"],
             font=("Segoe UI", 10)).pack(anchor="w")
    events = queue.SimpleQueue()

    def load():
        try:
            for module, chinese, translated in (
                ("numpy", "正在加载数据处理组件…", "Loading data components…"),
                ("matplotlib", "正在加载绘图组件…", "Loading plotting components…"),
                ("src.app", "正在初始化字体和界面组件…", "Initializing fonts and interface…"),
            ):
                events.put(("status", translated if english else chinese))
                imported = importlib.import_module(module)
            events.put(("ready", imported.TonyPlotApp))
        except Exception as exc:
            events.put(("error", str(exc)))

    application = None

    def poll():
        nonlocal application
        while not events.empty():
            kind, value = events.get_nowait()
            if kind == "status":
                status.set(value)
            elif kind == "error":
                messagebox.showerror("Startup failed" if english else "启动失败", value, parent=splash)
                splash.destroy()
                return
            else:
                application = value
                status.set("Opening main window…" if english else "正在打开主窗口…")
                splash.after(80, splash.destroy)
                return
        splash.after(50, poll)

    def begin():
        threading.Thread(target=load, daemon=True).start()
        poll()

    splash.after(50, begin)
    splash.mainloop()
    if application is not None:
        application().mainloop()
